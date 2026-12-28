"""AT-20.07, counterfactual replay: what an alternative would have decided and expected, from
what was known at the time.

The decisions are made and signed by VORO and the Passport service. The figures are checked
against a second decision that VORO itself makes at the same moment with the alternative
inputs: an alternative is right if it equals the decision that would have been recorded.
"""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_replay.counterfactual import LIMITS
from aadhi_replay.engine import replay_decision
from aadhi_replay.ports import InMemoryReplayStore
from aadhi_replay.results import COUNTERFACTUAL_LABEL
from aadhi_replay.service import ReplayService
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from .._replay_bench import TENANT, Bench, principal

pytestmark = [
    pytest.mark.at("AT-20"),
    pytest.mark.req("V3-27.12"),
    pytest.mark.scenario("AT-20.07"),
]
CHANGED: dict[str, Any] = {"kind": "CHANGED_INPUTS"}
FIGURES = ("gross_edge", "net_edge", "conservative_net_edge")
ZERO = {"amount": "0", "currency": "INR"}


@pytest.fixture
def bench() -> Bench:
    return Bench()


def amount(money: dict[str, str]) -> Decimal:
    return Decimal(money["amount"])


async def test_a_changed_input_gives_what_the_same_rules_would_have_decided(bench: Bench) -> None:
    recorded = await bench.decide()
    halved = {"low": "995", "expected": "1015.00", "high": "1050", "horizon_seconds": 3600}
    cases: list[tuple[dict[str, Any], dict[str, Any], str]] = [
        ({"quantity": "40"}, {"quantity": "40"}, "PROPOSED"),
        ({"quantity": "2000"}, {"quantity": "2000"}, "NO_TRADE"),  # too much of the shown size
        ({"side": "SELL"}, {"side": "SELL"}, "NO_TRADE"),
        ({"confidence": "0.40"}, {"confidence": "0.40"}, "NO_TRADE"),
        ({"expected_move_share": "0.5"}, {"forecast_range": halved}, "PROPOSED"),
    ]
    for alternative, same_as, code in cases:
        would_be = await bench.decide(**same_as)
        job = await bench.alternative(recorded["decision_id"], {**CHANGED, **alternative})
        found, worked_out = job["counterfactual"], job["results"]["hypothetical"]
        assert job["status"] == "MATCHED", (alternative, job["detail"])
        assert would_be["decision_code"] == code == job["replayed_decision_code"], alternative
        assert job["original_decision_code"] == "PROPOSED"
        assert found["decision_changed"] is (code != "PROPOSED")
        assert found["reason_codes"] == would_be["reason_codes"]
        for name in FIGURES:
            assert worked_out[name] == would_be[name], (alternative, name)
        assert found["estimated_cost"]["amount"] == would_be["cost_breakdown"]["total"]
        expected = would_be["net_edge"] if code == "PROPOSED" else ZERO
        assert amount(job["hypothetical_outcome"]) == amount(expected)
        assert amount(found["net_edge_low"]) <= amount(worked_out["net_edge"])
        assert amount(found["net_edge_high"]) >= amount(worked_out["net_edge"])
        # The same rules, costs and moment as the record names.
        assert found["policy_version"] == recorded["policy_version"]
        assert found["fee_schedule_version"] == recorded["assumptions_id"]
        assert found["as_of"] == (await bench.events(recorded["decision_id"]))[0]["event_time"]


async def test_doing_nothing_is_a_baseline_of_exactly_zero(bench: Bench) -> None:
    recorded = await bench.decide()
    job = await bench.alternative(recorded["decision_id"], {"kind": "NO_TRADE"})
    found = job["counterfactual"]
    assert (job["status"], job["replayed_decision_code"]) == ("MATCHED", "NO_TRADE")
    assert found["decision_changed"] is True
    assert found["fill_estimate"]["state"] == "NOT_NEEDED"
    figures = [job["hypothetical_outcome"], found["estimated_cost"], found["net_edge_low"]]
    assert all(amount(figure) == 0 for figure in figures)
    # What the record expected stays what it was, in its own place.
    assert job["results"]["expected"]["net_edge"] == recorded["net_edge"]

    declined = await bench.decide(confidence="0.30")
    same = await bench.alternative(declined["decision_id"], {"kind": "NO_TRADE"})
    assert same["counterfactual"]["decision_changed"] is False


async def test_the_size_that_could_be_filled_is_only_what_the_record_shows(bench: Bench) -> None:
    recorded = await bench.decide()
    fills = {}
    for quantity in ("1000", "8000"):
        job = await bench.alternative(recorded["decision_id"], {**CHANGED, "quantity": quantity})
        fill = job["counterfactual"]["fill_estimate"]
        fills[quantity] = (fill["state"], fill["fillable_quantity"], fill["share_of_shown_size"])
    assert fills["1000"][:2] == ("FULL", "1000") and Decimal(fills["1000"][2]) == Decimal("0.2")
    assert fills["8000"][:2] == ("PARTIAL", "5000") and Decimal(fills["8000"][2]) == Decimal("1.6")


async def test_nothing_that_became_known_later_can_be_put_in(bench: Bench) -> None:
    recorded = await bench.decide()
    before = await bench.alternative(recorded["decision_id"], {**CHANGED, "quantity": "40"})
    # Prices, sizes, costs, rules and a better forecast have no place in the request.
    for hindsight in (
        "quote",
        "forecast_range",
        "price",
        "policy_version",
        "fee_schedule",
        "as_of",
    ):
        with pytest.raises(ValueError, match=hindsight):
            models.ReplayAlternative.model_validate({**CHANGED, hindsight: "1100"})
    # Nor can more trust be put in the forecast than there was.
    for more in ({"confidence": "0.95"}, {"expected_move_share": "1.5"}):
        with pytest.raises(ApiError) as refused:
            await bench.alternative(recorded["decision_id"], {**CHANGED, **more})
        assert refused.value.status == 422
    # A day of other prices and decisions later, the answer is the same.
    bench.now += timedelta(days=1)
    later = {"as_of": bench.now.isoformat(), "bid": "1200", "ask": "1201", "bid_size": "9", "ask_size": "9"}  # fmt: skip
    await bench.decide(instrument_id=recorded["instrument_ids"][0], quote=later)
    after = await bench.alternative(recorded["decision_id"], {**CHANGED, "quantity": "40"})
    for name in ("counterfactual", "results", "hypothetical_outcome", "input_manifest_hash"):
        assert after[name] == before[name], name


async def test_a_record_that_does_not_hold_has_no_alternative(bench: Bench) -> None:
    doctored = bench.hand_made(net_edge={"amount": "9999.00", "currency": "INR"})
    unknown_rules = bench.hand_made(policy_version="voro-policy@0")
    for candidate in (doctored, unknown_rules):
        await bench.append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
    no_quote = await bench.decide(quote=None)
    no_forecast = await bench.decide(forecast_range=None)
    cases = [
        (doctored, {"quantity": "40"}, "UNVERIFIABLE", "the record itself does not hold"),
        (unknown_rules, {"quantity": "40"}, "UNVERIFIABLE", "is not known"),
        (no_quote, {"quantity": "40"}, "NOT_PROVIDED", "quote"),
        (no_forecast, {"expected_move_share": "0.5"}, "NOT_PROVIDED", "no forecast"),
    ]
    for candidate, change, reason, words in cases:
        job = await bench.alternative(candidate["decision_id"], {**CHANGED, **change})
        assert (job["status"], job["unverifiable_reason"]) == ("UNVERIFIABLE", reason)
        assert words in job["detail"]
        found, worked_out = job["counterfactual"], job["results"]["hypothetical"]
        assert job["hypothetical_outcome"] is None and found["decision_changed"] is None
        assert (found["estimated_cost"], found["net_edge_low"]) == (None, None)
        assert worked_out["available"] is False
        assert all(worked_out[name] is None for name in FIGURES)

    class Altered:
        async def verified_events(self, tenant_id: str, decision_id: str, request_key: str) -> Any:
            return await bench.events(decision_id), {"valid": False, "status": "TAMPERED"}

    bench.replays = ReplayService(InMemoryReplayStore(), Altered())
    sound = await bench.decide()
    job = await bench.alternative(sound["decision_id"], {"kind": "NO_TRADE"})
    assert (job["status"], job["hypothetical_outcome"]) == ("UNVERIFIABLE", None)
    assert "TAMPERED" in job["detail"]


async def test_an_alternative_is_labelled_and_changes_nothing(bench: Bench) -> None:
    recorded = await bench.decide()
    chain = await bench.events(recorded["decision_id"])
    bench.requests.clear()
    job = await bench.alternative(recorded["decision_id"], {**CHANGED, "quantity": "40"})
    # It asked only the Passport service, and only to read and verify.
    decision = recorded["decision_id"]
    assert [r for r in bench.requests if not r.startswith("GET ")] == [
        f"POST /v1/decisions/{decision}/exports",
        "POST /v1/passport/verify",
    ]
    assert await bench.events(decision) == chain, "nothing is added to the decision"

    found, lanes = job["counterfactual"], job["results"]
    assert job["outcome_kind"] == "HYPOTHETICAL"
    assert found["label"] == lanes["hypothetical"]["label"] == COUNTERFACTUAL_LABEL
    assert lanes["hypothetical"]["basis"] == "COUNTERFACTUAL"
    assert "did not happen" in lanes["hypothetical"]["statement"]
    assert found["limits"] == list(LIMITS) and found["simulated"] is True
    assert lanes["expected"]["net_edge"] == recorded["net_edge"]
    assert lanes["actual"]["order_refs"] == []
    (announced,) = await bench.store.outbox(TENANT)
    told = announced["payload"]["counterfactual"]
    assert models.ReplayCounterfactual.model_validate(told).to_wire() == (
        models.ReplayCounterfactual.model_validate(found).to_wire()
    )
    content, _ = await bench.replays.report(principal(), job["replay_id"])
    row = list(csv.DictReader(io.StringIO(content.decode())))[2]
    assert (row["basis"], row["label"]) == ("COUNTERFACTUAL", COUNTERFACTUAL_LABEL)


async def test_an_alternative_is_named_by_its_content(bench: Bench) -> None:
    decision = (await bench.decide())["decision_id"]
    given = {**CHANGED, "quantity": "40"}
    job = await bench.alternative(decision, {**CHANGED, "quantity": "40.0"})
    name = job["counterfactual"]["alternative_artifact_hash"]
    assert name == sha256_hex(given), "equal numbers are one alternative"
    again = await bench.alternative(decision, given, alternative_artifact_hash=name)
    assert again["input_manifest_hash"] == job["input_manifest_hash"]
    refused: list[tuple[dict[str, Any], dict[str, Any], str]] = [
        ({**given, "quantity": "41"}, {"alternative_artifact_hash": name}, "is not that of"),
        ({**given, "quantity": "100"}, {}, "same as what was recorded"),
        ({**given, "quantity": "0"}, {}, "more than zero"),
        (CHANGED, {}, "at least one input"),
        ({"kind": "NO_TRADE", "quantity": "1"}, {}, "takes no other field"),
        (given, {"replay_type": "EVIDENCE"}, "takes no alternative"),
    ]
    for alternative, extra, words in refused:
        with pytest.raises(ApiError, match=words) as caught:
            await bench.alternative(decision, alternative, **extra)
        assert caught.value.status == 422


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    quantity=st.decimals("0.01", "1250", places=2),
    share=st.decimals("0", "1", places=3),
    side=st.sampled_from(["BUY", "SELL"]),
)
async def test_less_trust_never_makes_a_trade_look_better(
    bench: Bench, quantity: Decimal, share: Decimal, side: str
) -> None:
    recorded = await bench.decide()
    evidence = replay_decision(await bench.events(recorded["decision_id"]))
    assert evidence.status == "MATCHED"
    base = {**CHANGED, "quantity": str(quantity), "side": side, "confidence": "0.69"}
    full = await bench.alternative(recorded["decision_id"], base)
    less = await bench.alternative(
        recorded["decision_id"], {**base, "expected_move_share": str(share)}
    )
    size = [abs(amount(j["results"]["hypothetical"]["gross_edge"])) for j in (full, less)]
    assert size[1] <= size[0] + Decimal("0.01"), "a part of the move is never more than all of it"
    assert amount(less["hypothetical_outcome"]) >= 0, "the rules never trade on an expected loss"
    if side == "BUY":
        edges = [amount(j["results"]["hypothetical"]["net_edge"]) for j in (full, less)]
        assert edges[1] <= edges[0]
