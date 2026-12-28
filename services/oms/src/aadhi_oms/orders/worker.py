"""Background work of the order manager: everything that is not done inside a request.

One pass (``pump``) does, in order:

1. cancels the resting orders that may not fill any more: those of every active halt, and
   those that would add exposure and whose connector or legal rule is no longer in force;
2. lets the simulated venue match the orders that are left against the latest quotes and
   applies what changed;
3. for every tenant with open orders or undelivered follow-ups: cancels the orders that would
   add exposure where a loss limit is reached or a price jumps, ends orders that were never
   sent and have expired, turns a submission that never came back into UNKNOWN, asks the
   venue about UNKNOWN orders, repeats cancels the venue has not confirmed, and delivers
   follow-ups to risk and the Passport.

A stop that a person ordered or a date set comes before the match: nothing may fill once it
holds. A stop that a price causes comes after it. A real venue would have filled a resting
order as the price went through it, before anybody could react, and a simulation that took
such orders back in time would show better results than trading can give.

Halts do not wait for that pass, which takes as long as its slowest order: ``watch_halts``
looks for them on its own, four times a second, so a stop reaches resting orders within a
second (V3-17.09) even while the venue or another service is slow.

Every step is safe to repeat: each change is made under the order's row lock and only from the
state it expects. One process at a time does this work, for all accounts (``leader.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from datetime import timedelta
from typing import Any

from aadhi_contracts import models
from fastapi import FastAPI

from aadhi_oms.orders.core import AT_VENUE, FINAL, Oms, Row, order_model
from aadhi_oms.orders.leader import RENEW_SECONDS
from aadhi_oms.orders.ports import Refused, Unavailable

__all__ = [
    "attach_worker", "deliver", "enforce_halts", "lead", "pump", "recover", "take_over", "watch_halts",
]  # fmt: skip

log = logging.getLogger("aadhi.oms.worker")
_FINAL_SQL = "('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'RISK_REJECTED')"
_SETTLED_REFUSALS = (404, 409, 410, 422, 423)
STALE_SUBMIT = timedelta(seconds=5)
STALE_REPLACE = timedelta(seconds=30)
HALT_CHECK_SECONDS = 0.25
HALT_CHECKS_AT_ONCE = 8


async def _tenants_with_work(oms: Oms) -> list[str]:
    async with oms.db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.oms_worker', 'on', true)")
        cursor = await conn.execute(
            f"""
            SELECT tenant_id FROM orders WHERE state NOT IN {_FINAL_SQL}
            UNION SELECT tenant_id FROM follow_ups WHERE done_at IS NULL
            """  # noqa: S608
        )
        return sorted(r["tenant_id"] for r in await cursor.fetchall())


async def _open_orders(oms: Oms, tenant_id: str) -> list[Row]:
    async with oms.db.tenant(tenant_id) as conn:
        cursor = await conn.execute(
            f"SELECT * FROM orders WHERE state NOT IN {_FINAL_SQL} ORDER BY order_id"  # noqa: S608
        )
        return list(await cursor.fetchall())


async def recover(oms: Oms) -> None:
    """After a start: a submission in flight when the process stopped has an unknown outcome,
    and the venue gets back the orders that were resting."""
    if oms.database is None or oms.venue is None:
        return
    resting: list[models.Order] = []
    for tenant_id in await _tenants_with_work(oms):
        for row in await _open_orders(oms, tenant_id):
            if row["state"] == "SUBMITTING":
                await oms.mark_unknown(tenant_id, row["order_id"])
            elif row["state"] in AT_VENUE:
                async with oms.db.tenant(tenant_id) as conn:
                    resting.append(await oms.view(conn, row))
    oms.venue.restore(resting)


async def deliver(oms: Oms, tenant_id: str) -> int:
    """Deliver follow-ups in order. An order's later follow-ups wait for its earlier ones."""
    if oms.risk is None or oms.passport is None:
        return 0
    async with oms.db.tenant(tenant_id) as conn:
        cursor = await conn.execute(
            """
            SELECT f.*, o.reservation_id, o.decision_id FROM follow_ups f
            JOIN orders o USING (order_id) WHERE f.done_at IS NULL ORDER BY f.follow_up_id LIMIT 500
            """
        )
        pending = list(await cursor.fetchall())
    blocked: set[str] = set()
    done = 0
    for item in pending:
        if item["order_id"] in blocked:
            continue
        key = f"oms-follow-up-{item['follow_up_id']:012d}"
        error: str | None = None
        try:
            if item["kind"] == "RISK":
                await oms.risk.reservation(tenant_id, item["reservation_id"], item["action"], item["payload"], key)  # fmt: skip
            else:
                await oms.passport.append(
                    tenant_id, decision_id=item["decision_id"], event_type=item["action"],
                    event_time=item["created_at"], payload=item["payload"], key=key,
                )  # fmt: skip
        except (Unavailable, Refused) as exc:
            if isinstance(exc, Refused) and exc.status in _SETTLED_REFUSALS:
                # A reasoned no about the state of the thing itself does not change by asking
                # again. It is kept on the row for reconciliation; later follow-ups go on.
                error = str(exc)[:500]
                log.error("follow-up %s for order %s was refused: %s", item["follow_up_id"], item["order_id"], error)  # fmt: skip
            else:
                blocked.add(item["order_id"])
                async with oms.db.tenant(tenant_id) as conn:
                    await conn.execute(
                        "UPDATE follow_ups SET attempts = attempts + 1, last_error = %s WHERE follow_up_id = %s",
                        [str(exc)[:500], item["follow_up_id"]],
                    )
                continue
        async with oms.db.tenant(tenant_id) as conn:
            await conn.execute(
                "UPDATE follow_ups SET done_at = now(), attempts = attempts + 1, last_error = %s WHERE follow_up_id = %s",
                [error, item["follow_up_id"]],
            )
        done += 1
    return done


def _covers(halt: models.Halt, row: Row) -> bool:
    intent: dict[str, Any] = row["intent"]
    scope = halt.scope.value
    if scope in ("PLATFORM", "TENANT"):
        return True
    if scope == "ACCOUNT":
        return bool(halt.scope_id == row["account_id"])
    if scope == "STRATEGY":
        return halt.scope_id is not None and halt.scope_id == intent.get("strategy_version_id")
    return bool(
        scope == "BOT" and halt.scope_id is not None and halt.scope_id == intent.get("bot_id")
    )


async def enforce_halts(oms: Oms, tenant_id: str) -> int:
    """Cancel the resting orders every active halt covers. Returns how many were asked."""
    if oms.risk is None:
        return 0
    try:
        halts = [h for h in await oms.risk.active_halts(tenant_id) if h.cancel_open_orders is not False]  # fmt: skip
    except (Unavailable, Refused):
        return 0
    if not halts:
        return 0
    asked = 0
    for row in await _open_orders(oms, tenant_id):
        waiting = row["state"] == "CANCEL_PENDING" or row["cancel_requested"]
        if row["state"] in (*AT_VENUE, "UNKNOWN") and not waiting and any(_covers(h, row) for h in halts):  # fmt: skip
            await oms.cancel(tenant_id, row["order_id"])
            asked += 1
    return asked


async def _ways_out_risk_cannot_see(oms: Oms, tenant_id: str) -> set[tuple[str, str, str]]:
    """Account, instrument and side of the orders that would close what the fills still to be
    reported to risk have bought or sold, all of them together."""
    async with oms.db.tenant(tenant_id) as conn:
        cursor = await conn.execute(
            """
            SELECT o.account_id, o.intent->>'instrument_id' AS instrument_id,
                   sum((f.payload->>'fill_quantity')::numeric
                       * CASE o.intent->>'side' WHEN 'BUY' THEN 1 ELSE -1 END) AS net
            FROM follow_ups f JOIN orders o USING (order_id)
            WHERE f.done_at IS NULL AND f.kind = 'RISK' AND f.payload ? 'fill_quantity'
            GROUP BY 1, 2
            """
        )
        return {
            (r["account_id"], r["instrument_id"], "SELL" if r["net"] > 0 else "BUY")
            for r in await cursor.fetchall()
            if r["net"] != 0
        }


async def enforce_loss_limits(oms: Oms, tenant_id: str, *, not_in_force_only: bool = False) -> int:
    """Cancel the resting orders that would add exposure to an account that has reached a
    loss limit, or, on request, only those whose connector or legal rule is no longer in
    force. Risk says which: an order that only reduces a position is left alone, and nothing
    is halted. Returns how many were asked.

    Risk goes by the fills it has heard of, and a fill reaches it a moment later, or much later
    while it or the Passport cannot be reached. Until then the sale of what was just bought
    looks to it like a sale that opens a short. Such an order is left alone until risk knows of
    the fill: nobody loses the way out of a position by mistake."""
    if oms.risk is None:
        return 0
    ways_out = await _ways_out_risk_cannot_see(oms, tenant_id)
    try:
        ask = oms.risk.not_in_force if not_in_force_only else oms.risk.loss_limits_reached
        reached = await ask(tenant_id)
    except (Unavailable, Refused):
        return 0
    adding = {intent_id for account in reached for intent_id in account.intent_ids}
    if not adding:
        return 0
    # Read again: a fill may have come while risk was answering.
    ways_out |= await _ways_out_risk_cannot_see(oms, tenant_id)
    asked = 0
    for row in await _open_orders(oms, tenant_id):
        waiting = row["state"] == "CANCEL_PENDING" or row["cancel_requested"]
        intent = row["intent"]
        if (row["account_id"], intent["instrument_id"], intent["side"]) in ways_out:
            continue
        if row["state"] in AT_VENUE and not waiting and intent["intent_id"] in adding:
            await oms.cancel(tenant_id, row["order_id"])
            asked += 1
    return asked


async def _guarded(what: str, step: Awaitable[Any]) -> bool:
    """Run one step of the pass. Its failure is logged and never stops the steps after it.
    Returns whether it was done."""
    try:
        await step
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("order manager worker: %s failed", what)
        return False


async def _look_after(oms: Oms, tenant_id: str, row: Row) -> None:
    now = oms.clock()
    state, order_id = row["state"], row["order_id"]
    intent = models.OrderIntent.model_validate(row["intent"])
    if state in ("CREATED", "APPROVED") and intent.expires_at <= now:
        await oms._end_unsent(tenant_id, order_id, "EXPIRED", ["EXPIRED"], release=True)
    elif state == "SUBMITTING" and row["updated_at"] + STALE_SUBMIT <= now:
        await oms.mark_unknown(tenant_id, order_id)
    elif state == "UNKNOWN":
        await oms.resolve_unknown(tenant_id, order_id)
    elif state == "CANCEL_PENDING":
        await oms.cancel(tenant_id, order_id)
    elif state == "REPLACE_PENDING" and row["updated_at"] + STALE_REPLACE <= now:
        await oms._restore(tenant_id, order_id)


async def _match(oms: Oms) -> None:
    assert oms.venue is not None
    for seen in await oms.venue.advance():
        oms.reported[seen.order_id] = seen
    # The venue tells of a change once. It is kept here until it is stored.
    for order_id, seen in list(oms.reported.items()):
        stored = await _guarded(
            f"applying the venue's report for {order_id}",
            oms.apply(seen.intent.tenant_id, order_id, seen),
        )
        if stored and oms.reported.get(order_id) is seen:
            del oms.reported[order_id]


async def _tenant_pass(oms: Oms, tenant_id: str) -> None:
    # What risk must know comes first: an UNKNOWN order locks its reservation before the
    # venue is asked about it, whether or not the venue or the prices can be reached.
    await _guarded(f"delivering follow-ups of {tenant_id}", deliver(oms, tenant_id))
    await _guarded(f"enforcing loss limits of {tenant_id}", enforce_loss_limits(oms, tenant_id))
    for row in await _open_orders(oms, tenant_id):
        await _guarded(f"looking after order {row['order_id']}", _look_after(oms, tenant_id, row))
    await _guarded(f"delivering follow-ups of {tenant_id}", deliver(oms, tenant_id))


async def _stop_first(oms: Oms) -> None:
    """Cancel what may not fill any more before the venue looks at a price: the orders under
    an active halt, and those whose connector or legal rule is no longer in force. Several
    tenants are asked at once, so that a slow answer holds up the match as little as possible."""
    at_once = asyncio.Semaphore(HALT_CHECKS_AT_ONCE)

    async def check(tenant_id: str) -> None:
        async with at_once:
            await _guarded(f"enforcing halts of {tenant_id}", enforce_halts(oms, tenant_id))
            await _guarded(
                f"ending what is not in force for {tenant_id}",
                enforce_loss_limits(oms, tenant_id, not_in_force_only=True),
            )

    await asyncio.gather(*(check(t) for t in await _tenants_with_work(oms)))


async def pump(oms: Oms) -> None:
    """One pass. Every step, tenant and order is on its own: prices, the venue, risk or the
    Passport being out of reach stops only the step that needs it, never halts or follow-ups."""
    if oms.database is None or oms.venue is None:
        return
    await _guarded("cancelling what may not fill any more", _stop_first(oms))
    await _guarded("matching resting orders", _match(oms))
    for tenant_id in await _tenants_with_work(oms):
        await _guarded(f"the pass for {tenant_id}", _tenant_pass(oms, tenant_id))


async def watch_halts(oms: Oms) -> None:
    """Enforce the active halts of every tenant with open orders, and do nothing else."""
    if oms.database is None or oms.venue is None:
        return
    at_once = asyncio.Semaphore(HALT_CHECKS_AT_ONCE)

    async def check(tenant_id: str) -> None:
        async with at_once:
            await _guarded(f"enforcing halts of {tenant_id}", enforce_halts(oms, tenant_id))

    await asyncio.gather(*(check(t) for t in await _tenants_with_work(oms)))


async def take_over(oms: Oms) -> None:
    """The first thing a new leader does, before it takes any order. What this process knew is
    dropped, because another one may have acted since. What is stored counts: submissions of
    unknown outcome are marked, the venue gets the resting orders back, then one pass
    enforces the halts, tells risk and asks the venue about every unknown order."""
    if oms.venue is not None:
        oms.venue.forget()
    oms.reported.clear()
    await recover(oms)
    await pump(oms)


async def lead(oms: Oms, led: int | None) -> int | None:
    """One turn of the worker under the lead. ``led`` is the epoch that this process has
    already made sure of. Returns the epoch it has made sure of now."""
    assert oms.leader is not None
    epoch = oms.leader.epoch
    if epoch is None:
        return None
    if epoch == led:
        await pump(oms)
        return led
    await take_over(oms)
    oms.leader.open(epoch)
    return epoch


def attach_worker(app: FastAPI, oms: Oms, *, interval_seconds: float = 1.0) -> None:
    """While this process leads: take over, and then ``pump`` with ``watch_halts`` beside it,
    for as long as the app runs. While another leads, wait for its lead to end."""
    leader = oms.leader
    if leader is None:
        raise ValueError("a running order manager needs to know whether it leads")
    tasks: list[asyncio.Task[None]] = []

    async def keep() -> None:
        while True:
            await _guarded("holding the lead", leader.hold())
            await asyncio.sleep(RENEW_SECONDS if leader.epoch is not None else interval_seconds)

    async def run() -> None:
        led: int | None = None
        while True:
            try:
                led = await lead(oms, led)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("order manager worker pass failed")
            await asyncio.sleep(interval_seconds)

    async def watch() -> None:
        while True:
            if leader.epoch is not None:
                await _guarded("looking for halts", watch_halts(oms))
            await asyncio.sleep(HALT_CHECK_SECONDS)

    async def start() -> None:
        await _guarded("holding the lead", leader.hold())
        tasks.append(asyncio.create_task(keep()))
        tasks.append(asyncio.create_task(run()))
        tasks.append(asyncio.create_task(watch()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await _guarded("handing over the lead", leader.release())

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)


_ = (FINAL, order_model)
