"""Reached price alerts, the personal half of the bell (ADR 0026).

The data service owns the price alert and decides when it is reached. This keeps what its
owner has not seen yet. Every query names the owner: nobody else sees a notice, whatever
their role.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.ids import new_id

__all__ = ["model", "record"]


async def record(conn: Connection, tenant_id: str, at: datetime, alert: models.PriceAlert) -> bool:
    """Keep a notice for a reached price. False when the event says nothing was reached."""
    if alert.status != "TRIGGERED":
        return False
    side = "above" if alert.condition == "ABOVE" else "below"
    kind = "a generated price" if alert.simulated else "a real market price"
    reached = (
        f"{alert.triggered_price:f} {alert.currency}, {kind}" if alert.triggered_price else kind
    )
    detail = f"The price was {reached}."
    if alert.sharing_notice:  # the line stays with the price wherever it is shown (V3-14.05)
        detail += f" {alert.sharing_notice}"
    if alert.note:
        detail += f" Your note: {alert.note}"
    await conn.execute(
        """
        INSERT INTO price_notices (notice_id, tenant_id, user_id, price_alert_id, instrument_id,
                                   title, detail, first_at, last_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, price_alert_id) WHERE acknowledged_at IS NULL DO UPDATE
          SET occurrences = price_notices.occurrences + 1, title = excluded.title,
              detail = excluded.detail, last_at = greatest(price_notices.last_at, excluded.last_at)
        """,
        [
            new_id("alert"),
            tenant_id,
            alert.user_id,
            alert.price_alert_id,
            alert.instrument_id,
            f"{alert.symbol} is {side} {alert.price:f} {alert.currency}",
            detail,
            at,
            at,
        ],
    )
    return True


def model(row: dict[str, Any]) -> models.PriceNotice:
    fields = {name: value for name, value in row.items() if name not in {"tenant_id", "user_id"}}
    status = (
        models.AlertStatus.OPEN if row["acknowledged_at"] is None else models.AlertStatus.RESOLVED
    )
    # Nothing in this build is live, so every notice is about simulated trading.
    return models.PriceNotice.model_validate(fields | {"status": status, "simulated": True})
