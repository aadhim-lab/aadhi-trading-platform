"""The Passport service through its API.

Evidence for V3-27.01, V3-09.23 (rejected and no-trade decisions are signed), V3-27.08
(typed absences, event time and knowledge time), V3-27.10 (signed before release, storage
failure fails closed, rendering failure blocks nothing), V3-28.08 (export, expiry, signed
manifest), V3-13.15 (tenant enforcement) and AT-19.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_passport import exports
from aadhi_passport.keys import KeyRing
from aadhi_passport.main import SERVICE, create_app
from aadhi_passport.signer import Signer
from aadhi_passport.store import InMemoryPassportStore, StoreUnavailable
from aadhi_passport.verifier import verify_manifest
from aadhi_sdk import conformance
from aadhi_sdk.auth import Principal
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [
    pytest.mark.req("V3-27.01", "V3-27.08", "V3-27.10", "V3-28.08", "V3-09.23", "V3-13.15"),
    pytest.mark.at("AT-19"),
]

NO_TRADE = {"decision_code": "NO_TRADE", "reason_codes": ["COST_EXCEEDS_EDGE", "LOW_CONFIDENCE"]}


def get(world: Any, path: str, token: str = "trader") -> Any:
    return world.client.get(path, headers=world.headers(token))


# -- the service and its contract ---------------------------------------------------------


def test_it_serves_exactly_its_contract() -> None:
    app = create_app()
    conformance.assert_implements(app, SERVICE, phase=None)
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/readyz").status_code == 200
    assert client.get("/version").json()["live_trading_enabled"] is False


def test_nothing_is_served_without_a_verified_token(world: Any) -> None:
    decision_id, _ = world.admitted()
    for path in [f"/v1/decisions/{decision_id}/passport", f"/v1/decisions/{decision_id}/timeline"]:
        assert world.client.get(path).status_code == 401
        assert get(world, path, "not-a-token").status_code == 401
    unsigned = TestClient(create_app())
    assert unsigned.get(f"/v1/decisions/{decision_id}/passport").status_code == 401


def test_the_public_keys_need_no_sign_in(world: Any) -> None:
    body = world.client.get("/v1/passport/keys").json()
    models.PassportKeyList.model_validate(body)
    assert [item["key_id"] for item in body["items"]] == [world.signing_key.key_id]
    assert "private_key" not in str(body)


# -- an approved decision, start to finish ------------------------------------------------


def test_an_approved_decision_has_a_complete_signed_passport(world: Any) -> None:
    decision_id, candidate = world.approved()
    order_id, fill_id = new_id("order"), new_id("fill")
    world.must_append(decision_id, "ORDER_STATE", {"order_id": order_id, "state": "WORKING"})
    world.must_append(decision_id, "FILL", {"fill_id": fill_id, "order_id": order_id})

    timeline = get(world, f"/v1/decisions/{decision_id}/timeline").json()
    models.DecisionTimeline.model_validate(timeline)
    assert timeline["complete"] is False and timeline["simulated"] is True
    assert [e["sequence"] for e in timeline["events"]] == list(range(8))
    assert timeline["events"][0]["previous_hash"] is None
    for earlier, later in zip(timeline["events"], timeline["events"][1:], strict=False):
        assert later["previous_hash"] == earlier["event_hash"]
    assert all(
        e["simulated"] is True and e["tenant_id"] == world.tenant for e in timeline["events"]
    )

    world.must_append(decision_id, "RECONCILED", {"status": "RECONCILED", "outcome_ref": "out-1"})
    assert get(world, f"/v1/decisions/{decision_id}/timeline").json()["complete"] is True

    passport = get(world, f"/v1/decisions/{decision_id}/passport").json()
    models.DecisionPassport.model_validate(passport)
    last = get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"][-1]
    assert passport["decision_code"] == "APPROVED" and passport["reason_codes"] == ["OK"]
    assert passport["plain_reason"] == "Approved for simulated execution."
    assert passport["candidate_hash"] == candidate["candidate_hash"]
    assert passport["instrument_id"] == candidate["instrument_ids"][0]
    assert passport["order_refs"] == [order_id] and passport["fill_refs"] == [fill_id]
    assert passport["reconciliation_status"] == "RECONCILED" and passport["outcome_ref"] == "out-1"
    assert passport["cost_estimate_ref"] == "cost-9" and passport["uncertainty"] == "0.12"
    assert passport["mandate_ref"] == "man-1" and passport["validator_attestation_ref"]
    assert passport["mode"] == "PAPER" and passport["simulated"] is True
    assert (passport["sequence"], passport["signature"]) == (8, last["signature"])
    assert passport["previous_hash"] == last["previous_hash"]
    # The account is shown as a pseudonym, never as the account ID.
    assert world.account not in str(passport["account_ref"])


def test_event_time_and_knowledge_time_are_kept_apart(world: Any) -> None:
    candidate = world.candidate()
    happened = world.clock.now - timedelta(seconds=40)
    event = world.must_append(
        candidate["decision_id"], "CANDIDATE_ADMITTED", candidate, event_time=happened
    )
    assert event["event_time"] == "2026-12-23T09:29:20Z"
    assert event["knowledge_time"] == "2026-12-23T09:30:00Z"
    # An event cannot claim to have happened after the service learned of it.
    late = world.candidate()
    refused = world.append(
        late["decision_id"],
        "CANDIDATE_ADMITTED",
        late,
        event_time=world.clock.now + timedelta(minutes=1),
    )
    assert refused.status_code == 422


# -- rejected and no-trade decisions are evidence too -------------------------------------


@pytest.mark.parametrize(
    "decision",
    [
        NO_TRADE,
        {"decision_code": "REJECTED", "reason_codes": ["RISK_LIMIT"]},
        {"decision_code": "EXPIRED", "reason_codes": ["EXPIRED"]},
    ],
)
def test_a_decision_not_to_trade_gets_a_signed_verifiable_passport(
    world: Any, decision: dict[str, Any]
) -> None:
    decision_id, _ = world.admitted()
    signed = world.must_append(decision_id, "DECISION_MADE", decision)
    assert signed["signature"] and signed["signing_key_id"] == world.signing_key.key_id

    passport = get(world, f"/v1/decisions/{decision_id}/passport").json()
    models.DecisionPassport.model_validate(passport)
    assert passport["decision_code"] == decision["decision_code"]
    assert passport["reason_codes"] == decision["reason_codes"]
    assert passport["reconciliation_status"] == "NOT_APPLICABLE"
    assert passport["order_refs"] == [] and passport["fill_refs"] == []
    assert get(world, f"/v1/decisions/{decision_id}/timeline").json()["complete"] is True
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


def test_the_plain_reason_is_built_only_from_recorded_codes(world: Any) -> None:
    decision_id, _ = world.admitted()
    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    passport = get(world, f"/v1/decisions/{decision_id}/passport").json()
    assert passport["plain_reason"] == (
        "No trade. Reason: estimated costs are higher than the estimated edge; "
        "confidence is below the required level."
    )


def test_every_missing_value_says_why_it_is_missing(world: Any) -> None:
    decision_id, _ = world.admitted(model_version=None)
    pending = get(world, f"/v1/decisions/{decision_id}/passport").json()
    assert pending["decision_code"] == "RECEIVED" and pending["reason_codes"] == []
    reasons = {a["field"]: a["reason"] for a in pending["absences"]}
    nulls = {name for name, value in pending.items() if value is None}
    assert nulls == set(reasons), "a null without a typed reason, or a reason without a null"
    assert reasons["model_version"] == "NOT_PROVIDED"
    assert reasons["validator_attestation_ref"] == "NOT_YET_AVAILABLE"
    assert reasons["risk_reservation_ref"] == "NOT_YET_AVAILABLE"
    assert reasons["outcome_ref"] == "NOT_YET_AVAILABLE"
    assert reasons["previous_hash"] == "NOT_APPLICABLE"

    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    final = get(world, f"/v1/decisions/{decision_id}/passport").json()
    reasons = {a["field"]: a["reason"] for a in final["absences"]}
    assert {name for name, value in final.items() if value is None} == set(reasons)
    assert reasons["validator_attestation_ref"] == "NOT_APPLICABLE"
    assert reasons["risk_reservation_ref"] == "NOT_APPLICABLE"
    assert reasons["outcome_ref"] == "NOT_APPLICABLE"
    assert "previous_hash" not in reasons


def test_the_pending_stage_is_the_furthest_one_reached(world: Any) -> None:
    decision_id, candidate = world.admitted()
    seen = ["RECEIVED"]
    for event_type, payload in [
        ("VALIDATION_ATTESTED", world.attestation(candidate)),
        ("ELIGIBILITY_CHECKED", {"eligibility_status": "ELIGIBLE", "reason_codes": ["OK"]}),
        ("PROPOSED", {}),
        ("RISK_DECIDED", world.risk("REJECTED")),
        ("DECISION_MADE", {"decision_code": "REVIEW", "reason_codes": ["MANUAL_OVERRIDE"]}),
    ]:
        world.must_append(decision_id, event_type, payload)
        seen.append(get(world, f"/v1/decisions/{decision_id}/passport").json()["decision_code"])
    assert seen == [
        "RECEIVED",
        "VALIDATING",
        "ELIGIBILITY_CHECKED",
        "PROPOSED",
        "PROPOSED",
        "REVIEW",
    ]
    # A review is not final: a person's decision can follow it.
    world.must_append(
        decision_id,
        "DECISION_MADE",
        {"decision_code": "REJECTED", "reason_codes": ["MANUAL_OVERRIDE"]},
    )
    assert get(world, f"/v1/decisions/{decision_id}/timeline").json()["complete"] is True


# -- who may write and who may read -------------------------------------------------------


def test_only_a_platform_service_may_sign(world: Any) -> None:
    candidate = world.candidate()
    for token in ["trader", "compliance", "svc-no-scope", "replay"]:
        refused = world.append(
            candidate["decision_id"], "CANDIDATE_ADMITTED", candidate, token=token
        )
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN")
    assert world.client.post("/internal/v1/passport/events", json={}).status_code == 400


def test_each_service_records_only_its_own_part_of_a_decision(world: Any) -> None:
    """Separation of duties: the proposer cannot approve, record risk, an order or a fill."""
    candidate = world.candidate()
    decision_id = candidate["decision_id"]
    approval = {"decision_code": "APPROVED", "reason_codes": ["OK"], "decided_by": "risk@1"}
    order = {"order_id": new_id("order"), "state": "ACKNOWLEDGED"}
    steps: list[tuple[str, str, dict[str, Any]]] = [
        ("research", "CANDIDATE_ADMITTED", candidate),
        ("research", "VALIDATION_ATTESTED", world.attestation(candidate)),
        ("research", "ELIGIBILITY_CHECKED", {"eligibility_status": "ELIGIBLE", "reason_codes": ["OK"]}),
        ("research", "PROPOSED", {"cost_estimate_ref": "cost-9"}),
        ("risk", "RISK_DECIDED", world.risk()),
        ("risk", "DECISION_MADE", approval),
        ("oms", "ORDER_STATE", order),
        ("oms", "FILL", {"fill_id": new_id("fill"), "order_id": order["order_id"]}),
        ("ledger", "RECONCILED", {"status": "RECONCILED", "outcome_ref": "out-1"}),
    ]  # fmt: skip
    everyone = ["research", "risk", "oms", "ledger", "replay"]
    for writer, event_type, payload in steps:
        for other in everyone:
            if other == writer:
                continue
            refused = world.append(decision_id, event_type, payload, token=other)
            assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN"), (
                f"{other} must not record {event_type}"
            )
        world.must_append(decision_id, event_type, payload, token=writer)
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


def test_the_proposing_service_may_decline_but_never_approve(world: Any) -> None:
    decision_id, _ = world.admitted()
    for code in ("APPROVED", "REVIEW"):
        refused = world.append(
            decision_id, "DECISION_MADE", {"decision_code": code, "reason_codes": ["OK"]},
            token="research",
        )  # fmt: skip
        assert refused.status_code == 403
    world.must_append(decision_id, "DECISION_MADE", NO_TRADE, token="research")


def test_the_order_manager_admits_only_a_hand_placed_order(world: Any) -> None:
    """A manual paper order has no strategy behind it. The order manager may open its
    record, and nothing else that belongs to the proposing or deciding services."""
    claims = {
        "model_version": None, "confidence": None, "gross_edge": None, "net_edge": None,
        "feature_snapshot_id": None,
    }  # fmt: skip
    manual = world.candidate(strategy_version="manual-order@1", **claims)
    decision_id = manual["decision_id"]

    strategy = world.candidate()
    assert (
        world.append(
            strategy["decision_id"], "CANDIDATE_ADMITTED", strategy, token="oms"
        ).status_code
        == 403
    )
    dressed_up = world.candidate(strategy_version="manual-order@1")  # still claims an edge
    for token in ("oms", "research"):
        assert (
            world.append(
                dressed_up["decision_id"], "CANDIDATE_ADMITTED", dressed_up, token=token
            ).status_code
            == 403
        )
    for other in ("research", "risk", "ledger", "replay"):
        assert (
            world.append(decision_id, "CANDIDATE_ADMITTED", manual, token=other).status_code == 403
        )

    world.must_append(decision_id, "CANDIDATE_ADMITTED", manual, token="oms")
    for event_type, payload in [
        ("VALIDATION_ATTESTED", world.attestation(manual)),
        ("ELIGIBILITY_CHECKED", {"eligibility_status": "ELIGIBLE", "reason_codes": ["OK"]}),
        ("PROPOSED", {}),
        ("RISK_DECIDED", world.risk()),
        ("DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"]}),
        ("DECISION_MADE", NO_TRADE),
    ]:
        assert world.append(decision_id, event_type, payload, token="oms").status_code == 403
    order = {"order_id": new_id("order"), "state": "WORKING"}
    # No order before risk has approved, for a manual order like any other.
    assert world.append(decision_id, "ORDER_STATE", order, token="oms").status_code == 409
    world.must_append(decision_id, "RISK_DECIDED", world.risk(), token="risk")
    world.must_append(
        decision_id,
        "DECISION_MADE",
        {"decision_code": "APPROVED", "reason_codes": ["OK"]},
        token="risk",
    )
    world.must_append(decision_id, "ORDER_STATE", order, token="oms")
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


def test_a_correction_is_recorded_by_the_service_that_owns_the_event(world: Any) -> None:
    decision_id, _ = world.approved()
    target = 4  # the risk decision
    correction = {"reason": "wrong policy version recorded", "payload": world.risk()}
    for other in ("research", "oms", "ledger", "replay"):
        refused = world.append(
            decision_id, "CORRECTION", correction, supersedes=target, token=other
        )
        assert refused.status_code == 403


def test_the_tenant_comes_from_the_token_and_other_tenants_see_nothing(world: Any) -> None:
    decision_id, candidate = world.admitted()
    event = get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"][0]
    assert event["tenant_id"] == world.tenant

    # Another tenant's admin, even with the same account ID in their token, finds nothing.
    for path in ["passport", "timeline"]:
        hidden = get(world, f"/v1/decisions/{decision_id}/{path}", "trader-other")
        assert (hidden.status_code, hidden.json()["code"]) == (404, "NOT_FOUND")
    export = world.client.post(
        f"/v1/decisions/{decision_id}/exports", json={"formats": ["CSV"]},
        headers=world.headers("trader-other", idempotent=True),
    )  # fmt: skip
    assert export.status_code == 404

    # Another tenant's service cannot append to it, nor sign a candidate claiming this tenant.
    intruding = world.append(decision_id, "DECISION_MADE", NO_TRADE, token="svc-other")
    assert intruding.status_code == 404
    forged = world.append(
        new_id("decision"), "CANDIDATE_ADMITTED", world.candidate(), token="svc-other"
    )
    assert forged.status_code == 422 or forged.status_code == 403
    claimed = world.candidate()
    refused = world.append(claimed["decision_id"], "CANDIDATE_ADMITTED", claimed, token="svc-other")
    assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN")
    assert candidate["tenant_id"] == world.tenant


def test_a_user_sees_only_decisions_of_accounts_they_hold(world: Any) -> None:
    decision_id, _ = world.admitted()
    assert get(world, f"/v1/decisions/{decision_id}/passport", "trader").status_code == 200
    assert get(world, f"/v1/decisions/{decision_id}/passport", "compliance").status_code == 200
    refused = get(world, f"/v1/decisions/{decision_id}/passport", "stranger")
    assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN")
    missing = get(world, f"/v1/decisions/{new_id('decision')}/passport")
    assert missing.status_code == 404


# -- what the signer refuses to sign ------------------------------------------------------


def test_a_repeated_request_returns_the_same_event_and_signs_nothing_new(world: Any) -> None:
    candidate = world.candidate()
    decision_id = candidate["decision_id"]
    first = world.append(decision_id, "CANDIDATE_ADMITTED", candidate, key="same-key-0000000001")
    again = world.append(decision_id, "CANDIDATE_ADMITTED", candidate, key="same-key-0000000001")
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert len(get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]) == 1

    different = world.append(decision_id, "DECISION_MADE", NO_TRADE, key="same-key-0000000001")
    assert (different.status_code, different.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")
    missing_key = world.client.post(
        "/internal/v1/passport/events", json={}, headers=world.headers("svc")
    )
    assert missing_key.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"


def test_money_as_a_float_is_never_signed(world: Any) -> None:
    candidate = world.candidate(liquidity_snapshot={"best_bid": 101.25})
    refused = world.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
    assert refused.status_code == 422 and "decimal strings" in refused.json()["detail"]
    assert get(world, f"/v1/decisions/{candidate['decision_id']}/timeline").status_code == 404


@pytest.mark.parametrize(
    "overrides", [{"mode": "ASSISTED"}, {"mode": "AUTONOMOUS"}, {"simulated": False}]
)
def test_a_live_candidate_is_refused(world: Any, overrides: dict[str, Any]) -> None:
    candidate = world.candidate(**overrides)
    refused = world.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
    assert (refused.status_code, refused.json()["code"]) == (403, "LIVE_TRADING_DISABLED")


def test_payloads_are_checked_against_their_contract(world: Any) -> None:
    incomplete = world.candidate()
    del incomplete["candidate_hash"]
    refused = world.append(incomplete["decision_id"], "CANDIDATE_ADMITTED", incomplete)
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["field"] == "payload.candidate_hash"

    decision_id, candidate = world.admitted()
    for event_type, payload in [
        ("DECISION_MADE", {"decision_code": "NO_TRADE", "reason_codes": []}),
        ("DECISION_MADE", {"decision_code": "NO_TRADE", "reason_codes": ["BECAUSE"]}),
        ("DECISION_MADE", {"decision_code": "PROPOSED", "reason_codes": ["OK"]}),
        ("RISK_DECIDED", {"outcome": "APPROVED"}),
        ("ELIGIBILITY_CHECKED", {"eligibility_status": "MAYBE", "reason_codes": []}),
    ]:
        assert world.append(decision_id, event_type, payload).status_code == 422, payload
    other = world.candidate()
    mismatched = world.append(decision_id, "VALIDATION_ATTESTED", world.attestation(other))
    assert mismatched.status_code == 409
    wrong_decision = world.append(new_id("decision"), "CANDIDATE_ADMITTED", world.candidate())
    assert wrong_decision.status_code == 422
    assert len(get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]) == 1
    assert candidate["decision_id"] == decision_id


def test_the_chain_follows_the_decision_lifecycle(world: Any) -> None:
    unknown = world.append(new_id("decision"), "DECISION_MADE", NO_TRADE)
    assert unknown.status_code == 404

    decision_id, candidate = world.admitted()
    assert world.append(decision_id, "CANDIDATE_ADMITTED", candidate).status_code == 409
    early_order = world.append(
        decision_id, "ORDER_STATE", {"order_id": new_id("order"), "state": "WORKING"}
    )
    assert early_order.status_code == 409, "no order event before a signed approval"

    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    for event_type, payload in [
        ("DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"]}),
        ("RISK_DECIDED", world.risk()),
        ("ORDER_STATE", {"order_id": new_id("order"), "state": "WORKING"}),
        ("FILL", {"fill_id": new_id("fill"), "order_id": new_id("order")}),
    ]:
        assert world.append(decision_id, event_type, payload).status_code == 409, event_type
    assert get(world, f"/v1/decisions/{decision_id}/passport").json()["decision_code"] == "NO_TRADE"


def test_an_approval_needs_a_risk_approval(world: Any) -> None:
    approve = {"decision_code": "APPROVED", "reason_codes": ["OK"]}
    decision_id, _ = world.admitted()
    no_risk = world.append(decision_id, "DECISION_MADE", approve)
    assert (no_risk.status_code, no_risk.json()["code"]) == (422, "RISK_REJECTED")

    world.must_append(decision_id, "RISK_DECIDED", world.risk("REJECTED"))
    rejected = world.append(decision_id, "DECISION_MADE", approve)
    assert rejected.json()["code"] == "RISK_REJECTED"
    assert rejected.json()["reason_codes"] == ["RISK_LIMIT"]

    live_risk = world.append(decision_id, "RISK_DECIDED", world.risk(mode="AUTONOMOUS"))
    assert live_risk.json()["code"] == "LIVE_TRADING_DISABLED"


def test_a_candidate_the_validator_rejected_cannot_be_approved(world: Any) -> None:
    decision_id, candidate = world.admitted()
    world.must_append(
        decision_id, "VALIDATION_ATTESTED",
        world.attestation(candidate, result="REJECTED", reason_codes=["INCOMPLETE_EVIDENCE"]),
    )  # fmt: skip
    world.must_append(decision_id, "RISK_DECIDED", world.risk())
    refused = world.append(
        decision_id, "DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"]}
    )
    assert refused.status_code == 409
    world.must_append(
        decision_id,
        "DECISION_MADE",
        {"decision_code": "REJECTED", "reason_codes": ["INCOMPLETE_EVIDENCE"]},
    )


@pytest.mark.parametrize(
    ("wait", "what"),
    [
        ({"seconds": 31}, "risk approval"),
        ({"minutes": 3}, "attestation"),
        ({"minutes": 6}, "candidate"),
    ],
)
def test_stale_evidence_is_never_approved(world: Any, wait: dict[str, float], what: str) -> None:
    """Stale input: an approval is signed only while every input is still current."""
    decision_id, candidate = world.admitted()
    world.must_append(decision_id, "VALIDATION_ATTESTED", world.attestation(candidate))
    world.must_append(decision_id, "RISK_DECIDED", world.risk())
    world.clock.advance(**wait)
    refused = world.append(
        decision_id, "DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"]}
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "STALE_DATA"), what
    assert refused.json()["reason_codes"] == ["STALE_DATA"]
    assert len(get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]) == 3
    # The expiry itself is recorded as a signed decision.
    world.must_append(
        decision_id, "DECISION_MADE", {"decision_code": "EXPIRED", "reason_codes": ["STALE_DATA"]}
    )
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


def test_a_correction_adds_an_event_and_never_rewrites_one(world: Any) -> None:
    decision_id, candidate = world.approved()
    before = get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]
    corrected = {"cost_estimate_ref": "cost-10", "uncertainty": "0.15", "mandate_ref": "man-1"}
    event = world.must_append(
        decision_id,
        "CORRECTION",
        {"reason": "cost model reference was wrong", "payload": corrected},
        supersedes=3,
    )
    assert (event["sequence"], event["supersedes_sequence"]) == (6, 3)
    after = get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]
    assert after[:6] == before, "earlier events are untouched"
    passport = get(world, f"/v1/decisions/{decision_id}/passport").json()
    assert (passport["cost_estimate_ref"], passport["uncertainty"]) == ("cost-10", "0.15")
    assert passport["decision_code"] == "APPROVED"

    cases = [
        ({"reason": "r", "payload": {"decision_code": "NO_TRADE", "reason_codes": ["OK"]}}, 5, 409),
        ({"reason": "r", "payload": candidate}, 0, 409),
        ({"reason": "r", "payload": corrected}, 6, 409),
        ({"reason": "r", "payload": corrected}, 40, 422),
        ({"reason": "r", "payload": {"eligibility_status": "NO"}}, 2, 422),
        ({"reason": "", "payload": corrected}, 3, 422),
    ]
    for payload, target, status in cases:
        assert (
            world.append(decision_id, "CORRECTION", payload, supersedes=target).status_code
            == status
        )
    assert (
        world.append(decision_id, "CORRECTION", {"reason": "r", "payload": corrected}).status_code
        == 422
    )
    assert world.append(decision_id, "PROPOSED", {}, supersedes=1).status_code == 422
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


# -- failure behaviour: fail closed -------------------------------------------------------


class BrokenStore(InMemoryPassportStore):
    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    async def ping(self) -> bool:
        return not self.broken

    async def events(self, tenant_id: str, decision_id: str) -> list[dict[str, Any]]:
        if self.broken:
            raise StoreUnavailable
        return await super().events(tenant_id, decision_id)

    async def append_all(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if self.broken:
            raise StoreUnavailable
        return await super().append_all(*args, **kwargs)


def test_when_the_store_fails_nothing_is_signed_and_the_answer_is_no(make_world: Any) -> None:
    """Storage failure: no signed event exists, so the caller releases nothing."""
    store = BrokenStore()
    world = make_world(store=store)
    decision_id, _ = world.admitted()
    store.broken = True
    refused = world.append(decision_id, "DECISION_MADE", NO_TRADE)
    assert (refused.status_code, refused.json()["code"]) == (503, "DEPENDENCY_UNAVAILABLE")
    assert "signature" not in refused.text
    assert get(world, f"/v1/decisions/{decision_id}/passport").status_code == 503
    assert world.client.get("/readyz").status_code == 503
    assert world.client.get("/readyz").json()["checks"]["store"] is False

    store.broken = False
    chain = get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]
    assert len(chain) == 1, "the failed append left nothing behind"
    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)


def test_events_sent_together_follow_the_same_rules_and_are_all_kept_or_none(world: Any) -> None:
    """The risk service records its decision and the final decision this way."""
    decision_id, _ = world.admitted()

    def event(event_type: str, payload: dict[str, Any], decision: str = decision_id) -> dict[str, Any]:  # fmt: skip
        return {"decision_id": decision, "event_type": event_type, "event_time": world.clock.now.isoformat(), "payload": payload}  # fmt: skip

    def send(events: list[dict[str, Any]], *, token: str = "risk", key: str | None = None) -> Any:
        headers = world.headers(token) | {"Idempotency-Key": key or world.key()}
        return world.client.post(
            "/internal/v1/passport/event-batches", json={"events": events}, headers=headers
        )

    def chain() -> list[Any]:
        return get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]  # type: ignore[no-any-return]

    risk = event("RISK_DECIDED", world.risk())
    final = event("DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"], "decided_by": "risk"})  # fmt: skip
    # An approval before its risk decision, somebody else's part, two decisions, none at all.
    early = send([final, risk])
    assert (early.status_code, early.json()["code"]) == (422, "RISK_REJECTED")
    assert send([risk, final], token="trader").status_code == 403
    assert send([risk, final | {"decision_id": new_id("decision")}]).status_code == 422
    assert send([]).status_code == 422
    assert len(chain()) == 1, "a refused request leaves nothing behind, not even its first event"

    signed = send([risk, final], key="both-at-once-0001")
    assert signed.status_code == 201, signed.text
    assert signed.json()["simulated"] is True
    assert [e["sequence"] for e in signed.json()["events"]] == [1, 2]
    assert send([risk, final], key="both-at-once-0001").json() == signed.json()
    assert send([risk], key="both-at-once-0001").status_code == 409
    assert [e["event_type"] for e in chain()] == ["CANDIDATE_ADMITTED", "RISK_DECIDED", "DECISION_MADE"]  # fmt: skip


def test_without_a_signing_key_the_service_refuses_to_sign(make_world: Any) -> None:
    world = make_world(with_signer=False)
    candidate = world.candidate()
    refused = world.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
    assert (refused.status_code, refused.json()["code"]) == (503, "DEPENDENCY_UNAVAILABLE")
    ready = world.client.get("/readyz")
    assert ready.status_code == 503 and ready.json()["checks"]["signing_key"] is False


async def test_concurrent_writers_never_share_a_sequence_number(memory_world: Any) -> None:
    world = memory_world
    decision_id, _ = world.admitted()
    service = world.client.app.state.passport
    principal = Principal(
        subject=new_id("user"), tenant_id=world.tenant, roles=frozenset(), mfa=True,
        mode_ceiling=models.ExecutionMode.PAPER, scopes=frozenset({"service:research"}), actor_type="SERVICE",
    )  # fmt: skip

    async def write(n: int) -> dict[str, Any]:
        body = models.PassportEventAppend.model_validate(
            {"decision_id": decision_id, "event_type": "PROPOSED", "event_time": "2026-12-23T09:30:00Z",
             "payload": {"cost_estimate_ref": f"cost-{n}"}}
        )  # fmt: skip
        return await service.append(principal, body, f"concurrent-writer-{n:04d}")  # type: ignore[no-any-return]

    events = await asyncio.gather(*(write(n) for n in range(40)))
    assert sorted(e["sequence"] for e in events) == list(range(1, 41))
    chain = await world.store.events(world.tenant, decision_id)
    assert all(
        later["previous_hash"] == earlier["event_hash"]
        for earlier, later in itertools.pairwise(chain)
    )


# -- the event for the bus ----------------------------------------------------------------


async def test_each_event_is_stored_with_its_bus_envelope(memory_world: Any) -> None:
    world = memory_world
    decision_id, _ = world.admitted()
    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    chain = await world.store.events(world.tenant, decision_id)
    outbox = await world.store.outbox(world.tenant)
    assert len(outbox) == len(chain) == 2
    for stored, raw in zip(chain, outbox, strict=True):
        envelope, payload = parse_event(raw)
        assert envelope.event_type == "passport.event/v1" and envelope.producer == "passport"
        assert (envelope.tenant_id, envelope.partition_key) == (world.tenant, decision_id)
        assert envelope.sequence == stored["sequence"] and envelope.simulated is True
        assert envelope.classification is models.DataClassification.RESTRICTED
        assert raw["payload"] == stored, "the bus carries exactly what was signed"
        assert payload.to_wire() == stored


# -- export and verification --------------------------------------------------------------


def test_an_export_is_a_signed_manifest_anyone_can_verify(world: Any) -> None:
    decision_id, _ = world.approved()
    created = world.client.post(
        f"/v1/decisions/{decision_id}/exports", json={"formats": ["CSV", "PDF", "JSON_MANIFEST"]},
        headers=world.headers("trader", idempotent=True),
    )  # fmt: skip
    assert created.status_code == 202
    export = created.json()
    models.PassportExport.model_validate(export)
    assert export["status"] == "READY" and list(export["download_urls"]) == [
        "JSON_MANIFEST",
        "PDF",
        "CSV",
    ]
    assert export["expires_at"] == "2026-12-24T09:30:00Z" and export["created_by"]
    assert get(world, f"/v1/exports/{export['export_id']}").json() == export

    manifest_response = get(world, export["download_urls"]["JSON_MANIFEST"])
    assert manifest_response.headers["content-type"] == "application/json"
    manifest = manifest_response.json()
    models.PassportManifest.model_validate(manifest)
    assert (
        manifest["events"] == get(world, f"/v1/decisions/{decision_id}/timeline").json()["events"]
    )
    assert manifest["head_hash"] == manifest["events"][-1]["event_hash"]

    # Verified by the service, and offline with nothing but the public keys.
    online = world.client.post(
        "/v1/passport/verify", json=manifest, headers=world.headers("stranger")
    )
    models.PassportVerification.model_validate(online.json())
    assert online.json()["status"] == "VALID" and online.json()["checked_events"] == 6
    public_keys = KeyRing.from_wire(world.client.get("/v1/passport/keys").json())
    assert verify_manifest(manifest, public_keys)["valid"]

    tampered = copy.deepcopy(manifest)
    tampered["events"][5]["payload"]["decision_code"] = "NO_TRADE"
    result = world.client.post(
        "/v1/passport/verify", json=tampered, headers=world.headers("trader")
    ).json()
    assert (result["valid"], result["status"], result["first_failed_sequence"]) == (
        False,
        "TAMPERED",
        5,
    )
    assert world.client.post("/v1/passport/verify", json=manifest).json() == online.json()
    garbage = world.client.post(
        "/v1/passport/verify", content=b"{not json", headers=world.headers("trader")
    )
    assert garbage.status_code == 422

    csv_file = get(world, export["download_urls"]["CSV"])
    assert csv_file.headers["content-type"].startswith("text/csv")
    rows = csv_file.text.strip().split("\r\n")
    assert len(rows) == 7 and rows[0].startswith(
        "sharing_notice,sequence,event_type,event_time,knowledge_time"
    )
    # Nothing here is worked out from restricted prices, so no copy carries a notice.
    assert all(row.startswith(",") for row in rows[1:]) and export["sharing_notice"] is None
    assert all(event["event_hash"] in csv_file.text for event in manifest["events"])

    pdf = get(world, export["download_urls"]["PDF"])
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-1.4") and pdf.content.rstrip().endswith(b"%%EOF")
    assert b"SIMULATED" in pdf.content and manifest["head_hash"].encode() in pdf.content
    assert b"Trade Decision Passport" in pdf.content


def test_an_export_request_is_idempotent_and_guarded(world: Any) -> None:
    decision_id, _ = world.admitted()
    headers = {**world.headers("trader"), "Idempotency-Key": "export-key-00000001"}
    path = f"/v1/decisions/{decision_id}/exports"
    first = world.client.post(path, json={"formats": ["JSON_MANIFEST"]}, headers=headers)
    again = world.client.post(path, json={"formats": ["JSON_MANIFEST"]}, headers=headers)
    assert first.json() == again.json()
    different = world.client.post(path, json={"formats": ["CSV"]}, headers=headers)
    assert different.json()["code"] == "IDEMPOTENCY_CONFLICT"

    export_id = first.json()["export_id"]
    assert get(world, f"/v1/exports/{export_id}", "stranger").status_code == 403
    assert get(world, f"/v1/exports/{export_id}", "trader-other").status_code == 404
    assert (
        get(world, f"/v1/exports/{export_id}/files/JSON_MANIFEST", "trader-other").status_code
        == 404
    )
    assert get(world, f"/v1/exports/{export_id}/files/CSV").status_code == 404, "not asked for"
    assert get(world, f"/v1/exports/{export_id}/files/XLSX").status_code == 422
    assert get(world, f"/v1/exports/{new_id('export')}").status_code == 404
    for body in [{"formats": []}, {"formats": ["XLSX"]}, {}]:
        refused = world.client.post(
            path, json=body, headers=world.headers("trader", idempotent=True)
        )
        assert refused.status_code == 422
    stranger = world.client.post(
        path, json={"formats": ["CSV"]}, headers=world.headers("stranger", idempotent=True)
    )
    assert stranger.status_code == 403


def test_an_export_expires(world: Any) -> None:
    decision_id, _ = world.admitted()
    manifest = world.manifest(decision_id)
    export = world.client.post(
        f"/v1/decisions/{decision_id}/exports", json={"formats": ["JSON_MANIFEST"]},
        headers=world.headers("trader", idempotent=True),
    ).json()  # fmt: skip
    world.clock.advance(hours=24, seconds=1)
    expired = get(world, f"/v1/exports/{export['export_id']}").json()
    assert expired["status"] == "EXPIRED" and expired["download_urls"] == {}
    gone = get(world, export["download_urls"]["JSON_MANIFEST"])
    assert (gone.status_code, gone.json()["title"]) == (404, "Export expired")
    # The manifest someone already holds stays verifiable for ever.
    assert verify_manifest(manifest, world.keys)["valid"]


def test_a_rendering_failure_fails_only_that_export(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rendering can never block the decision path: events are signed without it."""
    decision_id, _ = world.admitted()

    def broken(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("font table missing")

    monkeypatch.setattr(exports, "render_pdf", broken)
    failed = world.client.post(
        f"/v1/decisions/{decision_id}/exports", json={"formats": ["PDF"]},
        headers=world.headers("trader", idempotent=True),
    )  # fmt: skip
    assert failed.status_code == 202
    assert failed.json()["status"] == "FAILED" and failed.json()["download_urls"] == {}
    assert failed.json()["failure_reason"] == "The export could not be rendered."
    assert "font table" not in failed.text
    world.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    assert get(world, f"/v1/decisions/{decision_id}/passport").json()["decision_code"] == "NO_TRADE"


def test_a_spreadsheet_never_runs_an_exported_cell() -> None:
    event = {
        "sequence": 0, "event_type": "=cmd()", "event_time": "+1", "knowledge_time": "@x",
        "signature": "-abc", "payload": {"note": "=1+1"}, "simulated": True, "previous_hash": None,
    }  # fmt: skip
    row = exports.render_csv([event]).decode().split("\r\n")[1]
    assert row.startswith(",0,'=cmd(),'+1,'@x,")
    assert ",'-abc,true," in row and ",," in row


def test_the_order_manager_admits_a_rule_bots_order_and_no_model_decision_dressed_as_one(
    world: Any,
) -> None:
    """A rule bot follows fixed rules: it has no forecast or confidence for VORO to weigh.
    The order manager may open its record. Nothing that carries a model's claims may use
    this way in, and risk still decides the order."""
    none = {
        "model_version": None, "confidence": None, "gross_edge": None, "net_edge": None,
        "feature_snapshot_id": None,
    }  # fmt: skip
    version = new_id("strategy_version")

    def bot(**overrides: Any) -> dict[str, Any]:
        fields = {"strategy_version": version, "policy_version": "bot-rules@1", **none}
        return world.candidate(**{**fields, **overrides})

    def refused_for_all(payload: dict[str, Any]) -> None:
        for token in ("oms", "research", "risk", "ledger"):
            response = world.append(
                payload["decision_id"], "CANDIDATE_ADMITTED", payload, token=token
            )
            assert response.status_code == 403, (token, response.text)

    # Every claim a model or a validator could make closes the door, one at a time.
    for claim in (
        {"model_version": "trend-model@2"},
        {"confidence": "0.71"},
        {"gross_edge": {"amount": "125.50", "currency": "INR"}},
        {"net_edge": {"amount": "80.25", "currency": "INR"}},
        {"conservative_net_edge": {"amount": "70.00", "currency": "INR"}},
        {"source_signal_id": "sig-42"},
        {"feature_snapshot_id": "snap-001"},
        {"feature_pipeline_hash": "ab" * 32},
        {"original_model_output_ref": "out-1"},
        {"forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 60}},
        {"calibration_ref": "cal-1"},
        {"validator_result": "ATTESTED"},
    ):  # fmt: skip
        refused_for_all(bot(**claim))
    # It needs the ID of a stored strategy version, not a free name.
    refused_for_all(bot(strategy_version="grid-bot"))
    refused_for_all(bot(strategy_version=new_id("strategy")))
    # An order is a person's or a bot's, not both.
    refused_for_all(bot(strategy_version="manual-order@1"))
    # The order manager still cannot admit an ordinary strategy candidate.
    ordinary = world.candidate(strategy_version=version, **none)
    assert (
        world.append(
            ordinary["decision_id"], "CANDIDATE_ADMITTED", ordinary, token="oms"
        ).status_code
        == 403
    )

    candidate = bot()
    decision_id = candidate["decision_id"]
    for other in ("research", "risk", "ledger", "replay"):
        assert (
            world.append(decision_id, "CANDIDATE_ADMITTED", candidate, token=other).status_code
            == 403
        )
    world.must_append(decision_id, "CANDIDATE_ADMITTED", candidate, token="oms")
    # The order manager cannot attest, propose, decide or approve for its own bot.
    for event_type, payload in [
        ("VALIDATION_ATTESTED", world.attestation(candidate)),
        ("PROPOSED", {}),
        ("RISK_DECIDED", world.risk()),
        ("DECISION_MADE", {"decision_code": "APPROVED", "reason_codes": ["OK"]}),
    ]:
        assert world.append(decision_id, event_type, payload, token="oms").status_code == 403
    order = {"order_id": new_id("order"), "state": "WORKING"}
    assert world.append(decision_id, "ORDER_STATE", order, token="oms").status_code == 409
    world.must_append(decision_id, "RISK_DECIDED", world.risk(), token="risk")
    world.must_append(
        decision_id,
        "DECISION_MADE",
        {"decision_code": "APPROVED", "reason_codes": ["OK"]},
        token="risk",
    )
    world.must_append(decision_id, "ORDER_STATE", order, token="oms")
    passport = world.client.get(
        f"/v1/decisions/{decision_id}/passport", headers=world.headers("trader")
    ).json()
    assert passport["model_version"] is None and passport["validator_attestation_ref"] is None
    assert verify_manifest(world.manifest(decision_id), world.keys)["valid"]


# -- governed model changes ----------------------------------------------------------------


def _step(action: str, change: str, actor: str, **more: Any) -> dict[str, Any]:
    return {
        "model_change_id": change, "action": action, "model": "COST_SCHEDULE",
        "venue_id": "PAPER", "from_version": "paper-assumed@1", "to_version": "paper-assumed@2",
        "actor": actor, "simulated": True, **more,
    }  # fmt: skip


def _wire(moment: Any) -> str:
    return str(moment.isoformat()).replace("+00:00", "Z")


def _record(world: Any, record: str, payload: dict[str, Any], token: str = "research") -> Any:
    body = {"record_id": record, "event_time": _wire(world.clock.now), "payload": payload}
    return world.client.post(
        "/internal/v1/passport/model-changes", json=body,
        headers=world.headers(token, idempotent=True),
    )  # fmt: skip


@pytest.mark.req("V3-31.03")
def test_a_model_change_is_signed_step_by_step_in_a_record_of_its_own(world: Any) -> None:
    record, change = new_id("decision"), new_id("model_change")
    proposer, promoter = new_id("user"), new_id("user")
    # Nothing starts with a promotion, and the proposer cannot promote their own change.
    first = _step("PROMOTED", change, promoter, canary_percent=10)
    assert _record(world, record, first).status_code == 404
    proposed = _record(world, record, _step("PROPOSED", change, proposer))
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["signature"] and proposed.json()["sequence"] == 0
    assert proposed.json()["event_type"] == "MODEL_CHANGE"
    own = _step("PROMOTED", change, proposer, canary_percent=10)
    assert _record(world, record, own).status_code == 409
    assert _record(world, record, _step("PROMOTED", change, promoter)).status_code == 422
    # Completion cannot skip the canary.
    assert _record(world, record, _step("COMPLETED", change, promoter)).status_code == 409
    for action, extra in (("PROMOTED", {"canary_percent": 10}), ("COMPLETED", {}), ("ROLLED_BACK", {})):  # fmt: skip
        assert _record(world, record, _step(action, change, promoter, **extra)).status_code == 201
    # Nothing follows a rollback.
    again = _step("PROMOTED", change, promoter, canary_percent=10)
    assert _record(world, record, again).status_code == 409

    read = get(world, f"/v1/model-change-records/{record}", "compliance").json()
    models.ModelChangeRecord.model_validate(read)
    assert [e["payload"]["action"] for e in read["events"]] == [
        "PROPOSED", "PROMOTED", "COMPLETED", "ROLLED_BACK",
    ]  # fmt: skip
    assert read["complete"] is True and read["simulated"] is True
    assert [e["previous_hash"] for e in read["events"][1:]] == [
        e["event_hash"] for e in read["events"][:-1]
    ]
    # Each step is signed like a Passport event: the published keys alone verify the chain.
    manifest = Signer(world.signing_key).sign_manifest(record, read["events"], world.clock.now)
    assert verify_manifest(manifest, world.keys)["valid"]
    forged = copy.deepcopy(manifest)
    forged["events"][1]["payload"]["actor"] = proposer
    assert not verify_manifest(forged, world.keys)["valid"]
    # It is a record for oversight, and to the decision operations it does not exist.
    assert get(world, f"/v1/model-change-records/{record}", "trader").status_code == 403
    assert get(world, f"/v1/model-change-records/{record}", "trader-other").status_code == 404
    for view in ("passport", "timeline"):
        assert get(world, f"/v1/decisions/{record}/{view}", "compliance").status_code == 404
    export = world.client.post(
        f"/v1/decisions/{record}/exports", json={"formats": ["JSON_MANIFEST"]},
        headers=world.headers("compliance", idempotent=True),
    )  # fmt: skip
    assert export.status_code == 404


@pytest.mark.req("V3-31.03")
def test_a_model_change_and_a_trading_decision_never_share_a_chain(world: Any) -> None:
    change, actor = new_id("model_change"), new_id("user")
    decision = world.candidate()["decision_id"]
    assert world.append(decision, "CANDIDATE_ADMITTED", world.candidate(decision)).status_code == 201  # fmt: skip
    step = _step("PROPOSED", change, actor)
    assert _record(world, decision, step).status_code == 409
    assert get(world, f"/v1/model-change-records/{decision}", "compliance").status_code == 404
    record = new_id("decision")
    assert _record(world, record, step).status_code == 201
    assert world.append(record, "DECISION_MADE", NO_TRADE, token="research").status_code == 409
    assert world.append(record, "CANDIDATE_ADMITTED", world.candidate(record)).status_code == 409
    fix = {"reason": "typo", "payload": step}
    assert world.append(record, "CORRECTION", fix, token="research", supersedes=0).status_code in (403, 409)  # fmt: skip
    # MODEL_CHANGE is not a Passport event type.
    assert world.append(new_id("decision"), "MODEL_CHANGE", step, token="research").status_code == 422  # fmt: skip
    # Only the research service records one, and it is simulated and well formed.
    other = new_id("decision")
    for token in ("risk", "oms", "ledger", "compliance"):
        assert _record(world, other, step, token).status_code == 403
    assert _record(world, other, {**step, "simulated": False}).status_code == 403
    assert _record(world, other, {**step, "to_version": "paper-assumed@1"}).status_code == 422
    assert _record(world, other, {**step, "tenant_id": world.other_tenant}).status_code == 422
    drifted = _step("REJECTED", change, actor) | {"to_version": "paper-assumed@3"}
    assert _record(world, record, drifted).status_code == 409
    # A repeated request returns the same signed step and signs nothing new.
    key = world.headers("research", idempotent=True)
    body = {"record_id": other, "event_time": _wire(world.clock.now), "payload": step}
    one = world.client.post("/internal/v1/passport/model-changes", json=body, headers=key)
    two = world.client.post("/internal/v1/passport/model-changes", json=body, headers=key)
    assert one.status_code == two.status_code == 201 and one.json() == two.json()
    assert len(get(world, f"/v1/model-change-records/{other}", "compliance").json()["events"]) == 1


# -- strategy versions -----------------------------------------------------------------------


def _version(world: Any, **more: Any) -> dict[str, Any]:
    return {
        "strategy_version_id": new_id("strategy_version"), "strategy_id": new_id("strategy"),
        "spec_hash": "a" * 64, "sdk_version": "1.0.0", "created_by": new_id("user"),
        "created_at": _wire(world.clock.now), "simulated": True, **more,
    }  # fmt: skip


def _sign(world: Any, said: dict[str, Any], token: str = "research") -> Any:
    return world.client.post(
        "/internal/v1/passport/strategy-versions", json=said,
        headers=world.headers(token, idempotent=True),
    )  # fmt: skip


@pytest.mark.req("V3-08.03")
def test_a_strategy_version_is_signed_once_and_never_with_other_rules(world: Any) -> None:
    said = _version(world)
    signed = _sign(world, said)
    assert signed.status_code == 201, signed.text
    record = signed.json()
    assert record["event_type"] == "STRATEGY_VERSION" and record["payload"] == said
    assert record["decision_id"] == said["strategy_version_id"] and record["sequence"] == 0
    # Asked again, with another key each time, the same record comes back.
    assert [_sign(world, said).json() for _ in range(2)] == [record, record]
    for changed in ({"spec_hash": "b" * 64}, {"strategy_id": new_id("strategy")}, {"created_by": new_id("user")}):  # fmt: skip
        assert _sign(world, said | changed).status_code == 409, changed
    assert _sign(world, said).json() == record, "a refused change leaves the record as it is"

    # The published keys alone prove it.
    manifest = Signer(world.signing_key).sign_manifest(record["decision_id"], [record], world.clock.now)  # fmt: skip
    assert verify_manifest(manifest, world.keys)["valid"]
    forged = copy.deepcopy(manifest)
    forged["events"][0]["payload"]["spec_hash"] = "b" * 64
    assert not verify_manifest(forged, world.keys)["valid"]


@pytest.mark.req("V3-08.03")
def test_only_the_research_service_has_a_version_signed_and_it_is_no_decision(world: Any) -> None:
    said = _version(world)
    for token in ("risk", "oms", "ledger", "compliance", "trader"):
        assert _sign(world, said, token).status_code == 403, token
    assert _sign(world, said | {"simulated": False}).status_code == 403
    assert _sign(world, said | {"tenant_id": world.other_tenant}).status_code == 422
    assert _sign(world, said).status_code == 201

    record = said["strategy_version_id"]
    for view in ("passport", "timeline"):
        assert get(world, f"/v1/decisions/{record}/{view}", "compliance").status_code == 404
    assert get(world, f"/v1/model-change-records/{record}", "compliance").status_code == 404
    assert world.append(record, "CANDIDATE_ADMITTED", world.candidate(record)).status_code == 409
    step = _step("PROPOSED", new_id("model_change"), new_id("user"))
    assert _record(world, record, step).status_code == 409

    decision = world.candidate()["decision_id"]
    assert world.append(decision, "CANDIDATE_ADMITTED", world.candidate(decision)).status_code == 201  # fmt: skip
    assert _sign(world, said | {"strategy_version_id": decision}).status_code == 409
