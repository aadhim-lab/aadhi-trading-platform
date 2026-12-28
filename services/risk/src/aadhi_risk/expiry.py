"""Futures and options that have ended (ADR 0071).

A contract's end is kept with its position. Once it has passed, the position is closed at
the final settlement price the market data service states, the same fact the ledger closes
from. Risk asks for it; nothing is pushed, so nothing can be lost or arrive twice.

While the data service has no final price, or does not answer, the position stays as it is,
valued at the last price risk saw. A price of zero is a real final price: an option that
ended worthless.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from aadhi_contracts import models

from aadhi_risk.context import Risk
from aadhi_risk.ports import Unavailable
from aadhi_risk.reservations import apply_fill, lock_account

__all__ = ["AT_ONCE", "place", "settle"]

log = logging.getLogger("aadhi.risk.expiry")
AT_ONCE = 100
"""The most contracts the data service answers for in one request."""
_ZERO = Decimal(0)
_UNPLACED = (
    "(asset_class IS NULL OR (asset_class IN ('FUTURE', 'OPTION') "
    "AND (expiry IS NULL OR underlying_instrument_id IS NULL)))"
)
"""A position that does not say where it belongs or, for a contract, its terms."""


async def _finals(risk: Risk, tenant: str, ids: list[str]) -> dict[str, models.FinalSettlement]:
    """The final settlement of each contract that has one. The data service answers for all
    that were asked or, if one of them is not the workspace's to see, for none: then each
    is asked for by itself."""
    assert risk.market is not None
    found: dict[str, models.FinalSettlement] = {}
    for start in range(0, len(ids), AT_ONCE):
        part = ids[start : start + AT_ONCE]
        try:
            answer = await risk.market.final_settlements(tenant, part)
            if answer is None and len(part) > 1:
                for instrument_id in part:
                    found |= await risk.market.final_settlements(tenant, [instrument_id]) or {}
            else:
                found |= answer or {}
        except Unavailable:
            log.warning("final settlement prices unavailable")
    return found


async def place(risk: Risk, tenant: str) -> int:
    """Look up where the tenant's positions belong and when they end, for those that do not
    say: they were opened before risk kept it, or while the data service did not answer.
    Returns how many were filled in. What the data service does not know stays unknown. A
    round goes on where the last one ended, so what nobody knows never holds up the rest."""
    if risk.market is None:
        return 0
    async with risk.db.tenant(tenant) as conn:
        rows = await (
            await conn.execute(
                "SELECT DISTINCT instrument_id FROM positions WHERE quantity <> 0 "  # noqa: S608 - a fixed condition
                f"AND {_UNPLACED} "
                "AND instrument_id > %s ORDER BY instrument_id LIMIT %s",
                [risk.placed_up_to.get(tenant, ""), AT_ONCE],
            )
        ).fetchall()
    if len(rows) < AT_ONCE:
        risk.placed_up_to.pop(tenant, None)  # the last of them: the next round starts over
    placed = 0
    for row in rows:
        try:
            instrument = await risk.market.instrument(tenant, row["instrument_id"])
        except Unavailable:
            log.warning("instruments unavailable: positions stay unplaced until the next round")
            break
        if len(rows) == AT_ONCE:
            risk.placed_up_to[tenant] = row["instrument_id"]
        if instrument is None:
            continue
        async with risk.db.tenant(tenant) as conn:
            done = await conn.execute(
                "UPDATE positions SET venue = COALESCE(venue, %s), asset_class = %s, "  # noqa: S608 - a fixed condition
                "expiry = COALESCE(expiry, %s), "
                "underlying_instrument_id = COALESCE(underlying_instrument_id, %s), "
                "option_type = COALESCE(option_type, %s), strike = COALESCE(strike, %s) "
                "WHERE instrument_id = %s "
                f"AND {_UNPLACED}",
                [instrument.venue, instrument.asset_class.value, instrument.expiry,
                 instrument.underlying_instrument_id,
                 instrument.option_type.value if instrument.option_type else None, instrument.strike,
                 row["instrument_id"]],
            )  # fmt: skip
            placed += done.rowcount
    return placed


async def settle(risk: Risk, tenant: str, now: datetime | None = None) -> int:
    """Close the tenant's positions in contracts that have ended and have a final
    settlement price. Returns how many positions were closed. One that cannot be closed is
    logged and never holds back the others."""
    if risk.market is None:
        return 0
    now = now or risk.clock()
    async with risk.db.tenant(tenant) as conn:
        ended = await (
            await conn.execute(
                "SELECT account_id, instrument_id FROM positions "
                "WHERE quantity <> 0 AND expiry IS NOT NULL AND expiry <= %s "
                "ORDER BY account_id, instrument_id",
                [now],
            )
        ).fetchall()
    if not ended:
        return 0
    finals = await _finals(risk, tenant, sorted({row["instrument_id"] for row in ended}))
    closed = 0
    for row in ended:
        final = finals.get(row["instrument_id"])
        if final is None or final.settled_at > now or final.price < 0 or not final.simulated:
            continue
        try:
            async with risk.db.tenant(tenant) as conn:
                closed += await _close(conn, tenant, row["account_id"], final, now)
        except Exception:
            log.exception("a position in an ended contract could not be closed")
    return closed


async def _close(
    conn: Any, tenant: str, account_id: str, final: models.FinalSettlement, now: datetime
) -> int:
    await lock_account(conn, tenant, account_id)
    position = await (
        await conn.execute(
            "SELECT * FROM positions WHERE account_id = %s AND instrument_id = %s FOR UPDATE",
            [account_id, final.instrument_id],
        )
    ).fetchone()
    if position is None or position["quantity"] == 0 or position["expiry"] is None:
        return 0
    if position["expiry"] > now:
        return 0
    if position["currency"] != final.currency:
        # Conversion between currencies is not built: the position is kept as it is.
        log.warning("a final settlement price is in another currency than the position")
        return 0
    held: Decimal = position["quantity"]
    before: Decimal = position["realized_pnl"]
    await apply_fill(
        conn,
        {
            "tenant_id": tenant,
            "account_id": account_id,
            "instrument_id": final.instrument_id,
            "side": "SELL" if held > 0 else "BUY",
            "currency": position["currency"],
            "multiplier": position["multiplier"],
            "mandate_id": None,
        },
        abs(held),
        final.price,
        now,
    )
    after = await (
        await conn.execute(
            "SELECT realized_pnl FROM positions WHERE account_id = %s AND instrument_id = %s",
            [account_id, final.instrument_id],
        )
    ).fetchone()
    assert after is not None
    await conn.execute(
        "UPDATE strategy_positions SET quantity = 0, updated_at = %s "
        "WHERE account_id = %s AND instrument_id = %s",
        [now, account_id, final.instrument_id],
    )
    await conn.execute(
        """
        INSERT INTO contract_settlements (tenant_id, account_id, instrument_id, settled_at, part,
                                          quantity, price, currency, realized, data_source,
                                          applied_at, simulated)
        SELECT %s, %s, %s, %s,
               1 + (SELECT count(*) FROM contract_settlements
                     WHERE account_id = %s AND instrument_id = %s AND settled_at = %s),
               %s, %s, %s, %s, %s, %s, true
        """,
        [tenant, account_id, final.instrument_id, final.settled_at,
         account_id, final.instrument_id, final.settled_at, held, final.price,
         final.currency, after["realized_pnl"] - before, final.data_source.value, now],
    )  # fmt: skip
    return 1
