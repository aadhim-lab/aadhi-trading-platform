"""AT-20, Replay: a recorded decision is re-run from its recorded inputs, or declared
unverifiable.

VORO, the Passport service and the replay service run together. A decision is made and
signed, then replayed. AT-20.06 is proven for what the beta has: what a replay works out is
hypothetical, what the record says happened is actual, and the two are separate, labelled
things in the answer, the event and the report. Counterfactual replay (AT-20.07) is Phase 2;
a pass for the group still needs it and the independent reviewer.
"""

from __future__ import annotations

import csv
import io
import pathlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_replay import results as replay_results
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
        {"decision_code": "NO_TRADE", "reason_codes": ["LOW_CONFIDENCE"], "decided_by": wrong_verdict["policy_version"]},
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
@pytest.mark.req("V3-05.08")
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


# -- AT-20.06: actual and hypothetical results are labelled apart ---------------------------

MONEY_FIELDS = {"gross_edge", "net_edge", "conservative_net_edge"}
ORDER_FIELDS = {"order_refs", "order_state", "fill_refs", "reconciliation_status", "outcome_ref"}


def apart(job: dict[str, Any]) -> dict[str, Any]:
    """The three results of a replay, after checking that they cannot be mistaken for one
    another: each says what it is in fixed words, and neither has a place for the other's
    content."""
    models.ScenarioJob.model_validate(job)
    found: dict[str, Any] = job["results"]
    expected, actual, hypothetical = found["expected"], found["actual"], found["hypothetical"]
    assert [expected["kind"], actual["kind"], hypothetical["kind"]] == [
        "EXPECTED", "ACTUAL", "HYPOTHETICAL",
    ]  # fmt: skip
    labels = [lane["label"] for lane in (expected, actual, hypothetical)]
    assert len(set(labels)) == 3 and all(labels)
    assert labels[1].startswith("Actual") and labels[2].startswith("Hypothetical")
    assert "not a result" in labels[0] and "not a result" in labels[2]
    assert all(lane["simulated"] is True for lane in (expected, actual, hypothetical))
    # What happened has no place for an amount, and what was worked out none for an order.
    assert not MONEY_FIELDS & set(actual) and "decision_code" not in actual
    assert not ORDER_FIELDS & set(hypothetical) and not ORDER_FIELDS & set(expected)
    for lane in (expected, actual, hypothetical):
        assert lane["available"] is (lane["absence_reason"] is None), "absent with a reason"
    # A replay's own result is never reported as an outcome.
    assert job["hypothetical_outcome"] is None and job["outcome_kind"] == "VERIFICATION"
    return found


def report_rows(content: bytes) -> list[dict[str, str]]:
    rows = list(csv.DictReader(io.StringIO(content.decode("utf-8"))))
    assert [row["result_kind"] for row in rows] == ["EXPECTED", "ACTUAL", "HYPOTHETICAL"]
    for row in rows:
        assert row["label"] == replay_results.LABELS[row["result_kind"]]
        assert row["simulated"] == "true"
    return rows


@pytest.mark.scenario("AT-20.06")
async def test_what_a_replay_works_out_is_never_shown_as_what_happened(bench: Bench) -> None:
    """A record whose forecast was altered: the recorded figure, the re-run figure and what
    happened are three separate, labelled things, and each figure is in one place only."""
    honest = bench.hand_made()
    doctored = bench.hand_made(net_edge={"amount": "9999.00", "currency": "INR"})
    await bench.append(doctored["decision_id"], "CANDIDATE_ADMITTED", doctored)
    job = await bench.replay(doctored["decision_id"])
    assert job["status"] == "MISMATCHED"
    found = apart(job)

    expected, actual, hypothetical = found["expected"], found["actual"], found["hypothetical"]
    assert expected["net_edge"] == {"amount": "9999.00", "currency": "INR"}, "as recorded"
    assert hypothetical["net_edge"] == honest["net_edge"] != expected["net_edge"]
    assert hypothetical["basis"] == "RERUN_OF_RECORDED_INPUTS"
    assert hypothetical["decision_code"] == job["replayed_decision_code"]
    assert "did not happen" in hypothetical["statement"]
    # Nothing happened after this decision, and the replay does not make something up.
    assert actual["available"] is True
    assert (actual["order_refs"], actual["fill_refs"]) == ([], [])
    assert (actual["order_state"], actual["reconciliation_status"]) == (None, None)
    assert "No order" in actual["statement"]
    assert "9999" not in str(actual) and honest["net_edge"]["amount"] not in str(actual)

    # The same three reach whoever listens for the event, and the report.
    (announced,) = await bench.store.outbox(TENANT)
    assert announced["payload"]["results"] == found
    content, restricted = await bench.replays.report(principal(), job["replay_id"])
    assert restricted is False and job["sharing_notice"] is None
    rows = report_rows(content)
    assert all(row["sharing_notice"] == "" for row in rows)
    assert rows[0]["net_edge"] == "9999.00 INR"
    assert rows[2]["net_edge"] == f"{honest['net_edge']['amount']} INR"
    assert (rows[1]["net_edge"], rows[1]["gross_edge"], rows[1]["decision_code"]) == ("", "", "")
    assert rows[2]["basis"] == "RERUN_OF_RECORDED_INPUTS" and rows[2]["order_refs"] == ""

    # The decision's own record and its export are untouched: a replay adds nothing to them.
    chain = await bench.events(doctored["decision_id"])
    assert [e["event_type"] for e in chain] == ["CANDIDATE_ADMITTED"]


@pytest.mark.scenario("AT-20.06")
async def test_a_replay_that_cannot_be_run_gives_no_hypothetical_figure(bench: Bench) -> None:
    candidate = bench.hand_made(quantity=None)
    await bench.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
    job = await bench.replay(candidate["decision_id"])
    found = apart(job)
    hypothetical = found["hypothetical"]
    assert job["status"] == "UNVERIFIABLE"
    assert (hypothetical["available"], hypothetical["absence_reason"]) == (False, "NOT_PROVIDED")
    assert all(hypothetical[name] is None for name in MONEY_FIELDS | {"decision_code"})
    assert "never a guess" in hypothetical["statement"]
    # What the record says was expected is still shown, as recorded.
    assert found["expected"]["net_edge"] == candidate["net_edge"]

    # A record whose signatures do not hold is relied on for nothing.
    signed = await bench.decide()

    class Altered:
        async def verified_events(self, tenant_id: str, decision_id: str, request_key: str) -> Any:
            return await bench.events(decision_id), {"valid": False, "status": "TAMPERED"}

    replays = ReplayService(InMemoryReplayStore(), Altered())
    body = models.ReplayRequest.model_validate(
        {"decision_id": signed["decision_id"], "replay_type": "EVIDENCE"}
    )
    found = apart(await replays.create(principal(), body, bench.key()))
    for lane in found.values():
        assert (lane["available"], lane["absence_reason"]) == (False, "UNVERIFIABLE")
    assert all(found[k][name] is None for k in ("expected", "hypothetical") for name in MONEY_FIELDS)  # fmt: skip


@pytest.mark.scenario("AT-20.06")
@pytest.mark.req("V3-27.05")
async def test_on_the_running_platform_a_filled_order_is_actual_and_a_re_run_is_hypothetical(
    platform: Any, organisation: Any
) -> None:
    """A paper order is filled and reconciled, and a separate opportunity is only judged.
    Replaying each shows the order, its fill and the reconciliation as actual, and the
    re-run's figures as hypothetical, in the answer and in the downloaded report."""
    ws, who = organisation, organisation.manager
    order = await platform.call("submitOrder", who, json=await ws.order())
    await platform.deliver()
    [fill] = order["fills"]
    traded = order["intent"]["decision_id"]
    summary = await platform.call("getDecisionPassport", who, decision_id=traded)
    before = await platform.call("getDecisionTimeline", who, decision_id=traded)

    job = await platform.call(
        "createReplay", who, json={"decision_id": traded, "replay_type": "EVIDENCE"}
    )
    found = apart(job)
    actual = found["actual"]
    assert actual["available"] is True
    assert (actual["order_refs"], actual["fill_refs"]) == ([order["order_id"]], [fill["fill_id"]])
    assert actual["order_state"] == "FILLED"
    assert (actual["reconciliation_status"], actual["outcome_ref"]) == (
        "RECONCILED", summary["outcome_ref"],
    )  # fmt: skip
    # The order's price and fees are not repeated by the replay under any heading.
    assert fill["price"]["amount"] not in str(found)
    if not found["hypothetical"]["available"]:
        assert all(found["hypothetical"][name] is None for name in MONEY_FIELDS)

    report = await platform.call("downloadReplayReport", who, replay_id=job["replay_id"])
    assert report.headers["content-type"].startswith("text/csv")
    rows = report_rows(report.content)
    assert (rows[1]["order_refs"], rows[1]["fill_refs"]) == (order["order_id"], fill["fill_id"])
    assert (rows[1]["order_state"], rows[1]["reconciliation_status"]) == ("FILLED", "RECONCILED")
    assert (rows[0]["order_refs"], rows[2]["order_refs"], rows[2]["fill_refs"]) == ("", "", "")

    # The replay left the order's record exactly as it was.
    assert await platform.call("getDecisionTimeline", who, decision_id=traded) == before

    # An opportunity that was only judged: figures are expected and hypothetical, never actual.
    research = await platform.service("research", ws.tenant_id)
    judged = (await platform.call("submitOpportunity", research, json=await ws.opportunity()))[
        "candidate"
    ]
    job = await platform.call(
        "createReplay", who, json={"decision_id": judged["decision_id"], "replay_type": "EVIDENCE"}
    )
    found = apart(job)
    assert job["status"] == "MATCHED"
    assert found["hypothetical"]["available"] is True
    assert found["hypothetical"]["net_edge"] == found["expected"]["net_edge"] == judged["net_edge"]
    assert (found["actual"]["order_refs"], found["actual"]["fill_refs"]) == ([], [])
    rows = report_rows(
        (await platform.call("downloadReplayReport", who, replay_id=job["replay_id"])).content
    )
    assert rows[1]["net_edge"] == "" and rows[1]["statement"].startswith("No order")
    assert rows[2]["net_edge"] == rows[0]["net_edge"] != ""
