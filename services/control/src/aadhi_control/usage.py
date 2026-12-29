"""How much a workspace uses, counted from events (ADR 0030).

Counts only. There are no plans and no prices yet, so nothing here is an amount of money and
nothing is refused because of it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.db import Connection

__all__ = ["METERS", "count"]

METERS: Final = {
    "risk.decision/v1": models.UsageMeter.ORDER_CHECKS,
    "trade.fill/v1": models.UsageMeter.FILLS,
    "backtest.completed/v1": models.UsageMeter.BACKTESTS,
    "import.applied/v1": models.UsageMeter.IMPORTS,
}


async def count(conn: Connection, tenant_id: str, events: Sequence[models.EventEnvelope]) -> None:
    """Add events to the day they happened on, in the caller's transaction. An event that
    was counted before is not counted again."""
    metered = {e.event_id: e for e in events if e.event_type in METERS}
    if not metered:
        return
    await conn.execute("DELETE FROM usage_events_seen WHERE seen_at < now() - interval '7 days'")
    rows = await (
        await conn.execute(
            "INSERT INTO usage_events_seen (tenant_id, event_id) SELECT %s, unnest(%s::text[]) "
            "ON CONFLICT DO NOTHING RETURNING event_id",
            [tenant_id, sorted(metered)],
        )
    ).fetchall()
    new = [metered[row["event_id"]] for row in rows]
    added: Counter[tuple[date, str]] = Counter(
        (e.event_time.astimezone(UTC).date(), METERS[e.event_type].value) for e in new
    )
    for (day, meter), quantity in sorted(added.items()):
        await conn.execute(
            """
            INSERT INTO usage_daily (tenant_id, day, meter, quantity) VALUES (%s, %s, %s, %s)
            ON CONFLICT (tenant_id, day, meter)
            DO UPDATE SET quantity = usage_daily.quantity + excluded.quantity
            """,
            [tenant_id, day, meter, quantity],
        )
    # Fills per account, kept a few days for the daily summary (ADR 0087).
    filled: Counter[tuple[str, datetime]] = Counter(
        (str(e.payload["account_id"]), _quarter(e.event_time))
        for e in new
        if e.event_type == "trade.fill/v1"
    )
    for (account_id, quarter), fills in sorted(filled.items()):
        await conn.execute(
            """
            INSERT INTO account_fills (tenant_id, account_id, quarter, fills)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (tenant_id, account_id, quarter)
            DO UPDATE SET fills = account_fills.fills + excluded.fills
            """,
            [tenant_id, account_id, quarter, fills],
        )
    if filled:
        await conn.execute("DELETE FROM account_fills WHERE quarter < now() - interval '7 days'")


def _quarter(at: datetime) -> datetime:
    at = at.astimezone(UTC)
    return at - timedelta(minutes=at.minute % 15, seconds=at.second, microseconds=at.microsecond)
