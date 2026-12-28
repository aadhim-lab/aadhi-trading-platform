"""AT-13.15 on the whole platform: an idea is scored on what the market data service
lists, and it reaches an order only through the risk service."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from .._platform import Platform, Workspace


@pytest.mark.scenario("AT-13.15")
@pytest.mark.req("V3-09.12", "V3-09.17")
async def test_an_idea_is_scored_on_the_listed_market_and_ordered_only_through_risk(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    research = await p.service("research", ws.tenant_id)
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)

    async def idea(**fields: Any) -> dict[str, Any]:
        answer = await p.call("submitOpportunity", research, json=await ws.opportunity(**fields))
        models.DecisionEvidence.model_validate(answer)
        return dict(answer["candidate"])

    # Scored after every cost, with the venue's own order sizes, whatever the sender says.
    good = await idea(venue_precision={"lot_size": "1000000"})
    assert good["decision_code"] == "PROPOSED", good["reason_codes"]
    sizes = good["venue_precision"]
    assert Decimal(sizes["lot_size"]) == Decimal(terms["lot_size"])
    assert Decimal(sizes["min_quantity"]) == Decimal(terms["min_quantity"])
    scored, costs = good["opportunity_score"], good["cost_breakdown"]
    assert [s["name"] for s in scored["scenarios"]] == ["ADVERSE", "EXPECTED", "FAVOURABLE"]
    assert scored["scenarios"][1]["net_edge"] == good["net_edge"]
    assert Decimal(costs["execution_failure"]) > 0 and Decimal(costs["spread"]) > 0
    assert {c["component"] for c in good["cost_coverage"]} == {"FUNDING", "BORROW", "CARRY", "FX", "EXECUTION_FAILURE"}  # fmt: skip
    listed = {c["candidate_id"]: c for c in (await p.call("listOpportunities", who))["items"]}
    assert listed[good["candidate_id"]]["opportunity_score"] == scored

    # Not a whole number of the venue's lots: refused, and it says so.
    odd = str(10 * Decimal(terms["min_quantity"]) + Decimal(terms["lot_size"]) / 2)
    refused = await idea(quantity=odd)
    assert (refused["decision_code"], refused["reason_codes"]) == ("REJECTED", ["INELIGIBLE"])
    assert refused["size_breaches"] == ["LOT_SIZE"]
    # A sale has to show the holding it sells from.
    sale = await idea(forecast=("0.95", "0.97", "1.005"), side="SELL")
    assert (sale["decision_code"], sale["reason_codes"]) == ("NO_TRADE", ["INCOMPLETE_EVIDENCE"])
    assert "available_quantity" in [a["field"] for a in sale["absences"]]

    # A strategy with no tested forecast has no candidate at all.
    bots = await p.service("oms", ws.tenant_id)
    first = await ws.opportunity()
    signal = {
        "account_id": ws.account, "strategy_version_id": new_id("strategy_version"),
        "instrument_id": ws.instrument, "venue_id": "PAPER", "asset_class": terms["asset_class"],
        "side": "BUY", "quantity": first["quantity"], "currency": terms["quote_currency"],
        "bar_time": first["observation_time"], "expiry_time": first["expiry_time"], "mode": "PAPER",
    }  # fmt: skip
    untested = await p.ask("submitSignal", bots, json=signal)
    assert untested.status_code == 422 and untested.json()["reason_codes"] == ["NO_TESTED_FORECAST"]
    assert len((await p.call("listOpportunities", who))["items"]) == 3

    # The proposal is not an order. The order goes to the risk service, which decides in its
    # own signed words: within the limits it is approved, beyond its budget it is not.
    evidence = await p.call("getOpportunityEvidence", who, candidate_id=good["candidate_id"])
    assert evidence["risk_decision"] is None
    within = await ws.order(decision_id=good["decision_id"])
    order = await p.call("submitOrder", who, json=within)
    decided = (await p.call("getOpportunityEvidence", who, candidate_id=good["candidate_id"]))["risk_decision"]  # fmt: skip
    models.RiskDecision.model_validate(decided)
    assert decided["risk_decision_id"] == order["risk_decision_id"] and decided["outcome"] == "APPROVED"  # fmt: skip
    assert decided["simulated"] is True

    second = await idea()
    beyond = await ws.order(decision_id=second["decision_id"])
    await p.call("submitOrder", who, json={**beyond, "quantity": "100000000"})
    over = (await p.call("getOpportunityEvidence", who, candidate_id=second["candidate_id"]))["risk_decision"]  # fmt: skip
    assert (over["outcome"], over["reason_codes"]) == ("REJECTED", ["RISK_LIMIT"])
    passport = await p.call("getDecisionPassport", who, decision_id=second["decision_id"])
    assert passport["order_refs"] == [] and passport["fill_refs"] == []
