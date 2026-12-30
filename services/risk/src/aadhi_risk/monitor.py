"""Watching loss limits after the trade (V3-06.10).

A decision refuses new exposure once a loss limit is reached, but a decision is only made
when somebody sends an order. Between orders an account can reach its limit through a fill
or through prices alone, with orders approved earlier still resting at the venue. This
module looks without waiting for an order:

- ``check`` works out, for every account of a tenant that holds a position or has an order in
  flight, where it stands against its daily loss and drawdown limits. The figures and the
  arithmetic are the ones a decision uses.
- A limit that is newly reached is stored as a breach and published once as
  ``risk.limit/v1``. When it ends (a new day, the account recovered, or the limit was
  changed) the breach is cleared and published once more. Nothing is published in between.
- The answer names the orders in flight that would add exposure, so that the order manager
  cancels them. An order that only reduces a position is never named: getting out stays
  possible. Nothing is halted: a halt refuses every new order, and that is a person's call.
- A run of losing trades is a limit like the other two (``MAX_LOSING_STREAK``). It ends by
  itself 24 hours after the last loss (ADR 0052).
- Margin that is no longer covered (``MARGIN_SHORT``): what an account's futures and options
  need is more than its free cash (ADR 0076). Nothing is closed for the person; the notice
  says so. When either figure is not known, nothing changes.
- Orders that add exposure in an instrument that moves far more than usual are named as well.
- Orders in flight at a connector, or under a legal rule, that was suspended or has ended are
  named in the same way (ADR 0049), and so are those of an account whose books do not reconcile.

The order manager asks on every pass of its worker, and risk asks itself on a timer, so a
limit reached through prices alone is noticed too. When the account's value cannot be known
nothing changes: no breach is opened and none is cleared on a guess.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.service import trace_id
from fastapi import APIRouter, FastAPI

from aadhi_risk import contracts, engine, expiry, permits, reconcile
from aadhi_risk.context import RISK_DAY_ZONE, Risk, RiskDep, queue_event
from aadhi_risk.engine import adds_exposure
from aadhi_risk.limits import effective
from aadhi_risk.policies import latest_policy
from aadhi_risk.ports import ACCOUNTS_AT_ONCE, AccountValue, MarketView, Unavailable
from aadhi_risk.reservations import (
    OrderManager,
    account_marks,
    contract_facts,
    lock_account,
    losing_streak,
)
from aadhi_risk.triggers import PAUSE, movement_ratio

__all__ = ["TOPIC", "attach_monitor", "check", "check_all", "router"]

router = APIRouter()
log = logging.getLogger("aadhi.risk.monitor")
TOPIC: Final = "risk.limit/v1"
DAILY: Final = "MAX_DAILY_LOSS"
DRAWDOWN: Final = "MAX_DRAWDOWN_PCT"
STREAK: Final = "MAX_LOSING_STREAK"
MARGIN: Final = "MARGIN_SHORT"
_ZERO = Decimal(0)
_IN_FLIGHT = ("HELD", "WORKING")
_CONTRACTS = frozenset(kind.value for kind in engine.CONTRACTS)
_QUOTES_AT_ONCE: Final = 100
"""The most instruments the data service gives quotes for in one answer."""
_ASKED_AT_ONCE: Final = 8
_VALUE_KEPT: Final = 2.0
"""Seconds. An account is not judged on a value that waited longer than this for its turn."""


def _breach_model(row: dict[str, Any]) -> models.LimitBreach:
    return models.LimitBreach.model_validate(
        {
            "breach_id": row["breach_id"],
            "tenant_id": row["tenant_id"],
            "account_id": row["account_id"],
            "limit": row["limit_name"],
            "state": row["state"],
            "sequence": row["sequence"],
            "limit_value": row["limit_value"],
            "observed": row["observed"],
            "currency": row["currency"],
            "reached_at": row["reached_at"],
            "cleared_at": row["cleared_at"],
            "cleared_reason": row["cleared_reason"],
            "policy_version": row["policy_version"],
            "simulated": True,
        }
    )


async def _publish(conn: Any, row: dict[str, Any], now: datetime) -> None:
    breach = _breach_model(row)
    await queue_event(
        conn,
        new_event(TOPIC, breach, producer="risk", correlation_id=trace_id() or row["breach_id"],
                  sequence=row["sequence"], tenant_id=row["tenant_id"], event_time=now,
                  simulated=True),
    )  # fmt: skip


async def _accounts(conn: Any, now: datetime) -> list[str]:
    rows = await (
        await conn.execute(
            """
            SELECT account_id FROM positions WHERE quantity <> 0
            UNION SELECT account_id FROM reservations WHERE status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
            UNION SELECT account_id FROM limit_breaches WHERE state = 'REACHED'
            UNION SELECT account_id FROM reconciliation_cases WHERE status = 'OPEN'
            UNION SELECT account_id FROM closing_trades WHERE closed_at > %s
            ORDER BY account_id
            """,
            [now - PAUSE],
        )
    ).fetchall()
    return [r["account_id"] for r in rows]


async def _held(conn: Any, account_id: str) -> dict[str, Decimal]:
    return {
        r["instrument_id"]: r["quantity"]
        for r in await (
            await conn.execute(
                "SELECT instrument_id, quantity FROM positions WHERE account_id = %s", [account_id]
            )
        ).fetchall()
    }


async def _in_flight_barred(
    conn: Any, account_id: str, barred: Callable[[dict[str, Any]], bool]
) -> list[str]:
    """The orders in flight that ``barred`` holds for and that are not part of the way out.
    The oldest orders against a position keep their place, up to the size of the position. An
    order with an unknown outcome cannot be cancelled, so it takes its share first."""
    held = await _held(conn, account_id)
    rows = await (
        await conn.execute(
            "SELECT intent_id, instrument_id, side, remaining_quantity, venue, legal_subject, status "
            "FROM reservations WHERE account_id = %s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN') "
            "ORDER BY status <> 'LOCKED_UNKNOWN', created_at, reservation_id",
            [account_id],
        )
    ).fetchall()
    closing: dict[tuple[str, str], Decimal] = {}
    named = []
    for row in rows:
        key = (row["instrument_id"], row["side"])
        taken, quantity = closing.get(key, _ZERO), row["remaining_quantity"]
        unknown = row["status"] == "LOCKED_UNKNOWN"
        if (
            unknown
            or not barred(row)
            or engine.only_reduces(row["side"], quantity, held.get(key[0], _ZERO), taken)
        ):
            closing[key] = taken + quantity
        else:
            named.append(row["intent_id"])
    return named


async def _in_flight_adding(
    conn: Any, account_id: str, instruments: frozenset[str] | None = None
) -> list[str]:
    """The orders in flight that would add exposure, in ``instruments`` or in any."""
    held = await _held(conn, account_id)
    rows = await (
        await conn.execute(
            "SELECT intent_id, instrument_id, side, remaining_quantity FROM reservations "
            "WHERE account_id = %s AND status = ANY(%s) ORDER BY created_at, reservation_id",
            [account_id, list(_IN_FLIGHT)],
        )
    ).fetchall()
    return [
        r["intent_id"]
        for r in rows
        if (instruments is None or r["instrument_id"] in instruments)
        and adds_exposure(r["side"], r["remaining_quantity"], held.get(r["instrument_id"], _ZERO))
    ]


def _why_over(open_breach: dict[str, Any], policy_version: int, now: datetime) -> str:
    if open_breach["policy_version"] != policy_version:
        return "LIMIT_CHANGED"
    same_day = (
        open_breach["reached_at"].astimezone(RISK_DAY_ZONE).date()
        == now.astimezone(RISK_DAY_ZONE).date()
    )
    if open_breach["limit_name"] == DAILY and not same_day:
        return "NEW_DAY"
    return "RECOVERED"


async def _contract_quotes(risk: Risk, tenant: str, account_id: str) -> dict[str, models.Quote]:
    """Prices of everything an account with futures or options holds. Empty for any other,
    which costs it no question to the data service, and when nobody answers."""
    async with risk.db.tenant(tenant) as conn:
        rows = await (
            await conn.execute(
                "SELECT instrument_id, asset_class FROM positions "
                "WHERE account_id = %s AND quantity <> 0 ORDER BY instrument_id",
                [account_id],
            )
        ).fetchall()
    if risk.market is None or all(r["asset_class"] not in _CONTRACTS for r in rows):
        return {}
    ids = [r["instrument_id"] for r in rows]
    found: dict[str, models.Quote] = {}
    try:
        for start in range(0, len(ids), _QUOTES_AT_ONCE):
            found |= await risk.market.quotes(tenant, ids[start : start + _QUOTES_AT_ONCE])
    except Unavailable:
        log.warning("prices unavailable for the margin check")
    return found


async def _account(
    risk: Risk,
    tenant: str,
    account_id: str,
    value: AccountValue | None,
    quotes: dict[str, models.Quote],
) -> models.ReachedAccount | None:
    """One account, inside its own transaction and under the lock a decision takes."""
    async with risk.db.tenant(tenant) as conn:
        now = risk.clock()
        book = await lock_account(conn, tenant, account_id, now)
        policy = await latest_policy(conn, account_id)
        if policy is None or value is None:
            return None  # nothing can be said, so nothing is changed
        limits = effective(models.RiskLimits.model_validate(policy["limits"]))
        if value.currency != limits.currency:
            return None
        _, day_start, peak = account_marks(book, value, now)
        facts = engine.AccountFacts(
            currency=value.currency, equity=value.equity, day_start_equity=day_start, peak_equity=peak
        )  # fmt: skip
        seen = {
            DAILY: (engine.day_loss(facts), limits.max_daily_loss, limits.currency),
            DRAWDOWN: (engine.drawdown_pct(facts), limits.max_drawdown_pct, None),
        }
        streak = await losing_streak(conn, account_id)
        seen[STREAK] = (Decimal(streak.losses), Decimal(limits.max_losing_streak), None)
        over = {name: observed >= limit for name, (observed, limit, _) in seen.items()}
        # The run may still be there when its pause has ended: the account may go on.
        over[STREAK] = streak.pauses(limits.max_losing_streak, now)
        # What the contracts need against the cash that is free. An account without any needs
        # nothing. What cannot be worked out opens no breach and clears none.
        held = await contract_facts(conn, account_id, None, value, quotes)
        needed = _ZERO if held is None else contracts.margin_of(held.lines or ())
        free = value.equity if held is None else held.free_cash
        if needed is not None and free is not None:
            seen[MARGIN] = (free, needed, limits.currency)
            over[MARGIN] = needed > 0 and free < needed
        open_now = {
            r["limit_name"]: r
            for r in await (
                await conn.execute(
                    "SELECT * FROM limit_breaches WHERE account_id = %s AND state = 'REACHED' FOR UPDATE",
                    [account_id],
                )
            ).fetchall()
        }
        reached: list[str] = []
        for name, (observed, limit, currency) in seen.items():
            is_reached, was = over[name], open_now.get(name)
            # A breach measured against limits that have since changed is over; if the new
            # limit is reached as well, that is a new breach with its own ID.
            if was is not None and (not is_reached or was["policy_version"] != policy["version"]):
                row = await (
                    await conn.execute(
                        """
                        UPDATE limit_breaches SET state = 'CLEARED', sequence = 2, cleared_at = %s,
                                                  cleared_reason = %s, observed = %s
                        WHERE breach_id = %s RETURNING *
                        """,
                        [now, _why_over(was, policy["version"], now), observed, was["breach_id"]],
                    )
                ).fetchone()
                assert row is not None
                await _publish(conn, row, now)
                was = None
            if is_reached:
                reached.append(name)
                if was is None:
                    row = await (
                        await conn.execute(
                            """
                            INSERT INTO limit_breaches (tenant_id, breach_id, account_id, limit_name,
                                state, sequence, limit_value, observed, currency, reached_at,
                                policy_version)
                            VALUES (%s, %s, %s, %s, 'REACHED', 1, %s, %s, %s, %s, %s) RETURNING *
                            """,
                            [
                                tenant,
                                new_id("limit_breach"),
                                account_id,
                                name,
                                limit,
                                observed,
                                currency,
                                now,
                                policy["version"],
                            ],
                        )
                    ).fetchone()
                    assert row is not None
                    await _publish(conn, row, now)
        if not reached:
            return None
        return models.ReachedAccount.model_validate(
            {
                "account_id": account_id,
                # The caller needs the orders, whatever paused the account. Clients read these
                # names as a closed list, so the losing streak and the margin are in the event only.
                "limits": [name for name in reached if name in (DAILY, DRAWDOWN)],
                "intent_ids": await _in_flight_adding(conn, account_id),
            }
        )


async def _jumping(risk: Risk, tenant: str) -> dict[str, Decimal]:
    """How far each instrument with an order in flight moves now, in times its usual day.
    What cannot be known is left out: no resting order is cancelled on a guess."""
    if risk.market is None:
        return {}
    async with risk.db.tenant(tenant) as conn:
        rows = await (
            await conn.execute(
                "SELECT DISTINCT instrument_id, asset_class, underlying_instrument_id "
                "FROM reservations WHERE status = ANY(%s)",
                [list(_IN_FLIGHT)],
            )
        ).fetchall()
    # A future or option is judged on what it is a contract on (ADR 0071). One whose
    # underlying is not known cannot be judged, and is left out like anything unknown.
    judged_on: dict[str, str] = {}
    for row in rows:
        if row["asset_class"] in _CONTRACTS:
            if row["underlying_instrument_id"] is not None:
                judged_on[row["instrument_id"]] = row["underlying_instrument_id"]
        else:
            judged_on[row["instrument_id"]] = row["instrument_id"]
    moving = await movements(risk.market, tenant, sorted(set(judged_on.values())), risk.clock())
    return {name: moving[on] for name, on in judged_on.items() if on in moving}


async def movements(
    market: MarketView, tenant: str, instrument_ids: list[str], now: datetime
) -> dict[str, Decimal]:
    """The movement of each instrument for which it is known. One that cannot be priced
    leaves out itself and no other."""
    ids = sorted(instrument_ids)
    quotes: dict[str, models.Quote] = {}
    for start in range(0, len(ids), _QUOTES_AT_ONCE):
        quotes |= await _quotes(market, tenant, ids[start : start + _QUOTES_AT_ONCE])
    few = asyncio.Semaphore(_ASKED_AT_ONCE)

    async def ratio(quote: models.Quote) -> Decimal | None:
        mark = (quote.bid + quote.ask) / 2 if quote.bid and quote.ask else quote.last
        if quote.stale or quote.disputed or mark is None:
            return None
        try:
            async with few:
                days = await market.days(tenant, quote.instrument_id, now)
        except Unavailable:
            # Only this instrument is left out. Others may have a source that answers.
            log.warning("daily prices unavailable for the volatility check")
            return None
        return movement_ratio(days, mark)

    known = [quotes[i] for i in ids if i in quotes]
    ratios = await asyncio.gather(*(ratio(quote) for quote in known))
    return {q.instrument_id: r for q, r in zip(known, ratios, strict=True) if r is not None}


async def _quotes(market: MarketView, tenant: str, ids: list[str]) -> dict[str, models.Quote]:
    """The quotes there are. The data service answers for all of ``ids`` or for none, so when
    one of them is not the workspace's to see any more, each is asked for by itself."""
    found: dict[str, models.Quote] = {}
    try:
        found |= await market.quotes(tenant, ids)
        if not found and len(ids) > 1:
            for instrument_id in ids:
                found |= await market.quotes(tenant, [instrument_id])
    except Unavailable:
        log.warning("prices unavailable for the volatility check")
    return found


async def _adding_in_jumps(conn: Any, account_id: str, jumping: dict[str, Decimal]) -> list[str]:
    """The account's orders in flight that add exposure in an instrument that moves more than
    the account's limit allows."""
    policy = await latest_policy(conn, account_id)
    if policy is None or not jumping:
        return []
    limit = effective(models.RiskLimits.model_validate(policy["limits"])).max_volatility_ratio
    wild = frozenset(name for name, ratio in jumping.items() if ratio >= limit)
    return await _in_flight_adding(conn, account_id, wild) if wild else []


async def not_in_force(risk: Risk, tenant: str) -> list[models.ReachedAccount]:
    """Only the orders whose connector or legal rule is no longer in force. No price and no
    account value is asked for, so the answer is quick and does not depend on another service."""
    now = risk.clock()
    async with risk.db.tenant(tenant) as conn:
        on_record = await permits.current(conn)
        if all(p.state(now) == "IN_FORCE" for p in on_record):
            return []

        def barred(row: dict[str, Any]) -> bool:
            return not engine.permitted(on_record, row["venue"], row["legal_subject"], now)

        found = []
        for account_id in await _accounts(conn, now):
            named = await _in_flight_barred(conn, account_id, barred)
            if named:
                found.append(models.ReachedAccount(account_id=account_id, limits=[], intent_ids=named))  # fmt: skip
    return found


async def _values(
    risk: Risk, tenant: str, account_ids: list[str]
) -> dict[str, AccountValue] | None:
    """What the accounts are worth now, asked for with one question. One that cannot be known
    is missing. None when the question got no answer: then each is asked for by itself."""
    if risk.portfolio is None:
        return {}
    try:
        return await risk.portfolio.account_values(tenant, account_ids)
    except Unavailable:
        log.warning("account values unavailable for the loss limit check")
        return None


async def _value(risk: Risk, tenant: str, account_id: str) -> AccountValue | None:
    try:
        return await risk.portfolio.account_value(tenant, account_id) if risk.portfolio else None
    except Unavailable:
        return None


async def check(risk: Risk, tenant: str) -> list[models.ReachedAccount]:
    """Every account of the tenant that is at a loss limit now. Breaches are opened and
    cleared on the way. An account whose value the ledger cannot give is left as it was."""
    # Contracts that have ended are closed first, so the limits below see what is left.
    try:
        await expiry.place(risk, tenant)
        await expiry.settle(risk, tenant)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("closing ended contracts failed")
    async with risk.db.tenant(tenant) as conn:
        accounts = await _accounts(conn, risk.clock())
        unreconciled = await reconcile.open_accounts(conn)
        on_record = await permits.current(conn)
    jumping = await _jumping(risk, tenant)
    now = risk.clock()
    all_in_force = all(p.state(now) == "IN_FORCE" for p in on_record)

    def out_of_force(row: dict[str, Any]) -> bool:
        return not engine.permitted(on_record, row["venue"], row["legal_subject"], now)

    found: list[models.ReachedAccount] = []
    values: dict[str, AccountValue] | None = {}
    until, answered = 0, 0.0
    for place, account_id in enumerate(accounts):
        old = values is not None and time.monotonic() - answered > _VALUE_KEPT
        if place >= until or old:
            # The next accounts, just before they are looked at, and again when that takes long.
            until = place + ACCOUNTS_AT_ONCE
            values = await _values(risk, tenant, accounts[place:until])
            answered = time.monotonic()
        # Without an answer one account must not hide the others: each is asked for alone.
        value = (
            values.get(account_id) if values is not None else await _value(risk, tenant, account_id)
        )
        quotes = await _contract_quotes(risk, tenant, account_id)
        at_limit = await _account(risk, tenant, account_id, value, quotes)
        if at_limit is None and account_id in unreconciled:
            # Not at a loss limit, but its books do not reconcile: the same orders are named.
            async with risk.db.tenant(tenant) as conn:
                adding = await _in_flight_adding(conn, account_id)
            at_limit = models.ReachedAccount(account_id=account_id, limits=[], intent_ids=adding)
        async with risk.db.tenant(tenant) as conn:
            # Orders in an instrument that jumps, and, once a connector or a legal rule
            # ended, the orders that depend on it, are named too.
            ended = await _adding_in_jumps(conn, account_id, jumping)
            if not all_in_force:
                ended += await _in_flight_barred(conn, account_id, out_of_force)
        if ended:
            limits = at_limit.limits if at_limit else []
            named = dict.fromkeys([*(at_limit.intent_ids if at_limit else []), *ended])
            at_limit = models.ReachedAccount(account_id=account_id, limits=limits, intent_ids=list(named))  # fmt: skip
        if at_limit is not None:
            found.append(at_limit)
    return found


@router.post("/internal/v1/risk/limit-checks", response_model=models.LossLimitCheck)
async def check_loss_limits(
    principal: OrderManager, risk: RiskDep, not_in_force_only: bool = False
) -> models.LossLimitCheck:
    look = not_in_force if not_in_force_only else check
    items = await look(risk, principal.tenant_id)
    return models.LossLimitCheck(items=items, simulated=True)


async def check_all(risk: Risk) -> int:
    """The timer's round: every tenant with an account to watch. Returns how many accounts
    are at a limit."""
    if risk.database is None:
        return 0
    async with risk.db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.risk_monitor', 'on', true)")
        rows = await (
            await conn.execute("SELECT DISTINCT tenant_id FROM account_books ORDER BY tenant_id")
        ).fetchall()
    at_limit = 0
    for row in rows:
        try:
            at_limit += len(await check(risk, row["tenant_id"]))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("loss limit check failed for one tenant")
    return at_limit


def attach_monitor(app: FastAPI, risk: Risk, *, interval_seconds: float = 30.0) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def run() -> None:
        while True:
            try:
                await check_all(risk)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("loss limit round failed")
            await asyncio.sleep(interval_seconds)

    async def start() -> None:
        tasks.append(asyncio.create_task(run()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
