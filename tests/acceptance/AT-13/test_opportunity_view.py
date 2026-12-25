"""AT-13.12: what a person reads about an idea, up to what risk decided about it."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models

from .._platform import Platform, Workspace


@pytest.mark.scenario("AT-13.12")
@pytest.mark.req("V3-13.16")
async def test_an_idea_can_be_read_from_its_costs_to_what_risk_decided(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    research = await p.service("research", ws.tenant_id)

    async def idea(**fields: Any) -> dict[str, Any]:
        answer = await p.call("submitOpportunity", research, json=await ws.opportunity(**fields))
        return dict(answer["candidate"])

    async def read(candidate: dict[str, Any], caller: Any = who) -> dict[str, Any]:
        evidence: dict[str, Any] = await p.call(
            "getOpportunityEvidence", caller, candidate_id=candidate["candidate_id"]
        )
        return evidence

    good, too_much, declined = await idea(), await idea(), await idea(confidence="0.10")
    elsewhere = await idea(account_id=await ws.another_account())

    # The list: time, expiry, costs, confidence, who proposed it on which data, and why not.
    listed = {c["candidate_id"]: c for c in (await p.call("listOpportunities", who))["items"]}
    assert set(listed) == {c["candidate_id"] for c in (good, too_much, declined, elsewhere)}
    one = listed[good["candidate_id"]]
    assert one["observation_time"] < one["expiry_time"]
    assert one["cost_breakdown"]["total"] and one["net_edge"] and one["threshold"]
    assert one["confidence"] and one["strategy_version"] == "momentum@3"
    assert one["policy_version"] and one["assumptions_id"] and one["quote"]["snapshot_id"]
    refusal = listed[declined["candidate_id"]]
    assert (refusal["decision_code"], refusal["reason_codes"]) == ("NO_TRADE", ["LOW_CONFIDENCE"])
    only = await p.call("listOpportunities", who, params={"account_id": ws.account})
    assert elsewhere["candidate_id"] not in {c["candidate_id"] for c in only["items"]}

    # Before risk is asked nothing is said for it. Afterwards its own signed words are shown.
    for candidate in (good, too_much, declined):
        evidence = await read(candidate)
        assert evidence["risk_decision"] is None and evidence["plain_reason"]
        assert evidence["cost_basis"] and evidence["attestation"]["result"] == "ATTESTED"
    for candidate, quantity in ((good, None), (too_much, "100000000")):
        body = await ws.order(decision_id=candidate["decision_id"])
        order = await p.call("submitOrder", who, json={**body, "quantity": quantity or body["quantity"]})  # fmt: skip
        decided = (await read(candidate))["risk_decision"]
        models.RiskDecision.model_validate(decided)
        assert decided["risk_decision_id"] == order["risk_decision_id"]
        assert decided["outcome"] == ("REJECTED" if quantity else "APPROVED")
        assert decided["reason_codes"] == (["RISK_LIMIT"] if quantity else ["OK"])
    assert (await read(declined))["risk_decision"] is None

    # A record that cannot be read is not "risk has not decided".
    p.down.add("passport")
    away = await p.ask("getOpportunityEvidence", who, candidate_id=good["candidate_id"])
    assert away.status_code == 503
    p.down.clear()

    # A colleague without the account and another organisation read neither.
    colleague = await p.member(ws.admin, models.Role.RESEARCHER)
    outsider = await Workspace.create(p)
    for caller in (colleague, outsider.manager):
        denied = await p.ask("getOpportunityEvidence", caller, candidate_id=good["candidate_id"])
        assert denied.status_code in {403, 404}
        assert (await p.call("listOpportunities", caller))["items"] == []
