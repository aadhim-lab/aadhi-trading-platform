"""Limits, reservations, mandates and halts. It ends with the account halted."""

from __future__ import annotations

from datetime import timedelta

from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id

from .._platform import R, Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who, officer = ws.platform, ws.manager, ws.officer
    oms = await p.service("oms", ws.tenant_id)
    await p.call("getRiskPolicy", who, account_id=ws.account)
    careful = await p.call("suggestRiskLimits", who, account_id=ws.account)
    assert careful["simulated"] is True and careful["limits"]["max_leverage"] == "1", careful
    standing = await p.call("getRiskStatus", who, account_id=ws.account)
    assert standing["simulated"] is True and standing["state"] in ("OK", "NEAR_LIMIT", "REACHED", "UNKNOWN")  # fmt: skip
    pauses = await p.call("getRiskPauses", who, account_id=ws.account)
    assert pauses["simulated"] is True and pauses["paused_until"] is None
    await p.call(
        "updateRiskPolicy", officer, account_id=ws.account, headers={"If-Match": '"1"'},
        json=limits(),
    )  # fmt: skip
    assert (await p.call("previewRisk", oms, json=await ws.intent()))["would_be_accepted"]
    held = [await ws.reserve() for _ in range(6)]
    assert {d["outcome"] for d in held} == {"APPROVED"}, held
    spare = [d["reservation"]["reservation_id"] for d in held]
    ws.own(*spare, *(d["risk_decision_id"] for d in held))
    ws.twins |= dict(zip(spare[:3], spare[3:], strict=True))
    await p.call(
        "confirmRiskReservation", oms, reservation_id=spare[0],
        json={"intent_hash": held[0]["intent_hash"]},
    )  # fmt: skip
    await p.call(
        "releaseRiskReservation", oms, reservation_id=spare[1], json={"reason": "CANCELED"}
    )
    await p.call(
        "markRiskReservationUnknown", oms, reservation_id=spare[2],
        json={"evidence_ref": "acceptance"},
    )  # fmt: skip
    await p.call(
        "releaseRiskReservation", oms, reservation_id=spare[2],
        json={"reason": "CANCELED", "evidence_ref": "reconciled"},
    )  # fmt: skip
    await p.call("listRiskEvents", who)
    watched = await p.call("checkLossLimits", oms)
    assert watched["simulated"] is True and watched["items"] == [], "no loss limit is reached"

    # Risk heard of the imported trades too, and counts each one once.
    ingress = await p.service("ingress", ws.tenant_id)
    imported = next(
        body for _, body in p.deliveries["risk"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
        and body["events"][0]["event_type"] == "import.trade/v1"
    )  # fmt: skip
    counted = await p.call("applyRiskEvents", ingress, json=imported)
    assert counted["duplicates"] == 1 and counted["applied"] == 0, counted

    terms = {
        "account_id": ws.account, "strategy_version_ids": [new_id("strategy_version")],
        "instrument_ids": [ws.instrument], "mode": "PAPER",
        "max_capital": {"amount": "50000", "currency": "INR"},
        "max_loss": {"amount": "5000", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(days=5)).isoformat(),
    }  # fmt: skip
    mandates = [(await p.call("createMandate", who, json=terms))["mandate_id"] for _ in range(2)]
    ws.twins[mandates[0]] = mandates[1]
    ws.own(*mandates)
    await p.call("approveMandate", officer, mandate_id=mandates[0])
    # A rebalancing proposal stays inside that approved mandate. It places nothing.
    proposal = await p.call(
        "proposeRebalance", who,
        json={"account_id": ws.account, "mandate_id": mandates[0],
              "strategy_version_id": terms["strategy_version_ids"][0],
              "targets": [{"instrument_id": ws.instrument, "weight_pct": "10"}]},
    )  # fmt: skip
    assert proposal["simulated"] is True and len(proposal["lines"]) == 1, proposal
    assert proposal["lines"][0]["action"] in ("BUY", "SELL", "NONE"), proposal
    await p.call("revokeMandate", who, mandate_id=mandates[0])
    await p.call("listMandates", who)

    lifted = await ws.halt(who)
    await p.call("listHalts", who)
    await p.call(
        "resumeHalt", officer, halt_id=lifted["halt_id"],
        json={"approval_note": "Checked and reconciled.", "reconciliation_confirmed": True},
    )  # fmt: skip
    still = await ws.halt(who)
    ws.twins[lifted["halt_id"]] = still["halt_id"]


WALK = Walk(
    order=90,
    run=walk,
    everyone={"listMandates", "listRiskEvents", "listHalts"},
    lacks={"updateRiskPolicy": R.TRADER_OPERATOR, "createMandate": R.RISK_OFFICER},
    keeps_own_copy={"updateRiskPolicy", "createMandate", "createHalt", "applyRiskEvents"},
    carries_tenant={"reserveRisk", "previewRisk", "applyRiskEvents"},
    risk_answers={"previewRisk", "reserveRisk"},
)
