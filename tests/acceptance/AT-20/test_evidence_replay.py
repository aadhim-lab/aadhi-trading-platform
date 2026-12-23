"""AT-20, Replay: a recorded decision is re-run from its recorded inputs, or declared
unverifiable.

VORO, the Passport service and the replay service run together. A decision is made and
signed, then replayed. AT-20.06 (actual and hypothetical results labelled apart) is not
claimed here: counterfactual replay is Phase 2. A pass for the group still needs it and the
independent reviewer.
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
from aadhi_replay.engine import replay_decision
from aadhi_replay.ports import HttpPassportReader, InMemoryReplayStore
from aadhi_replay.service import ReplayService
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import evaluate
from aadhi_research.voro.policy import DEFAULT_POLICY
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService
from aadhi_sdk.auth import Principal
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.at("AT-20"), pytest.mark.req("V3-27.11", "V3-27.13", "V3-28.09")]

TENANT, ACCOUNT = new_id("tenant"), new_id("account")
T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)


def principal(*scopes: str) -> Principal:
    return Principal(
        subject=new_id("user"), tenant_id=TENANT, roles=frozenset(), mfa=True,
        mode_ceiling=models.ExecutionMode.PAPER, scopes=frozenset(scopes), actor_type="SERVICE",
    )  # fmt: skip


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "tenant_id": TENANT, "mfa": True, "mode_ceiling": "PAPER", "roles": [],
                "scopes": ["service:research"], "actor_type": "SERVICE",
            }
        )  # fmt: skip


class Bench:
    def __init__(self) -> None:
        self.now = T0
        self.requests: list[str] = []
        key = generate_signing_key(T0 - timedelta(days=1))
        passport = create_passport_app(
            signing_key=key,
            keys=KeyRing([key.public_record()]),
            token_verifier=Tokens(),
            clock=lambda: self.now,
        )

        async def note(request: httpx.Request) -> None:
            self.requests.append(f"{request.method} {request.url.path}")

        async def token(_: str) -> str:
            return "service"

        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=passport),
            base_url="http://passport",
            event_hooks={"request": [note]},
        )
        self.voro = VoroService(
            InMemoryCandidateStore(), HttpPassportPort(self.http, token), clock=lambda: self.now
        )
        self.store = InMemoryReplayStore()
        self.replays = ReplayService(
            self.store, HttpPassportReader(self.http, token), clock=lambda: self.now
        )
        self._n = 0

    def key(self) -> str:
        self._n += 1
        return f"at20-request-{self._n:08d}"

    def submission(self, **overrides: Any) -> models.OpportunitySubmission:
        body: dict[str, Any] = {
            "account_id": ACCOUNT, "strategy_version": "momentum@3", "instrument_id": new_id("instrument"),
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(self.now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "eligibility_status": "ELIGIBLE", "observation_time": stamp(self.now),
            "expiry_time": stamp(self.now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return models.OpportunitySubmission.model_validate(body)

    async def decide(self, **overrides: Any) -> dict[str, Any]:
        record = await self.voro.submit(
            principal("service:research"), self.submission(**overrides), self.key()
        )
        return record["candidate"]  # type: ignore[no-any-return]

    async def replay(self, decision_id: str) -> dict[str, Any]:
        body = models.ReplayRequest.model_validate(
            {"decision_id": decision_id, "replay_type": "EVIDENCE"}
        )
        job = await self.replays.create(principal(), body, self.key())
        models.ScenarioJob.model_validate(job)
        assert job["simulated"] is True and job["hypothetical_outcome"] is None
        return job

    async def append(
        self, decision_id: str, event_type: str, payload: dict[str, Any], **extra: Any
    ) -> None:
        response = await self.http.post(
            "/internal/v1/passport/events",
            json={"decision_id": decision_id, "event_type": event_type, "event_time": stamp(self.now), "payload": payload, **extra},
            headers={"Authorization": "Bearer service", "Idempotency-Key": self.key()},
        )  # fmt: skip
        assert response.status_code == 201, response.text

    async def events(self, decision_id: str) -> list[dict[str, Any]]:
        response = await self.http.get(
            f"/v1/decisions/{decision_id}/timeline", headers={"Authorization": "Bearer service"}
        )
        return response.json()["events"]  # type: ignore[no-any-return]

    def hand_made(self, **changes: Any) -> dict[str, Any]:
        """A candidate as VORO would record it, for writing to the Passport directly."""
        candidate = evaluate(
            self.submission(), tenant_id=TENANT, policy=DEFAULT_POLICY, schedules=ScheduleBook(), now=self.now,
            candidate_id=new_id("candidate"), decision_id=new_id("decision"), trace_id="at-20",
        ).candidate  # fmt: skip
        candidate.update(changes)
        return candidate


@pytest.fixture
def bench() -> Bench:
    return Bench()


@pytest.mark.scenario("AT-20.01")
async def test_a_recorded_decision_replays_to_the_same_result(bench: Bench) -> None:
    cases: list[dict[str, Any]] = [
        {},
        {"confidence": "0.30"},
        {"quote": None},
        {"eligibility_status": "INELIGIBLE"},
        {"forecast_range": {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 60}},
        {"asset_class": "CRYPTO_DERIVATIVE", "currency": "USDT", "funding_rate": "0.0001", "funding_interval_seconds": 28800},
        {"venue_id": "NSE"},  # costed from the shared published fee schedule
    ]  # fmt: skip
    for overrides in cases:
        candidate = await bench.decide(**overrides)
        job = await bench.replay(candidate["decision_id"])
        assert job["status"] == "MATCHED", (overrides, job)
        assert (
            job["original_decision_code"]
            == job["replayed_decision_code"]
            == candidate["decision_code"]
        )
        assert job["differences"] == [] and job["unverifiable_reason"] is None
        assert job["outcome_kind"] == "VERIFICATION"
        again = await bench.replay(candidate["decision_id"])
        assert again["input_manifest_hash"] == job["input_manifest_hash"], (
            "same inputs, same replay"
        )


@pytest.mark.scenario("AT-20.01")
async def test_a_record_that_does_not_follow_from_its_inputs_is_a_mismatch(bench: Bench) -> None:
    doctored = bench.hand_made(net_edge={"amount": "9999.00", "currency": "INR"})
    await bench.append(doctored["decision_id"], "CANDIDATE_ADMITTED", doctored)
    job = await bench.replay(doctored["decision_id"])
    assert job["status"] == "MISMATCHED" and job["differences"] == ["net_edge"]

    wrong_verdict = bench.hand_made()
    await bench.append(wrong_verdict["decision_id"], "CANDIDATE_ADMITTED", wrong_verdict)
    await bench.append(
        wrong_verdict["decision_id"], "DECISION_MADE",
        {"decision_code": "NO_TRADE", "reason_codes": ["LOW_CONFIDENCE"], "decided_by": "voro-policy@1"},
    )  # fmt: skip
    job = await bench.replay(wrong_verdict["decision_id"])
    assert (job["status"], job["differences"]) == ("MISMATCHED", ["final_decision"])
    assert (job["original_decision_code"], job["replayed_decision_code"]) == (
        "NO_TRADE",
        "PROPOSED",
    )


@pytest.mark.scenario("AT-20.02")
async def test_missing_inputs_or_unknown_rules_are_unverifiable_not_guessed(bench: Bench) -> None:
    cases = [
        ({"quantity": None}, "NOT_PROVIDED", "quantity"),
        ({"policy_version": "voro-policy@0"}, "UNVERIFIABLE", "Policy voro-policy@0 is not known"),
        (
            {"assumptions_id": "paper-assumed@0"},
            "UNVERIFIABLE",
            "Fee schedule paper-assumed@0 is not known",
        ),
    ]
    for changes, reason, detail in cases:
        candidate = bench.hand_made(**changes)
        await bench.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
        job = await bench.replay(candidate["decision_id"])
        assert (job["status"], job["unverifiable_reason"]) == ("UNVERIFIABLE", reason), changes
        assert detail in job["detail"] and job["replayed_decision_code"] is None


@pytest.mark.scenario("AT-20.02")
async def test_a_record_whose_signatures_do_not_hold_is_unverifiable(bench: Bench) -> None:
    candidate = await bench.decide()

    class Altered:
        async def verified_events(self, tenant_id: str, decision_id: str, request_key: str) -> Any:
            events = await bench.events(decision_id)
            return events, {"valid": False, "status": "TAMPERED"}

    replays = ReplayService(InMemoryReplayStore(), Altered())
    body = models.ReplayRequest.model_validate(
        {"decision_id": candidate["decision_id"], "replay_type": "EVIDENCE"}
    )
    job = await replays.create(principal(), body, bench.key())
    assert (job["status"], job["unverifiable_reason"]) == ("UNVERIFIABLE", "UNVERIFIABLE")
    assert "TAMPERED" in job["detail"] and job["replayed_decision_code"] is None


@pytest.mark.scenario("AT-20.03")
async def test_replay_uses_the_frozen_recorded_inputs_not_current_data(bench: Bench) -> None:
    candidate = await bench.decide()
    bench.now += timedelta(days=30)  # the quote is long stale and the candidate long expired
    bench.requests.clear()
    job = await bench.replay(candidate["decision_id"])
    assert job["status"] == "MATCHED" and job["replayed_decision_code"] == "PROPOSED"
    assert job["created_at"] == stamp(bench.now), "run now, decided as of then"
    # Everything it read came from the Passport service: no market data, no other service.
    assert bench.requests == [
        f"POST /v1/decisions/{candidate['decision_id']}/exports",
        next(r for r in bench.requests if r.startswith("GET /v1/exports/")),
        "POST /v1/passport/verify",
    ]


@pytest.mark.scenario("AT-20.04")
async def test_replay_has_no_look_ahead(bench: Bench) -> None:
    candidate = await bench.decide()
    before = await bench.replay(candidate["decision_id"])
    events = await bench.events(candidate["decision_id"])

    # What happened afterwards is in the same chain and must not reach the replay.
    bench.now += timedelta(seconds=1)
    await bench.append(
        candidate["decision_id"],
        "CORRECTION",
        {"reason": "later revision", "payload": {"uncertainty": "1.00"}},
        supersedes_sequence=3,
    )
    await bench.append(
        candidate["decision_id"],
        "DECISION_MADE",
        {
            "decision_code": "REJECTED",
            "reason_codes": ["MANUAL_OVERRIDE"],
            "decided_by": "risk-officer",
        },
    )
    after = await bench.replay(candidate["decision_id"])
    assert after["status"] == "MATCHED" and after["replayed_decision_code"] == "PROPOSED"
    assert after["input_manifest_hash"] == before["input_manifest_hash"]

    # The engine takes its time from the record. A quote dated after the decision could
    # not have been known then, so it is treated as it would have been: not usable.
    assert replay_decision(events).status == "MATCHED"
    future = bench.hand_made()
    future["quote"]["as_of"] = stamp(bench.now + timedelta(hours=1))
    await bench.append(future["decision_id"], "CANDIDATE_ADMITTED", future)
    job = await bench.replay(future["decision_id"])
    assert job["status"] == "MISMATCHED" and job["replayed_decision_code"] == "NO_TRADE"


@pytest.mark.scenario("AT-20.05")
async def test_replay_has_no_order_side_effects_and_no_order_access(bench: Bench) -> None:
    candidate = await bench.decide()
    before = await bench.events(candidate["decision_id"])
    for _ in range(3):
        await bench.replay(candidate["decision_id"])
    assert await bench.events(candidate["decision_id"]) == before, (
        "a replay adds no event to the decision"
    )
    announced = await bench.store.outbox(TENANT)
    assert [e["event_type"] for e in announced] == ["replay.completed/v1"] * 3
    assert all(e["producer"] == "replay" and e["simulated"] is True for e in announced)

    root = pathlib.Path(__file__).parents[3] / "services" / "replay" / "src" / "aadhi_replay"
    source = "\n".join(path.read_text() for path in root.glob("*.py"))
    for forbidden in [
        "aadhi_oms",
        "aadhi_adapter",
        "aadhi_risk",
        "/v1/orders",
        "/internal/v1/passport/events",
    ]:
        assert forbidden not in source, forbidden
