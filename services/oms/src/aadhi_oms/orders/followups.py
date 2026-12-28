"""What risk and the Passport are still to be told, stored with the change it reports.

A fill is stored in one step with the word of it for risk, and that word is delivered a moment
later. In between risk does not know the position. ``tell_risk_first`` closes that gap where
it matters: before risk is asked about an order that would close what it has not heard of.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aadhi_contracts import models

from aadhi_oms.orders.ports import Refused, Unavailable

if TYPE_CHECKING:
    from aadhi_oms.orders.core import Oms

__all__ = ["deliver", "tell_risk_first", "ways_out_risk_cannot_see"]

log = logging.getLogger("aadhi.oms.worker")
_SETTLED_REFUSALS = (404, 409, 410, 422, 423)


async def deliver(
    oms: Oms, tenant_id: str, account_id: str | None = None, instrument_id: str | None = None
) -> int:
    """Deliver follow-ups in order: all of them, or those of the orders of one account in one
    instrument. An order's later follow-ups wait for its earlier ones."""
    if oms.risk is None or oms.passport is None:
        return 0
    async with oms.db.tenant(tenant_id) as conn:
        cursor = await conn.execute(
            """
            SELECT f.*, o.reservation_id, o.decision_id FROM follow_ups f
            JOIN orders o USING (order_id) WHERE f.done_at IS NULL
              AND (%(a)s::text IS NULL OR o.account_id = %(a)s)
              AND (%(i)s::text IS NULL OR o.intent->>'instrument_id' = %(i)s)
            ORDER BY f.follow_up_id LIMIT 500
            """,
            {"a": account_id, "i": instrument_id},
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


async def ways_out_risk_cannot_see(oms: Oms, tenant_id: str) -> set[tuple[str, str, str]]:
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


async def tell_risk_first(oms: Oms, intent: models.OrderIntent) -> None:
    """Before risk is asked about an order against fills it has not heard of, tell it of them.
    Otherwise the sale of what was bought a moment ago looks like one that opens a short, and
    is refused while the account is paused. If it cannot be told, it decides on what it knows."""
    way = (intent.account_id, intent.instrument_id, intent.side.value)
    try:
        if way in await ways_out_risk_cannot_see(oms, intent.tenant_id):
            await deliver(oms, intent.tenant_id, intent.account_id, intent.instrument_id)
    except Exception:  # the worker delivers it on its next pass
        log.exception("could not tell risk of the fills of %s first", intent.account_id)
