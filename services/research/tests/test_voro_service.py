"""VORO through its API, recording into the real Passport service.

The two services run in one process and talk over HTTP, as they will in deployment.
Evidence for V3-09.14 (the pipeline up to the proposal), V3-09.23 (rejected and no-trade
candidates get signed Passport events; missing evidence is never filled), V3-13.21 (the
three events), V3-13.16, V3-05.08 (research cannot reach an order) and AT-13.
"""

from __future__ import annotations

import pathlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_passport.verifier import verify_manifest
from aadhi_research.main import SERVICE, create_app
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService
from aadhi_sdk import conformance
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [
    pytest.mark.req("V3-09.14", "V3-09.22", "V3-09.23", "V3-13.21", "V3-13.16", "V3-05.08"),
    pytest.mark.at("AT-13"),
]

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Tokens:
    def __init__(self) -> None:
        self.callers: dict[str, dict[str, Any]] = {}

    def add(self, token: str, tenant_id: str, **claims: Any) -> None:
        self.callers[token] = {"tenant_id": tenant_id, "sub": new_id("user"), **claims}

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "roles": [], "mfa": True, "mode_ceiling": "PAPER", "actor_type": "USER",
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class World:
    def __init__(self) -> None:
        self.clock = Clock()
        self.tenant, self.other_tenant = new_id("tenant"), new_id("tenant")
        self.account, self.other_account = new_id("account"), new_id("account")
        tokens = Tokens()
        tokens.add("bot", self.tenant, actor_type="SERVICE", scopes=["service:research"])
        tokens.add(
            "bot-other", self.other_tenant, actor_type="SERVICE", scopes=["service:research"]
        )
        for name, tenant in (("reader", self.tenant), ("other-reader", self.other_tenant)):
            tokens.add(name, tenant, actor_type="SERVICE", scopes=["service:oms"])
        tokens.add("svc-no-scope", self.tenant, actor_type="SERVICE", scopes=[])
        tokens.add("trader", self.tenant, roles=["RETAIL_TRADER"], account_ids=[self.account])
        tokens.add(
            "stranger", self.tenant, roles=["RETAIL_TRADER"], account_ids=[new_id("account")]
        )
        tokens.add("risk", self.tenant, roles=["RISK_OFFICER"])
        # The research service's own identity at the Passport service, one per tenant.
        for tenant in (self.tenant, self.other_tenant):
            tokens.add(
                f"research@{tenant}", tenant, actor_type="SERVICE", scopes=["service:research"]
            )

        key = generate_signing_key(T0 - timedelta(days=1))
        self.keys = KeyRing([key.public_record()])
        self.passport_app = create_passport_app(
            signing_key=key, keys=self.keys, token_verifier=tokens, clock=self.clock
        )
        self.passport = TestClient(self.passport_app)
        self.passport_down = False
        self.passport_calls = 0

        def gate(request: httpx.Request) -> None:
            self.passport_calls += 1
            if self.passport_down:
                raise httpx.ConnectError("passport is down", request=request)

        async def hook(request: httpx.Request) -> None:
            gate(request)

        async def token_for(tenant_id: str) -> str:
            return f"research@{tenant_id}"

        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.passport_app),
            base_url="http://passport",
            event_hooks={"request": [hook]},
        )
        self.store = InMemoryCandidateStore()
        voro = VoroService(self.store, HttpPassportPort(http, token_for), clock=self.clock)
        self.client = TestClient(create_app(voro=voro, token_verifier=tokens))
        self._n = 0

    def submission(self, **overrides: Any) -> dict[str, Any]:
        now = self.clock.now
        body: dict[str, Any] = {
            "account_id": self.account, "strategy_version": "momentum@3",
            "instrument_id": new_id("instrument"), "venue_id": "PAPER", "asset_class": "EQUITY",
            "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000", "snapshot_id": "q-1"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "model_version": "trend-model@2",
            "feature_snapshot_id": "snap-7", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return body

    def submit(self, body: dict[str, Any], token: str = "bot", key: str | None = None) -> Any:
        self._n += 1
        headers = {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": key or f"voro-test-key-{self._n:08d}",
        }
        return self.client.post("/internal/v1/opportunities", json=body, headers=headers)

    def get(self, path: str, token: str = "trader") -> Any:
        return self.client.get(path, headers={"Authorization": f"Bearer {token}"})

    def timeline(self, decision_id: str) -> list[dict[str, Any]]:
        response = self.passport.get(
            f"/v1/decisions/{decision_id}/timeline", headers={"Authorization": "Bearer risk"}
        )
        assert response.status_code == 200, response.text
        return response.json()["events"]  # type: ignore[no-any-return]

    def manifest(self, decision_id: str) -> dict[str, Any]:
        headers = {"Authorization": "Bearer risk"}
        export = self.passport.post(
            f"/v1/decisions/{decision_id}/exports", json={"formats": ["JSON_MANIFEST"]},
            headers={**headers, "Idempotency-Key": f"export-{decision_id}"},
        ).json()  # fmt: skip
        return self.passport.get(export["download_urls"]["JSON_MANIFEST"], headers=headers).json()  # type: ignore[no-any-return]


@pytest.fixture
def world() -> World:
    return World()


def test_it_serves_its_voro_operations_and_nothing_outside_the_contract() -> None:
    app = create_app()
    assert conformance.unexpected_routes(app, SERVICE) == set()
    built = {op.operation_id for op in conformance.implemented_operations(app, SERVICE)}
    assert {"submitOpportunity", "listOpportunities", "getOpportunityEvidence"} <= built
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/readyz").status_code == 200
    assert client.get("/version").json()["live_trading_enabled"] is False
    assert client.get("/v1/opportunities").status_code == 401


def test_a_candidate_with_enough_edge_is_proposed_with_signed_evidence(world: World) -> None:
    response = world.submit(world.submission(source_signal_id="sig-42"))
    assert response.status_code == 201, response.text
    evidence = response.json()
    models.DecisionEvidence.model_validate(evidence)
    candidate = evidence["candidate"]
    assert candidate["decision_code"] == "PROPOSED" and candidate["validator_result"] == "ATTESTED"
    assert candidate["tenant_id"] == world.tenant and candidate["simulated"] is True
    assert candidate["net_edge"]["amount"] == "2589.09"
    assert evidence["attestation"]["candidate_hash"] == candidate["candidate_hash"]
    assert evidence["risk_decision"] is None, "risk has not decided; VORO does not decide for it"
    assert evidence["plain_reason"].startswith("Proposed to risk.")

    events = world.timeline(candidate["decision_id"])
    assert [e["event_type"] for e in events] == [
        "CANDIDATE_ADMITTED",
        "ELIGIBILITY_CHECKED",
        "VALIDATION_ATTESTED",
        "PROPOSED",
    ]
    assert events[0]["payload"]["candidate_hash"] == candidate["candidate_hash"]
    assert events[3]["payload"]["uncertainty"] == "1750.00"
    assert events[3]["payload"]["cost_estimate_ref"].startswith("cost_")
    assert verify_manifest(world.manifest(candidate["decision_id"]), world.keys)["valid"]

    passport = world.passport.get(
        f"/v1/decisions/{candidate['decision_id']}/passport",
        headers={"Authorization": "Bearer trader"},
    ).json()
    assert passport["decision_code"] == "PROPOSED", "not approved: that is for risk and the rules"
    assert passport["source_signal_id"] == "sig-42" and passport["model_version"] == "trend-model@2"
    assert passport["validator_attestation_ref"] == evidence["attestation"]["attestation_id"]
    assert passport["order_refs"] == []


@pytest.mark.parametrize(
    ("overrides", "code", "reasons"),
    [
        ({"confidence": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"]),
        ({"quote": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"]),
        ({"confidence": "0.2"}, "NO_TRADE", ["LOW_CONFIDENCE"]),
        ({"forecast_range": {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 60}}, "NO_TRADE", ["COST_EXCEEDS_EDGE"]),
        ({"eligibility_status": "INELIGIBLE"}, "REJECTED", ["INELIGIBLE"]),
    ],
)  # fmt: skip
def test_a_declined_candidate_is_signed_evidence_too(
    world: World, overrides: dict[str, Any], code: str, reasons: list[str]
) -> None:
    evidence = world.submit(world.submission(**overrides)).json()
    candidate = evidence["candidate"]
    assert (candidate["decision_code"], candidate["reason_codes"]) == (code, reasons)
    events = world.timeline(candidate["decision_id"])
    assert [e["event_type"] for e in events][-1] == "DECISION_MADE"
    assert events[-1]["payload"] == {
        "decision_code": code,
        "reason_codes": reasons,
        "decided_by": "voro-policy@3",
    }
    assert all(e["signature"] for e in events)
    assert verify_manifest(world.manifest(candidate["decision_id"]), world.keys)["valid"]
    passport = world.passport.get(
        f"/v1/decisions/{candidate['decision_id']}/passport",
        headers={"Authorization": "Bearer risk"},
    ).json()
    assert (passport["decision_code"], passport["reconciliation_status"]) == (
        code,
        "NOT_APPLICABLE",
    )


def test_missing_evidence_is_named_and_never_filled_in(world: World) -> None:
    quote = {"as_of": stamp(world.clock.now), "bid": "999.50", "ask": "1000.50"}
    evidence = world.submit(world.submission(quote=quote, confidence=None)).json()
    candidate = evidence["candidate"]
    assert candidate["absences"] == [
        {"field": "quote.ask_size", "reason": "NOT_PROVIDED"},
        {"field": "quote.bid_size", "reason": "NOT_PROVIDED"},
        {"field": "confidence", "reason": "NOT_PROVIDED"},
    ]
    for name in ["cost_breakdown", "gross_edge", "net_edge", "conservative_net_edge", "confidence"]:
        assert candidate[name] is None, name
    assert evidence["plain_reason"] == (
        "No trade. Reason: required evidence is missing. "
        "Missing: quote.ask_size, quote.bid_size, confidence."
    )


def test_an_expired_candidate_is_recorded_as_expired(world: World) -> None:
    body = world.submission()
    world.clock.now += timedelta(minutes=6)
    candidate = world.submit(body).json()["candidate"]
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("EXPIRED", ["EXPIRED"])
    assert world.timeline(candidate["decision_id"])[-1]["payload"]["decision_code"] == "EXPIRED"


def test_if_the_passport_cannot_sign_there_is_no_proposal(world: World) -> None:
    """Fail closed, then continue the same decision on retry instead of making a second."""
    world.passport_down = True
    body = world.submission()
    refused = world.submit(body, key="retry-key-0000000001")
    assert (refused.status_code, refused.json()["code"]) == (503, "DEPENDENCY_UNAVAILABLE")
    assert world.get("/v1/opportunities", "risk").json()["items"] == []
    assert world.store._outbox == [], "nothing is announced without signed evidence"

    world.passport_down = False
    world.clock.now += timedelta(seconds=2)
    again = world.submit(body, key="retry-key-0000000001")
    assert again.status_code == 201
    candidate = again.json()["candidate"]
    assert candidate["decision_code"] == "PROPOSED"
    assert len(world.timeline(candidate["decision_id"])) == 4

    calls = world.passport_calls
    repeat = world.submit(body, key="retry-key-0000000001")
    assert repeat.json() == again.json() and world.passport_calls == calls, (
        "answered from the record"
    )
    assert len(world.get("/v1/opportunities", "risk").json()["items"]) == 1
    different = world.submit(world.submission(), key="retry-key-0000000001")
    assert different.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_a_failure_midway_resumes_without_duplicate_events(world: World) -> None:
    body = world.submission()
    real_gate = world.passport_calls

    class FailThird:
        def __init__(self) -> None:
            self.seen = 0

    counter = FailThird()
    original = world.client.app.state.voro._passport.append  # type: ignore[attr-defined]

    async def flaky(tenant_id: str, **kwargs: Any) -> dict[str, Any]:
        counter.seen += 1
        if counter.seen == 3:
            from aadhi_research.voro.ports import PassportUnavailable

            raise PassportUnavailable("timeout")
        return await original(tenant_id, **kwargs)  # type: ignore[no-any-return]

    world.client.app.state.voro._passport.append = flaky  # type: ignore[attr-defined]
    assert world.submit(body, key="midway-key-000000001").status_code == 503
    done = world.submit(body, key="midway-key-000000001")
    assert done.status_code == 201
    events = world.timeline(done.json()["candidate"]["decision_id"])
    assert [e["sequence"] for e in events] == [0, 1, 2, 3], "the first two were not signed twice"
    assert world.passport_calls > real_gate


def test_only_a_service_with_the_submit_scope_may_submit(world: World) -> None:
    for token in ["trader", "risk", "svc-no-scope"]:
        refused = world.submit(world.submission(), token=token)
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN")
    assert (
        world.client.post("/internal/v1/opportunities", json=world.submission()).status_code == 400
    )
    live = world.submit(world.submission(mode="AUTONOMOUS"))
    assert (live.status_code, live.json()["code"]) == (403, "LIVE_TRADING_DISABLED")
    assert world.submit(world.submission(quantity=100.5)).status_code == 422
    assert world.submit(world.submission(tenant_id=world.other_tenant)).status_code == 422
    assert world.get("/v1/opportunities", "risk").json()["items"] == []


def test_opportunities_are_listed_by_tenant_account_and_decision(world: World) -> None:
    proposed = [
        world.submit(world.submission()).json()["candidate"]["candidate_id"] for _ in range(3)
    ]
    declined = world.submit(world.submission(confidence="0.1")).json()["candidate"]["candidate_id"]
    elsewhere = world.submit(world.submission(account_id=world.other_account)).json()["candidate"][
        "candidate_id"
    ]
    foreign = world.submit(world.submission(), token="bot-other").json()["candidate"]

    page = world.get("/v1/opportunities").json()
    models.OpportunityPage.model_validate(page)
    assert [c["candidate_id"] for c in page["items"]] == [declined, *reversed(proposed)], (
        "newest first, own account only"
    )
    assert page["next_cursor"] is None
    everything = world.get("/v1/opportunities", "risk").json()["items"]
    assert next(c["candidate_id"] for c in everything) == elsewhere and len(everything) == 5
    assert foreign["candidate_id"] not in {c["candidate_id"] for c in everything}
    assert world.get("/v1/opportunities", "stranger").json()["items"] == []

    only_declined = world.get("/v1/opportunities?decision_code=NO_TRADE").json()["items"]
    assert [c["candidate_id"] for c in only_declined] == [declined]
    by_account = world.get(f"/v1/opportunities?account_id={world.other_account}", "risk").json()[
        "items"
    ]
    assert [c["candidate_id"] for c in by_account] == [elsewhere]
    assert world.get(f"/v1/opportunities?account_id={world.other_account}").status_code == 403

    first = world.get("/v1/opportunities?limit=2").json()
    second = world.get(f"/v1/opportunities?limit=2&cursor={first['next_cursor']}").json()
    assert [c["candidate_id"] for c in first["items"] + second["items"]] == [
        declined,
        *reversed(proposed),
    ]
    assert second["next_cursor"] is None
    for bad in ["limit=0", "limit=501", "cursor=%25%25", "decision_code=MAYBE", "account_id=42"]:
        assert world.get(f"/v1/opportunities?{bad}").status_code == 422, bad


def test_evidence_is_shown_only_to_those_who_may_see_the_account(world: World) -> None:
    candidate = world.submit(world.submission()).json()["candidate"]
    path = f"/v1/opportunities/{candidate['candidate_id']}/evidence"
    evidence = world.get(path).json()
    models.DecisionEvidence.model_validate(evidence)
    assert evidence["candidate"] == candidate and evidence["simulated"] is True
    assert world.get(path, "risk").status_code == 200
    assert world.get(path, "stranger").status_code == 403
    foreign = world.submit(world.submission(), token="bot-other").json()["candidate"]
    assert world.get(f"/v1/opportunities/{foreign['candidate_id']}/evidence").status_code == 404
    assert world.get(f"/v1/opportunities/{new_id('candidate')}/evidence").status_code == 404
    assert world.client.get(path).status_code == 401


async def test_each_decision_is_announced_with_its_events(world: World) -> None:
    proposed = world.submit(world.submission()).json()["candidate"]
    declined = world.submit(world.submission(confidence="0.1")).json()["candidate"]
    parsed = [parse_event(raw) for raw in await world.store.outbox(world.tenant)]
    kinds = [(envelope.event_type, envelope.partition_key) for envelope, _ in parsed]
    assert kinds == [
        ("opportunity.candidate/v1", proposed["decision_id"]),
        ("validation.attested/v1", proposed["candidate_id"]),
        ("opportunity.candidate/v1", declined["decision_id"]),
        ("validation.attested/v1", declined["candidate_id"]),
        ("decision.abstained/v1", declined["decision_id"]),
    ]
    for envelope, _payload in parsed:
        assert envelope.producer == "research" and envelope.tenant_id == world.tenant
        assert envelope.simulated is True and envelope.correlation_id in (
            proposed["decision_id"],
            declined["decision_id"],
        )
    abstained = parsed[-1][1].to_wire()
    assert (
        abstained["reason_codes"] == ["LOW_CONFIDENCE"]
        and abstained["candidate_hash"] == declined["candidate_hash"]
    )


def test_without_a_passport_service_every_submission_is_refused() -> None:
    tokens = Tokens()
    tenant = new_id("tenant")
    tokens.add("bot", tenant, actor_type="SERVICE", scopes=["service:research"])
    client = TestClient(create_app(token_verifier=tokens))
    world = World()
    refused = client.post(
        "/internal/v1/opportunities", json=world.submission(),
        headers={"Authorization": "Bearer bot", "Idempotency-Key": "unconfigured-key-0001"},
    )  # fmt: skip
    assert (refused.status_code, refused.json()["code"]) == (503, "DEPENDENCY_UNAVAILABLE")


def test_voro_has_no_way_to_reach_an_order() -> None:
    """V3-05.08: research code imports nothing that can place, change or cancel an order."""
    root = pathlib.Path(__file__).parents[1] / "src" / "aadhi_research" / "voro"
    source = "\n".join(path.read_text() for path in root.glob("*.py"))
    for forbidden in ["aadhi_oms", "aadhi_adapter", "/v1/orders", "adapters.paper", "aadhi_risk"]:
        assert forbidden not in source, forbidden
    lines = source.splitlines()
    posts = [n for n, line in enumerate(lines) if ".post(" in line and "router" not in line]
    # Two calls, both to the Passport service's signer: a decision's events, and the steps
    # of a governed model change.
    assert sorted(lines[n + 1].strip() for n in posts) == [
        '"/internal/v1/passport/events",',
        '"/internal/v1/passport/model-changes",',
    ], "the only calls VORO makes are to the Passport service"


def test_an_nse_candidate_is_costed_at_the_published_rates_and_says_so(world: World) -> None:
    evidence = world.submit(world.submission(venue_id="NSE")).json()
    candidate = evidence["candidate"]
    assert candidate["decision_code"] == "PROPOSED", candidate["reason_codes"]
    assert candidate["assumptions_id"] == "zerodha-equity@2026-12-23+execution-assumed@2"
    costs = candidate["cost_breakdown"]
    assert costs["fee_schedule_version"] == candidate["assumptions_id"]
    assert (costs["brokerage"], costs["depository"]) == ("0.00", "13.00")
    assert "Not confirmed by the account owner" in evidence["cost_basis"]
    assert "An estimate" in evidence["cost_basis"]
    models.DecisionEvidence.model_validate(evidence)
    # Read back later, the evidence still carries where the rates came from.
    again = world.get(f"/v1/opportunities/{candidate['candidate_id']}/evidence").json()
    assert again["cost_basis"] == evidence["cost_basis"]

    paper = world.submit(world.submission()).json()
    assert paper["candidate"]["assumptions_id"] == "paper-assumed@2"
    assert paper["cost_basis"].startswith("Assumed")
    assert paper["candidate"]["cost_breakdown"].get("depository") is None


@pytest.mark.req("V3-06.18", "V3-09.16")
def test_a_signal_submitted_twice_is_one_candidate_and_one_decision(world: World) -> None:
    first = world.submit(world.submission(source_signal_id="sig-7"))
    assert first.status_code == 201, first.text
    evidence = first.json()
    assert evidence["duplicate"] is False
    candidate = evidence["candidate"]
    events = world.timeline(candidate["decision_id"])
    calls = world.passport_calls

    # The same signal again: a new request, a later moment, another venue and price.
    world.clock.now += timedelta(seconds=20)
    again = world.submit(
        world.submission(
            source_signal_id="sig-7",
            instrument_id=candidate["instrument_ids"][0],
            venue_id="NSE",
            quote={"as_of": stamp(world.clock.now), "bid": "1001", "ask": "1002", "bid_size": "10", "ask_size": "10"},
        )
    )  # fmt: skip
    assert again.status_code == 201, again.text
    repeat = again.json()
    assert repeat["duplicate"] is True
    assert repeat["candidate"] == candidate, "the stable candidate of the first submission"
    assert world.passport_calls == calls, "nothing new was sent to the Passport"
    assert world.timeline(candidate["decision_id"]) == events
    listed = world.get("/v1/opportunities").json()["items"]
    assert [item["candidate_id"] for item in listed] == [candidate["candidate_id"]]

    # What is not the same signal is evaluated on its own.
    for change in (
        {"source_signal_id": "sig-8"},
        {"side": "SELL", "forecast_range": {"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 3600}},
        {"strategy_version": "momentum@4"},
        {"account_id": new_id("account")},
    ):  # fmt: skip
        body = world.submission(
            **{"source_signal_id": "sig-7", "instrument_id": candidate["instrument_ids"][0], **change}
        )  # fmt: skip
        other = world.submit(body).json()
        assert other["duplicate"] is False, change
        assert other["candidate"]["candidate_id"] != candidate["candidate_id"], change
    # Two submissions without a signal ID are never taken for each other.
    unnamed = [world.submit(world.submission()).json() for _ in range(2)]
    assert unnamed[0]["candidate"]["candidate_id"] != unnamed[1]["candidate"]["candidate_id"]
    assert not unnamed[0]["duplicate"] and not unnamed[1]["duplicate"]


@pytest.mark.req("V3-06.18", "V3-09.16", "V3-09.23")
def test_a_repeat_finishes_a_first_submission_that_stopped_midway(world: World) -> None:
    body = world.submission(source_signal_id="sig-9")
    world.passport_down = True
    assert world.submit(body).status_code == 503
    world.passport_down = False

    # The strategy sends the signal again under a new request key.
    finished = world.submit(body)
    assert finished.status_code == 201, finished.text
    evidence = finished.json()
    assert evidence["duplicate"] is True
    events = world.timeline(evidence["candidate"]["decision_id"])
    assert [e["event_type"] for e in events] == [
        "CANDIDATE_ADMITTED", "ELIGIBILITY_CHECKED", "VALIDATION_ATTESTED", "PROPOSED",
    ]  # fmt: skip
    assert len(world.get("/v1/opportunities").json()["items"]) == 1


@pytest.mark.req("V3-06.18")
def test_a_frozen_copy_is_read_by_who_may_see_the_account_and_only_against_the_record(
    world: World,
) -> None:
    candidate = world.submit(world.submission()).json()["candidate"]
    path = f"/v1/opportunities/{candidate['candidate_id']}/snapshot"
    for token in ("trader", "risk"):
        frozen = world.get(path, token)
        assert frozen.status_code == 200, frozen.text
        models.OpportunitySnapshot.model_validate(frozen.json())
    body = frozen.json()
    assert body["intact"] is True and body["snapshot"]["source_snapshot_ref"] == "snap-7"
    assert body.get("tested_trades") is None, "the forecast came with the candidate"
    assert world.get(path, "stranger").status_code == 403
    assert world.get(path, "other-reader").status_code == 404
    # A service may read it only if it may read the trades of a backtest.
    assert world.get(path, "reader").status_code == 200
    for service in ("bot", "bot-other", "svc-no-scope"):
        assert world.get(path, service).status_code == 403, service
    # Without the signed record nothing can be said about the copy.
    world.passport_down = True
    assert world.get(path).status_code == 503
    world.passport_down = False

    # A copy that is gone is said to be gone. It is not put together again.
    world.store._frozen.clear()
    assert world.get(path).status_code == 409


@pytest.mark.req("V3-06.18")
def test_a_decision_from_before_copies_were_kept_has_none(world: World) -> None:
    candidate = world.submit(world.submission()).json()["candidate"]
    for earlier in ("snap-7", "bars:" + "ab" * 32, None):
        candidate["feature_snapshot_id"] = earlier
        world.store._records[(world.tenant, candidate["candidate_id"])]["candidate"] = candidate
        answer = world.get(f"/v1/opportunities/{candidate['candidate_id']}/snapshot")
        assert answer.status_code == 404
        assert answer.json()["title"] == "A frozen copy for this opportunity not found"


@pytest.mark.req("V3-06.18", "V3-05.09")
def test_a_copy_with_prices_that_are_not_for_sharing_says_so(world: World) -> None:
    restricted = {
        "provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL",
        "sharing": "NOT_FOR_SHARING",
    }  # fmt: skip
    candidate = world.submit(world.submission(price_sources=[restricted])).json()["candidate"]
    frozen = world.get(f"/v1/opportunities/{candidate['candidate_id']}/snapshot").json()
    assert frozen["sharing_notice"] == candidate["sharing_notice"]
    assert "CoinDCX" in frozen["sharing_notice"] and frozen["intact"] is True
