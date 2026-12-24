"""An account reached two of its loss limits, as the risk service reports it."""

from __future__ import annotations

from datetime import UTC, datetime

from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    events = []
    for limit, currency in (("MAX_DAILY_LOSS", "INR"), ("MAX_DRAWDOWN_PCT", None)):
        breach = models.LimitBreach.model_validate(
            {
                "breach_id": new_id("limit_breach"), "tenant_id": ws.tenant_id,
                "account_id": ws.account, "limit": limit, "state": "REACHED", "sequence": 1,
                "limit_value": "10", "observed": "10.5", "currency": currency,
                "reached_at": datetime.now(UTC), "policy_version": 1, "simulated": True,
            }
        )  # fmt: skip
        events.append(
            new_event(
                "risk.limit/v1", breach, producer="risk", correlation_id="t", sequence=1,
                tenant_id=ws.tenant_id,
            ).to_wire()
        )  # fmt: skip
    await p.call("applyAlertEvents", await p.service("risk", ws.tenant_id), json={"events": events})
    seen, kept = (n["notice_id"] for n in (await p.call("listAccountNotices", who))["items"])
    ws.own(seen, kept)
    ws.twins[seen] = kept
    await p.call("acknowledgeAccountNotice", who, notice_id=seen)


WALK = Walk(
    order=115,
    run=walk,
    everyone={"listAccountNotices"},
)
