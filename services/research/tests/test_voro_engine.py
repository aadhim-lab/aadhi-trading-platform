"""VORO's arithmetic and verdicts, without the service around them.

Evidence for V3-09.22 (net edge is gross edge minus all costs, held to a conservative
threshold; abstain if cost or confidence is missing), V3-01.15 (VORO can abstain) and AT-13.
The cost and edge maths have property tests.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.voro import validator
from aadhi_research.voro.costs import (
    COMPONENTS,
    PAPER_SCHEDULE,
    PAPER_SCHEDULE_V1,
    CostInput,
    FeeSchedule,
    ScheduleBook,
    estimate_costs,
)
from aadhi_research.voro.engine import candidate_hash, evaluate, rank
from aadhi_research.voro.policy import DEFAULT_POLICY, SCHEDULED_POLICY, PolicyBook
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import assume, given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.22", "V3-01.15", "V3-09.14"), pytest.mark.at("AT-13")]

NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
TENANT = new_id("tenant")


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def submission(**overrides: Any) -> models.OpportunitySubmission:
    body: dict[str, Any] = {
        "account_id": new_id("account"),
        "strategy_version": "momentum@3",
        "instrument_id": new_id("instrument"),
        "venue_id": "PAPER",
        "asset_class": "EQUITY",
        "side": "BUY",
        "quantity": "100",
        "currency": "INR",
        "quote": {"as_of": stamp(NOW - timedelta(seconds=1)), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
        "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
        "confidence": "0.70", "settlement_currency": "INR",
        "eligibility_status": "ELIGIBLE",
        "observation_time": stamp(NOW - timedelta(seconds=1)),
        "expiry_time": stamp(NOW + timedelta(minutes=5)),
        "mode": "PAPER",
    }  # fmt: skip
    body.update(overrides)
    if body["side"] == "SELL" and "short_sale" not in body:
        # A sale is from a holding that covers it, unless a case says otherwise.
        body.setdefault("available_quantity", body["quantity"])
    return models.OpportunitySubmission.model_validate(body)


def run(
    sub: models.OpportunitySubmission, policy: Any = DEFAULT_POLICY, now: datetime = NOW
) -> dict[str, Any]:
    return evaluate(
        sub, tenant_id=TENANT, policy=policy, schedules=ScheduleBook(), now=now,
        candidate_id=new_id("candidate"), decision_id=new_id("decision"), trace_id="t",
    ).candidate  # fmt: skip


def order(**overrides: Any) -> CostInput:
    base: dict[str, Any] = {
        "side": "BUY", "quantity": Decimal(100), "multiplier": Decimal(1), "currency": "INR",
        "asset_class": "EQUITY", "bid": Decimal("999.50"), "ask": Decimal("1000.50"),
        "bid_size": Decimal(5000), "ask_size": Decimal(5000),
    }  # fmt: skip
    base.update(overrides)
    return CostInput(**base)


# -- the cost model -----------------------------------------------------------------------


def test_every_cost_component_is_worked_out_and_they_add_up() -> None:
    estimate = estimate_costs(order(), PAPER_SCHEDULE)
    amounts = {name: str(money.amount) for name, money in estimate.components.items()}
    # Notional 100 x 1000.00 = 100000.00; both the way in and the way out are costed.
    assert amounts == {
        "brokerage": "100.00",       # 5 bp x 2
        "exchange_fees": "20.00",    # 1 bp x 2
        "regulatory_fees": "2.00",   # 0.1 bp x 2
        "taxes": "121.96",           # 10 bp on the sale + 18% of the three fees
        "stamp_duty": "15.00",       # 1.5 bp on the purchase
        "spread": "100.00",          # half of 1.00 x 100 units, twice
        "slippage": "44.00",         # (2 bp + 10 bp x 100/5000) x 2
        "funding": "0.00",
        "fx": "0.00",
        # 5% of one more purchase: 50.00 spread + 22.00 slippage + 86.98 fees and taxes.
        "execution_failure": "7.95",
    }  # fmt: skip
    assert str(estimate.total.amount) == "410.91"
    wire = estimate.to_wire()
    models.CostBreakdown.model_validate(wire)
    assert wire["fee_schedule_version"] == "paper-assumed@2" and wire["total"] == "410.91"
    # The schedule the first records were priced with is still held, and reads as it did.
    first = estimate_costs(order(), PAPER_SCHEDULE_V1).to_wire()
    assert first["fee_schedule_version"] == "paper-assumed@1" and first["total"] == "402.96"
    assert "execution_failure" not in first
    assert (
        estimate.reference().startswith("cost_")
        and estimate.reference() == estimate_costs(order(), PAPER_SCHEDULE).reference()
    )


def test_spread_is_never_counted_inside_slippage() -> None:
    tight = estimate_costs(order(bid=Decimal("1000"), ask=Decimal("1000")), PAPER_SCHEDULE)
    wide = estimate_costs(order(bid=Decimal("990"), ask=Decimal("1010")), PAPER_SCHEDULE)
    assert tight.components["spread"].amount == 0
    assert wide.components["spread"].amount == Decimal("2000.00")
    assert tight.components["slippage"] == wide.components["slippage"], "same mid, same size"


def test_a_bigger_share_of_the_book_slips_more() -> None:
    small = estimate_costs(order(quantity=Decimal(10)), PAPER_SCHEDULE)
    large = estimate_costs(order(quantity=Decimal(4000)), PAPER_SCHEDULE)
    assert large.components["slippage"].amount / 4000 > small.components["slippage"].amount / 10


def test_brokerage_respects_its_floor_and_cap() -> None:
    capped = FeeSchedule(**{**{f: getattr(PAPER_SCHEDULE, f) for f in PAPER_SCHEDULE.__dataclass_fields__}, "brokerage_min": Decimal(5), "brokerage_cap": Decimal(20)})  # fmt: skip
    assert estimate_costs(order(), capped).components["brokerage"].amount == Decimal("40.00")
    tiny = estimate_costs(order(quantity=Decimal("0.01")), capped)
    assert tiny.components["brokerage"].amount == Decimal("10.00")
    with pytest.raises(ValueError, match="non-negative"):
        FeeSchedule(**{**{f: getattr(PAPER_SCHEDULE, f) for f in PAPER_SCHEDULE.__dataclass_fields__}, "brokerage_rate": Decimal("-0.1")})  # fmt: skip


def test_one_way_costs_are_less_than_a_round_trip() -> None:
    one_way = estimate_costs(order(round_trip=False, bid_size=None), PAPER_SCHEDULE)
    assert one_way.available and one_way.total < estimate_costs(order(), PAPER_SCHEDULE).total
    assert one_way.components["taxes"].amount == Decimal("10.98"), "a purchase pays no sale tax"


def test_funding_is_a_cost_for_the_side_that_pays_and_never_income() -> None:
    perp = {"asset_class": "CRYPTO_DERIVATIVE", "currency": "USDT", "horizon_seconds": 9 * 3600, "funding_interval_seconds": 8 * 3600}  # fmt: skip
    long_pays = estimate_costs(order(**perp, funding_rate=Decimal("0.0001")), PAPER_SCHEDULE)
    assert long_pays.components["funding"].amount == Decimal("20.000000"), "two intervals begun"
    short_receives = estimate_costs(
        order(**perp, side="SELL", funding_rate=Decimal("0.0001")), PAPER_SCHEDULE
    )
    assert short_receives.components["funding"].amount == 0
    short_pays = estimate_costs(
        order(**perp, side="SELL", funding_rate=Decimal("-0.0001")), PAPER_SCHEDULE
    )
    assert short_pays.components["funding"].amount == Decimal("20.000000")


@pytest.mark.parametrize(
    ("overrides", "missing"),
    [
        ({"bid": None}, ("quote.bid",)),
        ({"ask": None, "ask_size": None}, ("quote.ask", "quote.ask_size")),
        ({"bid_size": None}, ("quote.bid_size",)),
        ({"ask_size": Decimal(0)}, ("quote.ask_size",)),
        ({"bid": Decimal("1001")}, ("quote",)),
        ({"asset_class": "CRYPTO_DERIVATIVE"}, ("funding_rate", "funding_interval_seconds", "forecast_range.horizon_seconds")),
    ],
)  # fmt: skip
def test_a_missing_input_is_named_and_never_filled_in(
    overrides: dict[str, Any], missing: tuple[str, ...]
) -> None:
    estimate = estimate_costs(order(**overrides), PAPER_SCHEDULE)
    assert not estimate.available and estimate.missing == missing and estimate.components == {}
    with pytest.raises(ValueError, match="no total"):
        _ = estimate.total


def test_a_venue_without_a_fee_schedule_has_no_estimate() -> None:
    assert ScheduleBook().for_venue("LSE") is None
    assert estimate_costs(order(), None).missing == ("fee_schedule",)


prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("100000"), places=2)
quantities = st.decimals(min_value=Decimal("0.001"), max_value=Decimal("100000"), places=3)
small_quantities = st.decimals(min_value=Decimal("0.001"), max_value=Decimal("1250"), places=3)
sizes = st.decimals(min_value=Decimal("0.001"), max_value=Decimal("1000000"), places=3)


@given(
    prices,
    prices,
    quantities,
    sizes,
    sizes,
    st.sampled_from(["BUY", "SELL"]),
    st.sampled_from(["INR", "USD", "USDT", "JPY"]),
)
@settings(max_examples=200, deadline=None)
def test_costs_are_exact_non_negative_and_never_below_the_spread(
    a: Decimal,
    b: Decimal,
    quantity: Decimal,
    bid_size: Decimal,
    ask_size: Decimal,
    side: str,
    currency: str,
) -> None:
    bid, ask = min(a, b), max(a, b)
    estimate = estimate_costs(
        order(
            bid=bid,
            ask=ask,
            quantity=quantity,
            bid_size=bid_size,
            ask_size=ask_size,
            side=side,
            currency=currency,
        ),
        PAPER_SCHEDULE,
    )
    assert set(estimate.components) == {*COMPONENTS, "execution_failure"}
    assert all(
        isinstance(m.amount, Decimal) and m.amount >= 0 for m in estimate.components.values()
    )
    assert estimate.total.amount == sum(m.amount for m in estimate.components.values())
    assert estimate.total.amount >= (ask - bid) * quantity
    assert estimate.components["spread"].amount >= (ask - bid) * quantity


@given(prices, quantities, quantities, sizes)
@settings(max_examples=100, deadline=None)
def test_a_larger_order_never_costs_less(
    price: Decimal, q1: Decimal, q2: Decimal, size: Decimal
) -> None:
    small, large = sorted([q1, q2])
    spread = {"bid": price, "ask": price + Decimal("0.05"), "bid_size": size, "ask_size": size}
    assert (
        estimate_costs(order(quantity=small, **spread), PAPER_SCHEDULE).total
        <= estimate_costs(order(quantity=large, **spread), PAPER_SCHEDULE).total
    )


# -- the verdict --------------------------------------------------------------------------


def test_enough_edge_after_costs_is_proposed_and_never_approved() -> None:
    candidate = run(submission())
    models.OpportunityCandidate.model_validate(candidate)
    assert candidate["decision_code"] == "PROPOSED" and candidate["reason_codes"] == ["OK"]
    # Mid 1000.00, expected 1030: gross 3000.00; costs 410.91; haircut half of (1030-995) x 100.
    assert candidate["gross_edge"] == {"amount": "3000.00", "currency": "INR"}
    assert candidate["cost_breakdown"]["total"] == "410.91"
    assert candidate["net_edge"]["amount"] == "2589.09"
    assert candidate["conservative_net_edge"]["amount"] == "839.09"
    assert candidate["threshold"]["amount"] == "50.00"
    assert candidate["scenario_losses"] == [{"amount": "910.91", "currency": "INR"}]
    assert candidate["reference_price"] == "1000.00" and candidate["absences"] == []
    assert candidate["simulated"] is True and candidate["mode"] == "PAPER"
    assert candidate["candidate_hash"] == candidate_hash(candidate)


def test_a_short_candidate_measures_its_edge_downwards() -> None:
    candidate = run(
        submission(
            side="SELL",
            forecast_range={"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 60},
        )
    )
    assert candidate["gross_edge"]["amount"] == "3000.00"
    # The costs of the purchase, with the allowance for sending a sale again: 5% of
    # 50.00 spread + 22.00 slippage + 171.98 fees and taxes.
    assert candidate["cost_breakdown"]["execution_failure"] == "12.20"
    assert Decimal(candidate["conservative_net_edge"]["amount"]) == Decimal("3000.00") - Decimal(
        "415.16"
    ) - Decimal("1750.00")


@pytest.mark.parametrize(
    ("overrides", "code", "reasons", "absent"),
    [
        ({"forecast_range": {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 60}}, "NO_TRADE", ["COST_EXCEEDS_EDGE"], []),
        ({"forecast_range": {"low": "900", "expected": "1030", "high": "1100", "horizon_seconds": 60}}, "NO_TRADE", ["LOW_CONFIDENCE"], []),
        ({"confidence": "0.40"}, "NO_TRADE", ["LOW_CONFIDENCE"], []),
        ({"confidence": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], ["confidence"]),
        ({"forecast_range": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], ["forecast_range"]),
        ({"quote": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], ["quote"]),
        ({"venue_id": "LSE"}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], ["fee_schedule"]),
        ({"eligibility_status": None}, "NO_TRADE", ["INCOMPLETE_EVIDENCE"], ["eligibility_status"]),
        ({"eligibility_status": "INELIGIBLE"}, "REJECTED", ["INELIGIBLE"], []),
        ({"expiry_time": stamp(NOW)}, "EXPIRED", ["EXPIRED"], []),
    ],
)  # fmt: skip
def test_voro_abstains_and_says_why(
    overrides: dict[str, Any], code: str, reasons: list[str], absent: list[str]
) -> None:
    candidate = run(submission(**overrides))
    assert (candidate["decision_code"], candidate["reason_codes"]) == (code, reasons)
    assert candidate["decision_reason"] == reasons[0]
    assert [a["field"] for a in candidate["absences"]] == absent
    assert all(a["reason"] == "NOT_PROVIDED" for a in candidate["absences"])


def test_an_order_too_large_for_the_book_is_not_proposed() -> None:
    thin = {
        "as_of": stamp(NOW),
        "bid": "999.50",
        "ask": "1000.50",
        "bid_size": "5000",
        "ask_size": "300",
    }
    candidate = run(submission(quote=thin))
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["RISK_LIMIT"])
    assert candidate["liquidity_snapshot"]["participation"] == "0.333334"
    at_the_limit = {**thin, "ask_size": "400"}
    assert run(submission(quote=at_the_limit))["decision_code"] == "PROPOSED"
    forced = run(submission(quote=at_the_limit))
    forced["quote"]["ask_size"] = "300"
    forced["candidate_hash"] = candidate_hash(forced)
    assert validator.attest(forced, DEFAULT_POLICY, NOW)["reason_codes"] == ["RISK_LIMIT"]


def test_missing_book_size_means_no_cost_and_no_trade() -> None:
    quote = {"as_of": stamp(NOW), "bid": "999.50", "ask": "1000.50", "bid_size": "5000"}
    candidate = run(submission(quote=quote))
    assert candidate["decision_code"] == "NO_TRADE" and candidate["reason_codes"] == [
        "INCOMPLETE_EVIDENCE"
    ]
    assert candidate["absences"] == [{"field": "quote.ask_size", "reason": "NOT_PROVIDED"}]
    assert candidate["cost_breakdown"] is None and candidate["net_edge"] is None
    assert candidate["gross_edge"] is None and candidate["conservative_net_edge"] is None


@pytest.mark.parametrize(
    "age", [timedelta(seconds=6), timedelta(minutes=10), -timedelta(seconds=30)]
)
def test_a_stale_or_future_quote_is_never_traded_on(age: timedelta) -> None:
    quote = {
        "as_of": stamp(NOW - age),
        "bid": "999.50",
        "ask": "1000.50",
        "bid_size": "5000",
        "ask_size": "5000",
    }
    candidate = run(submission(quote=quote))
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["STALE_DATA"])
    assert candidate["liquidity_snapshot"]["stale"] is True


def test_several_problems_are_all_reported() -> None:
    quote = {"as_of": stamp(NOW - timedelta(minutes=1)), "bid": "999.50", "ask": "1000.50"}
    candidate = run(submission(quote=quote, confidence=None))
    assert candidate["reason_codes"] == ["STALE_DATA", "INCOMPLETE_EVIDENCE"]
    assert [a["field"] for a in candidate["absences"]] == [
        "quote.ask_size",
        "quote.bid_size",
        "confidence",
    ]


def test_a_scheduled_strategy_is_held_to_a_cost_budget_instead_of_an_edge() -> None:
    book = PolicyBook(by_strategy={"dca@1": SCHEDULED_POLICY})
    assert book.for_strategy("unknown@9") is DEFAULT_POLICY, "strict unless named"
    plain = submission(strategy_version="dca@1", forecast_range=None, confidence=None)
    candidate = run(plain, book.for_strategy("dca@1"))
    assert candidate["decision_code"] == "PROPOSED" and candidate["gross_edge"] is None
    wide = {
        "as_of": stamp(NOW),
        "bid": "990",
        "ask": "1010",
        "bid_size": "5000",
        "ask_size": "5000",
    }
    costly = run(
        submission(strategy_version="dca@1", forecast_range=None, confidence=None, quote=wide),
        SCHEDULED_POLICY,
    )
    assert (costly["decision_code"], costly["reason_codes"]) == ("NO_TRADE", ["COST_EXCEEDS_EDGE"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"mode": "ASSISTED"}, {"mode": "AUTONOMOUS"},
    ],
)  # fmt: skip
def test_a_live_mode_is_refused_outright(overrides: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as refused:
        run(submission(**overrides))
    assert refused.value.code is models.ErrorCode.LIVE_TRADING_DISABLED


@pytest.mark.parametrize(
    "overrides",
    [
        {"quantity": "0"}, {"quantity": "-5"}, {"confidence": "1.2"}, {"contract_multiplier": "0"},
        {"forecast_range": {"low": "1040", "expected": "1030", "high": "1050", "horizon_seconds": 60}},
        {"forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 0}},
        {"expiry_time": stamp(NOW - timedelta(minutes=5))},
        {"observation_time": stamp(NOW + timedelta(minutes=1))},
    ],
)  # fmt: skip
def test_a_malformed_candidate_is_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as refused:
        run(submission(**overrides))
    assert refused.value.status == 422


def test_money_as_a_float_cannot_enter() -> None:
    with pytest.raises(ValueError, match="floating point"):
        submission(quantity=100.5)


def test_the_same_inputs_always_give_the_same_decision() -> None:
    sub = submission()
    ids = {"candidate_id": new_id("candidate"), "decision_id": new_id("decision"), "trace_id": "t"}
    first = evaluate(
        sub, tenant_id=TENANT, policy=DEFAULT_POLICY, schedules=ScheduleBook(), now=NOW, **ids
    ).candidate
    second = evaluate(
        sub, tenant_id=TENANT, policy=DEFAULT_POLICY, schedules=ScheduleBook(), now=NOW, **ids
    ).candidate
    assert first == second and first["candidate_hash"] == second["candidate_hash"]
    changed = evaluate(submission(account_id=sub.account_id, instrument_id=sub.instrument_id, quantity="101"), tenant_id=TENANT, policy=DEFAULT_POLICY, schedules=ScheduleBook(), now=NOW, **ids).candidate  # fmt: skip
    assert changed["candidate_hash"] != first["candidate_hash"]


def test_proposals_are_ranked_by_conservative_edge_per_unit_of_notional() -> None:
    strong = run(
        submission(
            forecast_range={
                "low": "1020",
                "expected": "1040",
                "high": "1050",
                "horizon_seconds": 60,
            }
        )
    )
    weak = run(submission())
    big_but_thin = run(
        submission(
            quantity="1000",
            forecast_range={
                "low": "1008",
                "expected": "1012",
                "high": "1015",
                "horizon_seconds": 60,
            },
        )
    )
    declined = run(submission(confidence="0.1"))
    ranked = rank([weak, declined, big_but_thin, strong])
    assert [c["candidate_id"] for c in ranked] == [
        strong["candidate_id"],
        weak["candidate_id"],
        big_but_thin["candidate_id"],
    ]


expected_moves = st.decimals(min_value=Decimal("-200"), max_value=Decimal("200"), places=2)
widths = st.decimals(min_value=Decimal("0"), max_value=Decimal("200"), places=2)
confidences = st.decimals(min_value=Decimal("0"), max_value=Decimal("1"), places=2)


@given(
    expected_moves, widths, widths, confidences, small_quantities, st.sampled_from(["BUY", "SELL"])
)
@settings(max_examples=300, deadline=None)
def test_the_edge_arithmetic_always_holds_and_a_proposal_always_clears_the_bar(
    move: Decimal, below: Decimal, above: Decimal, confidence: Decimal, quantity: Decimal, side: str
) -> None:
    expected = Decimal("1000") + move
    assume(expected - below > 0)
    forecast = {
        "low": str(expected - below),
        "expected": str(expected),
        "high": str(expected + above),
        "horizon_seconds": 60,
    }
    candidate = run(
        submission(
            side=side, quantity=str(quantity), confidence=str(confidence), forecast_range=forecast
        )
    )
    gross, net = (
        Decimal(candidate["gross_edge"]["amount"]),
        Decimal(candidate["net_edge"]["amount"]),
    )
    conservative, total = (
        Decimal(candidate["conservative_net_edge"]["amount"]),
        Decimal(candidate["cost_breakdown"]["total"]),
    )
    threshold = Decimal(candidate["threshold"]["amount"])
    direction = 1 if side == "BUY" else -1
    assert net == gross - total, "net edge is gross edge minus every cost"
    assert gross <= (expected - 1000) * direction * quantity, "rounding never flatters the edge"
    assert conservative <= net and threshold >= 0
    if candidate["decision_code"] == "PROPOSED":
        assert (
            conservative >= threshold
            and confidence >= DEFAULT_POLICY.min_confidence
            and gross > total
        )
        assert validator.attest(candidate, DEFAULT_POLICY, NOW)["result"] == "ATTESTED"
    else:
        assert candidate["decision_code"] == "NO_TRADE" and "OK" not in candidate["reason_codes"]
        assert conservative < threshold or confidence < DEFAULT_POLICY.min_confidence


# -- the independent validator ------------------------------------------------------------


def test_the_validator_attests_sound_records_whatever_the_verdict() -> None:
    for sub in [
        submission(),
        submission(confidence="0.1"),
        submission(quote=None),
        submission(eligibility_status="INELIGIBLE"),
    ]:
        candidate = run(sub)
        attestation = validator.attest(candidate, DEFAULT_POLICY, NOW)
        models.ValidationAttestation.model_validate(attestation)
        assert (attestation["result"], attestation["reason_codes"]) == ("ATTESTED", ["OK"])
        assert attestation["candidate_hash"] == candidate["candidate_hash"]
        assert attestation["expires_at"] == stamp(NOW + timedelta(seconds=60))


def tampered(change: Any, rehash: bool = True) -> dict[str, Any]:
    candidate = run(submission())
    change(candidate)
    if rehash:
        candidate["candidate_hash"] = candidate_hash(candidate)
    return candidate


@pytest.mark.parametrize(
    ("change", "rehash", "finding"),
    [
        (lambda c: c["net_edge"].update(amount="9999.00"), False, "INCOMPLETE_EVIDENCE"),
        (lambda c: c["net_edge"].update(amount="9999.00"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c["gross_edge"].update(amount="5000.00"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c["cost_breakdown"].update(total="1.00"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c["cost_breakdown"].update(slippage="-44.00", total="314.96"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c["conservative_net_edge"].update(amount="2600.00"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c.update(reference_price="990.00"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c.update(confidence="0.20"), True, "LOW_CONFIDENCE"),
        (lambda c: c.update(eligibility_status="UNKNOWN"), True, "INELIGIBLE"),
        (lambda c: c.update(mode="AUTONOMOUS"), True, "LIVE_TRADING_DISABLED"),
        (lambda c: c.update(simulated=False), True, "LIVE_TRADING_DISABLED"),
        (lambda c: c.update(policy_version="voro-policy@0"), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c.update(reason_codes=["OK", "STALE_DATA"]), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c.update(quote=None), True, "INCOMPLETE_EVIDENCE"),
        (lambda c: c.pop("expiry_time") and None, True, "INCOMPLETE_EVIDENCE"),
    ],
)  # fmt: skip
def test_the_validator_rejects_a_record_that_does_not_add_up(
    change: Any, rehash: bool, finding: str
) -> None:
    candidate = tampered(change, rehash)
    if "expiry_time" not in candidate:
        candidate["expiry_time"] = stamp(NOW + timedelta(minutes=5))
        candidate["quantity"] = "not a number"
    attestation = validator.attest(candidate, DEFAULT_POLICY, NOW)
    assert attestation["result"] == "REJECTED" and finding in attestation["reason_codes"]


def test_the_validator_will_not_attest_a_proposal_on_spent_evidence() -> None:
    candidate = run(submission())
    late = validator.attest(candidate, DEFAULT_POLICY, NOW + timedelta(seconds=10))
    assert (late["result"], late["reason_codes"]) == ("REJECTED", ["STALE_DATA"])
    expired = validator.attest(candidate, DEFAULT_POLICY, NOW + timedelta(minutes=6))
    assert expired["result"] == "REJECTED" and expired["reason_codes"] == ["EXPIRED", "STALE_DATA"]
    thin = run(submission())
    stricter = DEFAULT_POLICY.__class__(**{**{f: getattr(DEFAULT_POLICY, f) for f in DEFAULT_POLICY.__dataclass_fields__}, "min_net_edge_rate": Decimal("0.01")})  # fmt: skip
    assert thin["decision_code"] == "PROPOSED"
    assert validator.attest(thin, stricter, NOW)["reason_codes"] == ["COST_EXCEEDS_EDGE"]


def test_the_validator_shares_no_code_with_the_engine() -> None:
    import inspect

    imports = [
        line
        for line in inspect.getsource(validator).splitlines()
        if line.startswith(("import ", "from "))
    ]
    assert not any("engine" in line or "costs" in line for line in imports)
