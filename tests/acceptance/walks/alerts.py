"""The halts of the step before reached the alert list through the real relay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    await p.deliver()
    # What an open app is told about: every result this workspace produced so far.
    assert {
        body["events"][0]["event_type"] for _, body in p.deliveries["control"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
    } >= {"order.state/v1", "trade.fill/v1", "ledger.posted/v1", "risk.decision/v1", "risk.halt/v1"}  # fmt: skip
    await p.call("createStreamTicket", who)
    today = datetime.now(UTC).date()
    used = await p.call(
        "getUsage",
        ws.admin,
        params={"from": str(today - timedelta(days=1)), "to": str(today + timedelta(days=1))},
    )
    assert {t["meter"] for t in used["totals"] if t["quantity"]} >= {
        "ORDER_CHECKS",
        "FILLS",
        "IMPORTS",
    }, used
    found = (await p.call("listAlerts", who))["items"]
    halts = {a["status"]: a["alert_id"] for a in found if a["kind"] == "HALT"}
    assert set(halts) == {"OPEN", "RESOLVED"}, found
    ws.own(*(a["alert_id"] for a in found))
    ws.twins[halts["RESOLVED"]] = halts["OPEN"]
    await p.call("acknowledgeAlert", who, alert_id=halts["RESOLVED"])
    risk = await p.service("risk", ws.tenant_id)
    heard = next(
        body for _, body in p.deliveries["control"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
        and body["events"][0]["event_type"] == "risk.halt/v1"
    )  # fmt: skip
    again = await p.call("applyAlertEvents", risk, json=heard)
    assert again["ignored"] == 1, again


WALK = Walk(
    order=100,
    run=walk,
    everyone={"listAlerts", "createStreamTicket"},
    keeps_own_copy={"applyAlertEvents"},
    carries_tenant={"applyAlertEvents"},
)
