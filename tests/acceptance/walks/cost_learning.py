"""Cost analysis has told VORO what the fill cost; a person reviews the comparison."""

from __future__ import annotations

from datetime import timedelta

from .._platform import R, Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, officer = ws.platform, ws.officer
    analysed = next(
        body for _, body in p.deliveries["research"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
        and body["events"][0]["event_type"] == "tca.calculated/v1"
    )  # fmt: skip
    tca = await p.service("tca", ws.tenant_id)
    again = await p.call("applyCostObservations", tca, json=analysed)
    assert again["applied"] == 0 and again["duplicates"] == again["received"], again
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    # The simulated venue stamps a fill a moment ahead (its latency). A window cannot
    # end in the future, so the fill is in it only once that moment has passed.
    p.advance(seconds=1)
    now = p.market_clock()
    made = await p.call(
        "createCostCalibration", officer,
        json={
            "venue_id": "PAPER", "asset_class": terms["asset_class"],
            "currency": terms["quote_currency"],
            "from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat(),
        },
    )  # fmt: skip
    assert made["simulated"] is True, made
    calibration = made["items"][0]["calibration_id"]
    ws.own(calibration, account=False)  # a calibration belongs to the workspace
    assert calibration in str(await p.call("listCostCalibrations", ws.manager))
    decided = await p.call(
        "decideCostCalibration", officer, calibration_id=calibration,
        json={"decision": "APPROVE"},
    )  # fmt: skip
    assert decided["status"] == "APPROVED", decided


WALK = Walk(
    order=75,
    run=walk,
    # Cost calibrations are for research, risk, compliance and the administrator.
    lacks={"listCostCalibrations": R.TRADER_OPERATOR, "createCostCalibration": R.TRADER_OPERATOR},
    keeps_own_copy={"applyCostObservations"},
    carries_tenant={"applyCostObservations"},
)
