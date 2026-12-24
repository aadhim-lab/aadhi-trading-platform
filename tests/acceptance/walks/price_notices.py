"""Two prices this person asked to watch were reached, as the data service reports it."""

from __future__ import annotations

from datetime import UTC, datetime

from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    now = datetime.now(UTC)
    events = []
    for _ in range(2):
        reached = models.PriceAlert.model_validate(
            {
                "price_alert_id": new_id("price_alert"), "user_id": who.user_id,
                "instrument_id": new_id("instrument"), "symbol": "SIMBANK", "venue": "SIM",
                "condition": "ABOVE", "price": "120.00", "currency": "INR",
                "status": "TRIGGERED", "created_at": now, "triggered_at": now,
                "triggered_price": "120.35", "data_source": "SYNTHETIC", "simulated": True,
            }
        )  # fmt: skip
        events.append(
            new_event(
                "market.alert.triggered/v1", reached, producer="data", correlation_id="t",
                sequence=0, tenant_id=ws.tenant_id,
            ).to_wire()
        )  # fmt: skip
    data = await p.service("data", ws.tenant_id)
    await p.call("applyAlertEvents", data, json={"events": events})
    seen, kept = (n["notice_id"] for n in (await p.call("listPriceNotices", who))["items"])
    ws.own(seen, kept, account=False)
    ws.twins[seen] = kept
    await p.call("acknowledgePriceNotice", who, notice_id=seen)


WALK = Walk(
    order=110,
    run=walk,
    everyone={"listPriceNotices"},
)
