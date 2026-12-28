"""The opportunity score and what a candidate needs before it can be proposed
(Version 3.0 section 9, requirement V3-09.12).

The score takes the edge after every cost, under scenarios of the forecast, with confidence
and liquidity. It ranks candidates and never approves one: nothing is proposed because it
was the best of a poor lot, and a sale has to show the holding it sells from.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.voro import validator
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import (
    SCORE_STATEMENT,
    SCORE_VERSION,
    candidate_hash,
    evaluate,
    rank,
)
from aadhi_research.voro.policy import (
    DEFAULT_POLICY,
    POLICIES,
    POLICY_V1,
    POLICY_V2,
    SCHEDULED_POLICY,
)
from aadhi_research.voro.service import plain_reason
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import assume, given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.12"), pytest.mark.at("AT-13")]

NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
D = Decimal
DOWN = {"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 60}


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def decide(policy: Any = DEFAULT_POLICY, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "account_id": new_id("account"), "strategy_version": "momentum@3",
        "instrument_id": new_id("instrument"), "venue_id": "PAPER", "asset_class": "EQUITY",
        "side": "BUY", "quantity": "100", "currency": "INR",
        "quote": {"as_of": stamp(NOW - timedelta(seconds=1)), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
        "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
        "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE",
        "observation_time": stamp(NOW - timedelta(seconds=1)),
        "expiry_time": stamp(NOW + timedelta(minutes=5)), "mode": "PAPER",
    }  # fmt: skip
    for name, value in overrides.items():
        if name.startswith("quote_"):
            body["quote"][name[6:]] = value
        else:
            body[name] = value
    return evaluate(
        models.OpportunitySubmission.model_validate(body), tenant_id=new_id("tenant"),
        policy=policy, schedules=ScheduleBook(), now=NOW, candidate_id=new_id("candidate"),
        decision_id=new_id("decision"), trace_id="t",
    ).candidate  # fmt: skip


def score(candidate: dict[str, Any]) -> Decimal:
    return D(candidate["opportunity_score"]["score"])


def test_the_score_is_worked_out_from_every_cost_confidence_and_liquidity() -> None:
    candidate = decide()
    models.OpportunityCandidate.model_validate(candidate)
    scored = candidate["opportunity_score"]
    # Costs 410.91 in all. Conservative net edge 839.09 on 100000.00, confidence 0.70, and
    # the order takes 2% of the size quoted where 25% is the limit: 92% of the room is left.
    assert candidate["cost_breakdown"]["total"] == "410.91"
    assert scored["confidence"] == "0.70" and scored["liquidity_headroom"] == "0.92"
    assert scored["score"] == "0.0054037396"  # 0.0083909 x 0.70 x 0.92, rounded down
    assert scored["version"] == SCORE_VERSION and scored["statement"] == SCORE_STATEMENT
    # Three scenarios of the forecast, each after the same costs. None is a promise.
    assert [(s["name"], s["price"], s["net_edge"]["amount"]) for s in scored["scenarios"]] == [
        ("ADVERSE", "995", "-910.91"),
        ("EXPECTED", "1030", "2589.09"),
        ("FAVOURABLE", "1050", "4589.09"),
    ]
    assert scored["scenarios"][1]["net_edge"] == candidate["net_edge"]
    assert scored["scenarios"][0]["net_edge_rate"] == "-0.0091091000"
    assert "not a forecast of profit" in scored["statement"] and "not an approval" in scored["statement"]  # fmt: skip
    # The score is part of what is hashed, and the validator works it out again for itself.
    assert candidate["candidate_hash"] == candidate_hash(candidate)
    assert validator.attest(candidate, DEFAULT_POLICY, NOW)["result"] == "ATTESTED"
    for change in (
        {"score": "0.9"},
        {"liquidity_headroom": "1"},
        {"confidence": "0.99"},
        {"scenarios": scored["scenarios"][:2]},
    ):
        forged = candidate | {"opportunity_score": scored | change}
        forged["candidate_hash"] = candidate_hash(forged)
        assert validator.attest(forged, DEFAULT_POLICY, NOW)["result"] == "REJECTED", change
    unscored = {k: v for k, v in candidate.items() if k != "opportunity_score"}
    unscored["candidate_hash"] = candidate_hash(unscored)
    assert validator.attest(unscored, DEFAULT_POLICY, NOW)["result"] == "REJECTED"


def test_a_short_sale_is_scored_downwards_with_its_borrow_in_the_costs() -> None:
    borrow = {"kind": "BORROW", "rate": "0.0002", "interval_seconds": 86400}
    plain = decide(side="SELL", available_quantity="100", forecast_range=DOWN)
    short = decide(side="SELL", short_sale=True, financing=borrow, forecast_range=DOWN)
    names = [s["name"] for s in short["opportunity_score"]["scenarios"]]
    prices = [s["price"] for s in short["opportunity_score"]["scenarios"]]
    assert (names, prices) == (["ADVERSE", "EXPECTED", "FAVOURABLE"], ["1005", "970", "950"])
    assert short["cost_breakdown"]["funding"] == "20.00" and plain["cost_breakdown"]["funding"] == "0.00"  # fmt: skip
    assert score(short) < score(plain), "the borrow fee is in the score"


moves = st.decimals(min_value=D("5"), max_value=D("80"), places=2)
widths = st.decimals(min_value=D("0"), max_value=D("20"), places=2)
confidences = st.decimals(min_value=D("0.01"), max_value=D("1"), places=2)
quantities = st.decimals(min_value=D("1"), max_value=D("1200"), places=0)
spreads = st.decimals(min_value=D("0"), max_value=D("3"), places=2)


@given(moves, widths, widths, confidences, quantities, spreads, st.sampled_from(["BUY", "SELL"]))
@settings(max_examples=200, deadline=None)
def test_more_cost_less_confidence_or_less_liquidity_never_raises_the_score(
    move: Decimal, below: Decimal, above: Decimal, confidence: Decimal, quantity: Decimal,
    half_spread: Decimal, side: str,
) -> None:  # fmt: skip
    sign = 1 if side == "BUY" else -1
    expected = D(1000) + sign * move
    forecast = {"low": str(expected - below), "expected": str(expected), "high": str(expected + above), "horizon_seconds": 60}  # fmt: skip
    base: dict[str, Any] = {
        "side": side, "quantity": str(quantity), "confidence": str(confidence),
        "forecast_range": forecast, "available_quantity": str(quantity),
        "quote_bid": str(D(1000) - half_spread), "quote_ask": str(D(1000) + half_spread),
    }  # fmt: skip
    candidate = decide(**base)
    scored = candidate["opportunity_score"]
    figure = score(candidate)
    conservative = D(candidate["conservative_net_edge"]["amount"])
    notional = D(candidate["liquidity_snapshot"]["notional"])

    # The scenarios stand in order and the middle one is the net edge.
    adverse, middle, favourable = (D(s["net_edge"]["amount"]) for s in scored["scenarios"])
    assert adverse <= middle <= favourable and middle == D(candidate["net_edge"]["amount"])
    # Never better than the conservative edge it starts from, and never above zero without one.
    assert figure <= max(conservative / notional, D(0)) or conservative < 0
    assert (figure > 0) <= (conservative > 0)
    if conservative <= 0:
        assert figure * notional <= conservative, "a losing candidate is not scaled towards zero"
    assert 0 <= D(scored["liquidity_headroom"]) <= 1
    assert validator.attest(candidate, DEFAULT_POLICY, NOW)["result"] == "ATTESTED" or candidate["decision_code"] != "PROPOSED"  # fmt: skip

    # Dearer to trade: a wider spread.
    wider = decide(**base | {"quote_bid": str(D(1000) - half_spread - 1), "quote_ask": str(D(1000) + half_spread + 1)})  # fmt: skip
    assert D(wider["cost_breakdown"]["total"]) > D(candidate["cost_breakdown"]["total"])
    assert score(wider) <= figure
    # Less sure.
    assume(confidence > D("0.01"))
    unsure = decide(**base | {"confidence": str(confidence - D("0.01"))})
    assert score(unsure) <= figure
    # Less quoted to trade against.
    thin = decide(**base | {"quote_bid_size": "4800", "quote_ask_size": "4800"})
    assert score(thin) <= figure


def test_at_the_liquidity_limit_the_score_is_nothing_and_past_it_there_is_no_proposal() -> None:
    at_limit = decide(quantity="1250")
    assert at_limit["opportunity_score"]["liquidity_headroom"] == "0"
    assert score(at_limit) == 0 and at_limit["decision_code"] == "PROPOSED"
    beyond = decide(quantity="1251")
    assert (beyond["decision_code"], beyond["reason_codes"]) == ("NO_TRADE", ["RISK_LIMIT"])
    assert beyond["opportunity_score"]["liquidity_headroom"] == "0"


def test_no_trade_is_forced_the_best_of_a_poor_lot_is_still_declined() -> None:
    thin = {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 600}
    poor = [
        decide(forecast_range=thin),
        decide(forecast_range=thin | {"expected": "1004"}),
        decide(confidence="0.30"),
        decide(quote_ask_size="150"),
    ]
    assert [c["decision_code"] for c in poor] == ["NO_TRADE"] * 4
    assert all("OK" not in c["reason_codes"] for c in poor)
    # Every one of them is scored, so they can be compared; none is ranked or proposed.
    assert all("opportunity_score" in c for c in poor)
    assert rank(poor) == [] and rank([]) == []
    # With sound ones among them, only those are ranked, best score first.
    sound = [decide(), decide(confidence="0.90"), decide(quantity="1000")]
    ranked = rank([*poor, *sound])
    assert {c["candidate_id"] for c in ranked} == {c["candidate_id"] for c in sound}
    assert [score(c) for c in ranked] == sorted((score(c) for c in sound), reverse=True)
    assert ranked[0]["confidence"] == "0.90"


def test_without_an_input_there_is_no_score_and_nothing_is_made_up() -> None:
    for gap in ({"confidence": None}, {"forecast_range": None}, {"quote": None}, {"quote_bid_size": None}):  # fmt: skip
        candidate = decide(**gap)
        assert "opportunity_score" not in candidate and candidate["decision_code"] == "NO_TRADE"
        assert candidate["reason_codes"] == ["INCOMPLETE_EVIDENCE"] and candidate["absences"]
    # A scheduled strategy claims no edge, so it has no score either.
    scheduled = decide(SCHEDULED_POLICY, forecast_range=None, confidence=None)
    assert "opportunity_score" not in scheduled and scheduled["decision_code"] == "PROPOSED"


@pytest.mark.parametrize(
    ("overrides", "code", "reasons", "says"),
    [
        ({}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], "Missing: available_quantity."),
        ({"available_quantity": "99.999"}, "REJECTED", ["INELIGIBLE"], "the account holds less than the sale needs"),
        ({"available_quantity": "0"}, "REJECTED", ["INELIGIBLE"], "the account holds less than the sale needs"),
        ({"short_sale": True}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], "Missing: financing."),
    ],
)  # fmt: skip
def test_a_sale_needs_the_holding_it_sells_from(
    overrides: dict[str, Any], code: str, reasons: list[str], says: str
) -> None:
    candidate = decide(side="SELL", forecast_range=DOWN, **overrides)
    assert (candidate["decision_code"], candidate["reason_codes"]) == (code, reasons)
    assert says in plain_reason(candidate)
    # Recorded as a proposal anyway, the validator refuses it.
    forged = candidate | {"decision_code": "PROPOSED", "decision_reason": "OK", "reason_codes": ["OK"], "absences": []}  # fmt: skip
    forged["candidate_hash"] = candidate_hash(forged)
    assert validator.attest(forged, DEFAULT_POLICY, NOW)["result"] == "REJECTED"


def test_a_sale_from_a_holding_that_covers_it_is_proposed() -> None:
    covered = decide(side="SELL", forecast_range=DOWN, available_quantity="100")
    assert covered["decision_code"] == "PROPOSED" and covered["available_quantity"] == "100"
    assert validator.attest(covered, DEFAULT_POLICY, NOW)["result"] == "ATTESTED"
    with pytest.raises(ApiError):
        decide(short_sale=True)  # a purchase is not a short sale
    with pytest.raises(ApiError):
        decide(side="SELL", forecast_range=DOWN, available_quantity="-1")


def test_the_first_policy_is_kept_and_decides_as_it_did() -> None:
    assert (
        POLICIES["voro-policy@1"] is POLICY_V1
        and POLICIES["voro-policy@2"] is POLICY_V2
        and POLICIES["voro-policy@3"] is DEFAULT_POLICY
    )
    assert POLICY_V1.to_wire() == {
        "version": "voro-policy@1", "edge_required": True, "min_confidence": "0.55",
        "min_net_edge_rate": "0.0005", "uncertainty_weight": "0.5", "max_cost_rate": "0.005",
        "max_quote_age_seconds": 5, "max_participation": "0.25",
    }  # fmt: skip
    for name in ("min_confidence", "min_net_edge_rate", "uncertainty_weight", "max_participation"):
        assert getattr(DEFAULT_POLICY, name) == getattr(POLICY_V1, name), name
    old = decide(POLICY_V1)
    assert "opportunity_score" not in old and old["policy_version"] == "voro-policy@1"
