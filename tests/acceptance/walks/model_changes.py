"""A governed change of the cost model: proposed on a holdout, promoted, rolled back."""

from __future__ import annotations

from datetime import timedelta

from .._platform import R, Workspace
from ..services.research import STAND_IN_SCHEDULE
from . import Walk


async def walk(ws: Workspace) -> None:
    p, officer, admin = ws.platform, ws.officer, ws.admin
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    now = p.market_clock()
    made = await p.call(
        "createCostCalibration", officer,
        json={
            "venue_id": "PAPER", "asset_class": terms["asset_class"],
            "currency": terms["quote_currency"],
            "from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat(),
        },
    )  # fmt: skip
    calibration = made["items"][0]["calibration_id"]
    ws.own(calibration, account=False)
    await p.call(
        "decideCostCalibration", admin, calibration_id=calibration, json={"decision": "APPROVE"}
    )
    # A walk cannot make the thirty later orders a holdout needs: see ``HeldOutOrders``.
    p.apps["research"].state.held_out_orders.stand_in(ws.tenant_id)
    p.advance(seconds=1)
    change = await p.call(
        "proposeModelChange", officer,
        json={"calibration_id": calibration, "to_version": STAND_IN_SCHEDULE.version},
    )  # fmt: skip
    assert change["status"] == "PROPOSED" and change["holdout"]["passes"] is True, change
    ws.own(change["model_change_id"], change["record_id"], account=False)
    assert change["model_change_id"] in str(await p.call("listModelChanges", ws.manager))
    # A second person promotes it to a canary. It is rolled back at once, so that nothing
    # else on this platform is priced with a version only this platform has.
    for action, more in (("PROMOTE", {"canary_percent": 10}), ("ROLL_BACK", {})):
        change = await p.call(
            "transitionModelChange", admin, model_change_id=change["model_change_id"],
            json={"action": action, **more},
        )  # fmt: skip
    assert change["status"] == "ROLLED_BACK", change
    signed = await p.call("getDecisionTimeline", officer, decision_id=change["record_id"])
    assert [e["payload"]["action"] for e in signed["events"]] == [
        "PROPOSED", "PROMOTED", "ROLLED_BACK",
    ]  # fmt: skip


WALK = Walk(
    order=76,
    run=walk,
    # Model changes are for research, risk, compliance and the administrator.
    lacks={"listModelChanges": R.TRADER_OPERATOR, "proposeModelChange": R.TRADER_OPERATOR},
)
