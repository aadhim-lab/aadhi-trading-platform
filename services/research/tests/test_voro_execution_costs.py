"""The execution-cost model, part by part (Version 3.0 section 9.1, requirement V3-09.17).

Round-trip fees, spread, slippage with market impact, carry, borrow and funding, currency
conversion and the cost of an order that has to be sent again; against the liquidity
actually quoted and the sizes the venue takes; with the spread counted once. A cost that
does not arise for a trade says so with its reason. The arithmetic has property tests.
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
    SCHEDULES,
    CostInput,
    ScheduleBook,
    estimate_costs,
)
from aadhi_research.voro.engine import candidate_hash, evaluate
from aadhi_research.voro.policy import DEFAULT_POLICY, POLICY_V1, POLICY_V2, SCHEDULED_POLICY
from aadhi_research.voro.service import plain_reason
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import currency_exponent
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.17"), pytest.mark.at("AT-13")]

NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
D = Decimal
DAY = 86400


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def order(**overrides: Any) -> CostInput:
    base: dict[str, Any] = {
        "side": "BUY", "quantity": D(100), "multiplier": D(1), "currency": "INR",
        "asset_class": "EQUITY", "bid": D("999.50"), "ask": D("1000.50"),
        "bid_size": D(5000), "ask_size": D(5000),
    }  # fmt: skip
    base.update(overrides)
    return CostInput(**base)


def submission(**overrides: Any) -> models.OpportunitySubmission:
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
    body.update(overrides)
    return models.OpportunitySubmission.model_validate(body)


def decide(policy: Any = DEFAULT_POLICY, book: ScheduleBook | None = None, **overrides: Any) -> dict[str, Any]:  # fmt: skip
    return evaluate(
        submission(**overrides), tenant_id=new_id("tenant"), policy=policy,
        schedules=book or ScheduleBook(), now=NOW, candidate_id=new_id("candidate"),
        decision_id=new_id("decision"), trace_id="t",
    ).candidate  # fmt: skip


def coverage(estimate: Any) -> dict[str, dict[str, Any]]:
    return {entry["component"]: entry for entry in estimate.coverage}


# -- round trip, spread, slippage and impact ------------------------------------------------


def test_fees_are_for_the_way_in_and_the_way_out() -> None:
    there = estimate_costs(order(round_trip=False), PAPER_SCHEDULE)
    back = estimate_costs(order(side="SELL", round_trip=False), PAPER_SCHEDULE)
    both = estimate_costs(order(), PAPER_SCHEDULE)
    for line in ("brokerage", "exchange_fees", "regulatory_fees", "stamp_duty", "spread"):
        assert both.components[line] == there.components[line] + back.components[line], line
    # Tax on the sale and duty on the purchase are each charged once, on their own side.
    assert there.components["stamp_duty"].amount == D("15.00")
    assert back.components["stamp_duty"].amount == 0
    assert both.components["taxes"].amount == D("121.96")


prices = st.decimals(min_value=D("20"), max_value=D("100000"), places=2)
spreads = st.decimals(min_value=D("0"), max_value=D("5"), places=2)
quantities = st.decimals(min_value=D("1"), max_value=D("10000"), places=3)
sizes = st.decimals(min_value=D("1"), max_value=D("1000000"), places=3)
sides = st.sampled_from(["BUY", "SELL"])


@given(prices, spreads, spreads, quantities, sizes, sizes, sides)
@settings(max_examples=200, deadline=None)
def test_the_spread_is_counted_once_and_slippage_does_not_hold_any_of_it(
    mid: Decimal, half: Decimal, other_half: Decimal, quantity: Decimal, bid_size: Decimal,
    ask_size: Decimal, side: str,
) -> None:  # fmt: skip
    """Two books with the same middle and sizes and different spreads: the spread line is
    exactly the quoted spread times the units, and slippage is the same for both."""

    def priced(half_spread: Decimal) -> Any:
        return estimate_costs(
            order(
                bid=mid - half_spread, ask=mid + half_spread, quantity=quantity, side=side,
                bid_size=bid_size, ask_size=ask_size,
            ),
            PAPER_SCHEDULE,
        )  # fmt: skip

    narrow, wide = priced(half), priced(half + other_half)
    unit = D(1).scaleb(-currency_exponent("INR"))
    for estimate, used in ((narrow, half), (wide, half + other_half)):
        # The whole quoted spread for the units traded, rounded up to the paisa; no more.
        quoted = 2 * used * quantity
        assert quoted <= estimate.components["spread"].amount < quoted + unit
    assert narrow.components["slippage"] == wide.components["slippage"]
    locked = priced(D(0))
    assert locked.components["spread"].amount == 0
    assert locked.components["slippage"] == narrow.components["slippage"]


@given(prices, quantities, sizes, sizes, sides)
@settings(max_examples=200, deadline=None)
def test_impact_follows_the_size_actually_quoted_on_the_side_each_crossing_takes(
    price: Decimal, quantity: Decimal, small: Decimal, more: Decimal, side: str
) -> None:
    """A deeper book never slips more. Each side of the book matters by itself: the way in
    takes one side and the way out the other."""

    def slip(bid_size: Decimal, ask_size: Decimal) -> Decimal:
        book = order(
            bid=price, ask=price, quantity=quantity, side=side, bid_size=bid_size, ask_size=ask_size
        )
        return estimate_costs(book, PAPER_SCHEDULE).components["slippage"].amount

    thin, deep = small, small + more
    assert slip(deep, deep) <= slip(thin, deep) <= slip(thin, thin)
    assert slip(deep, deep) <= slip(deep, thin) <= slip(thin, thin)
    # Base rate plus impact in proportion to the order's share of what is quoted.
    notional = price * quantity
    base = notional * PAPER_SCHEDULE.slippage_base_rate * 2
    assert slip(deep, deep) >= base


def test_without_a_quoted_size_nothing_is_assumed_about_liquidity() -> None:
    for gap in ({"ask_size": None}, {"bid_size": None}, {"ask_size": D(0)}):
        estimate = estimate_costs(order(**gap), PAPER_SCHEDULE)
        assert not estimate.available and estimate.missing[0].startswith("quote.")
    assert decide(quote={"as_of": stamp(NOW), "bid": "999.50", "ask": "1000.50"})["decision_code"] == "NO_TRADE"  # fmt: skip


# -- funding, borrow and carry ---------------------------------------------------------------


def test_a_short_sale_pays_to_borrow_for_as_long_as_it_is_held() -> None:
    short = {"side": "SELL", "short_sale": True, "financing_interval_seconds": DAY}
    estimate = estimate_costs(
        order(**short, financing_rate=D("0.0002"), horizon_seconds=3 * DAY + 1), PAPER_SCHEDULE
    )
    # 2 bp a day on 100000.00, for the four days begun.
    assert estimate.components["funding"].amount == D("80.00")
    lines = coverage(estimate)
    assert lines["BORROW"] == {"component": "BORROW", "applies": True, "reason": "SHORT_SALE", "amount": "80.00"}  # fmt: skip
    assert (lines["CARRY"]["applies"], lines["CARRY"]["reason"], lines["CARRY"]["amount"]) == (False, "NOT_FINANCED", "0.00")  # fmt: skip
    assert (lines["FUNDING"]["applies"], lines["FUNDING"]["reason"]) == (False, "NOT_A_PERPETUAL_CONTRACT")  # fmt: skip
    # Without the fee, or without knowing how long, there is no estimate.
    assert estimate_costs(order(side="SELL", short_sale=True, horizon_seconds=60), PAPER_SCHEDULE).missing == ("financing",)  # fmt: skip
    assert estimate_costs(order(**short, financing_rate=D("0.0002")), PAPER_SCHEDULE).missing == ("forecast_range.horizon_seconds",)  # fmt: skip
    # A rebate is not counted as income.
    paid = estimate_costs(order(**short, financing_rate=D("-0.0002"), horizon_seconds=DAY), PAPER_SCHEDULE)  # fmt: skip
    assert paid.components["funding"].amount == 0


def test_a_financed_position_pays_its_carry_and_an_ordinary_one_says_it_has_none() -> None:
    financed = estimate_costs(
        order(financing_rate=D("0.0003"), financing_interval_seconds=DAY, horizon_seconds=2 * DAY),
        PAPER_SCHEDULE,
    )
    assert financed.components["funding"].amount == D("60.00")
    lines = coverage(financed)
    assert (lines["CARRY"]["applies"], lines["CARRY"]["reason"], lines["CARRY"]["amount"]) == (True, "FINANCED_POSITION", "60.00")  # fmt: skip
    assert (lines["BORROW"]["applies"], lines["BORROW"]["reason"]) == (False, "NOT_A_SHORT_SALE")
    plain = coverage(estimate_costs(order(), PAPER_SCHEDULE))
    assert [plain[name]["applies"] for name in ("FUNDING", "BORROW", "CARRY", "FX")] == [False] * 4
    assert all(plain[name]["reason"] and plain[name]["amount"] == "0.00" for name in ("FUNDING", "BORROW", "CARRY", "FX"))  # fmt: skip


def test_funding_and_carry_of_a_financed_perpetual_are_both_charged_and_shown_apart() -> None:
    estimate = estimate_costs(
        order(
            asset_class="CRYPTO_DERIVATIVE", currency="USDT", horizon_seconds=9 * 3600,
            funding_rate=D("0.0001"), funding_interval_seconds=8 * 3600,
            financing_rate=D("0.00005"), financing_interval_seconds=3600,
        ),
        PAPER_SCHEDULE,
    )  # fmt: skip
    lines = coverage(estimate)
    assert D(lines["FUNDING"]["amount"]) == D("20") and D(lines["CARRY"]["amount"]) == D("45")
    assert estimate.components["funding"].amount == D("65")
    assert lines["FUNDING"]["reason"] == "PERPETUAL_CONTRACT"


# -- currency conversion ---------------------------------------------------------------------


def test_settling_in_another_currency_costs_the_conversion_there_and_back() -> None:
    usd = {"settlement_currency": "USD", "fx_bid": D("0.0119"), "fx_ask": D("0.0121")}
    estimate = estimate_costs(order(**usd), PAPER_SCHEDULE)
    # Half the conversion spread is 0.0001 on a middle of 0.0120: 0.8333...% of 100000.00,
    # plus the schedule's 0.1%, each way: 2 x (833.34 + 100) rounded up.
    assert estimate.components["fx"].amount == D("1866.67")
    line = coverage(estimate)["FX"]
    assert (line["applies"], line["reason"], line["amount"]) == (True, "SETTLES_IN_ANOTHER_CURRENCY", "1866.67")  # fmt: skip
    assert estimate.total.amount == sum(m.amount for m in estimate.components.values())
    # The same currency, or none named, converts nothing.
    for same in ({}, {"settlement_currency": "INR"}):
        home = estimate_costs(order(**same), PAPER_SCHEDULE)
        assert home.components["fx"].amount == 0
        assert coverage(home)["FX"]["reason"] == "SETTLES_IN_THE_SAME_CURRENCY"
    # Without the conversion price, or with one that is not a price, there is no estimate.
    for broken in ({"fx_bid": None}, {"fx_ask": None}, {"fx_bid": D("0.0125")}, {"fx_ask": D(0)}):
        assert estimate_costs(order(**{**usd, **broken}), PAPER_SCHEDULE).missing == ("fx_quote",)


def test_a_candidate_in_another_currency_abstains_without_a_fresh_conversion_price() -> None:
    fx = {"bid": "0.0119", "ask": "0.0121", "as_of": stamp(NOW - timedelta(seconds=1))}
    costed = decide(settlement_currency="USD", fx_quote=fx)
    assert costed["cost_breakdown"]["fx"] == "1866.67" and costed["fx_quote"]["bid"] == "0.0119"
    assert D(costed["net_edge"]["amount"]) == D("3000.00") - D(costed["cost_breakdown"]["total"])
    missing = decide(settlement_currency="USD")
    assert (missing["decision_code"], missing["reason_codes"]) == ("NO_TRADE", ["INCOMPLETE_EVIDENCE"])  # fmt: skip
    assert {"field": "fx_quote", "reason": "NOT_PROVIDED"} in missing["absences"]
    assert missing["cost_breakdown"] is None
    old = decide(settlement_currency="USD", fx_quote=fx | {"as_of": stamp(NOW - timedelta(minutes=1))})  # fmt: skip
    assert (old["decision_code"], old["reason_codes"]) == ("NO_TRADE", ["STALE_DATA"])


# -- an order that has to be sent again ------------------------------------------------------


@given(prices, spreads, quantities, sizes, sizes, sides)
@settings(max_examples=200, deadline=None)
def test_the_failure_allowance_is_its_own_line_and_changes_no_other(
    mid: Decimal, half: Decimal, quantity: Decimal, bid_size: Decimal, ask_size: Decimal, side: str
) -> None:
    book = order(
        bid=mid - half, ask=mid + half, quantity=quantity, side=side,
        bid_size=bid_size, ask_size=ask_size,
    )  # fmt: skip
    first, now = estimate_costs(book, PAPER_SCHEDULE_V1), estimate_costs(book, PAPER_SCHEDULE)
    assert set(first.components) == set(COMPONENTS)
    assert {name: now.components[name] for name in COMPONENTS} == first.components
    allowance = now.components["execution_failure"].amount
    assert now.total.amount - first.total.amount == allowance >= 0
    # Never more than its share of one whole further crossing, rounded up line by line.
    again = estimate_costs(
        CostInput(**{**{f: getattr(book, f) for f in book.__dataclass_fields__}, "round_trip": False}),
        PAPER_SCHEDULE_V1,
    )  # fmt: skip
    unit = D(1).scaleb(-currency_exponent("INR"))
    share = PAPER_SCHEDULE.failure_allowance
    assert share is not None
    assert allowance <= again.total.amount * share + unit
    assert allowance >= (again.total.amount - len(COMPONENTS) * unit) * share


def test_the_allowance_is_an_assumption_the_schedule_states() -> None:
    assert PAPER_SCHEDULE.failure_allowance == D("0.05") and "assumed allowance of 5%" in PAPER_SCHEDULE.basis  # fmt: skip
    nse = ScheduleBook().for_venue("NSE")
    assert nse is not None and "assumed allowance of 5%" in nse.basis
    line = coverage(estimate_costs(order(), PAPER_SCHEDULE))["EXECUTION_FAILURE"]
    assert line == {"component": "EXECUTION_FAILURE", "applies": True, "reason": "ORDER_MAY_HAVE_TO_BE_SENT_AGAIN", "amount": "7.95"}  # fmt: skip


# -- the sizes a venue takes -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("sizes", "quantity", "breaches"),
    [
        ({"lot_size": "25"}, "110", ["LOT_SIZE"]),
        ({"lot_size": "0.001"}, "0.0015", ["LOT_SIZE"]),
        ({"min_quantity": "500"}, "100", ["MIN_QUANTITY"]),
        ({"min_notional": "100000.01"}, "100", ["MIN_NOTIONAL"]),
        ({"lot_size": "75", "min_quantity": "150", "min_notional": "500000"}, "100", ["LOT_SIZE", "MIN_QUANTITY", "MIN_NOTIONAL"]),
    ],
)  # fmt: skip
def test_an_order_the_venue_would_not_take_is_rejected_and_says_why(
    sizes: dict[str, str], quantity: str, breaches: list[str]
) -> None:
    candidate = decide(venue_precision=sizes, quantity=quantity)
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("REJECTED", ["INELIGIBLE"])
    assert candidate["size_breaches"] == breaches and "Order size:" in plain_reason(candidate)
    models.OpportunityCandidate.model_validate(candidate)
    # Stored as a proposal all the same, the validator refuses it.
    forged = candidate | {"decision_code": "PROPOSED", "decision_reason": "OK", "reason_codes": ["OK"]}  # fmt: skip
    assert validator.attest(forged, DEFAULT_POLICY, NOW)["result"] == "REJECTED"


def test_an_order_that_fits_the_venue_is_costed_to_the_currencys_smallest_unit() -> None:
    fits = decide(venue_precision={"lot_size": "25", "min_quantity": "25", "min_notional": "100000"})  # fmt: skip
    assert fits["decision_code"] == "PROPOSED" and "size_breaches" not in fits
    assert fits["venue_precision"] == {"lot_size": "25", "min_quantity": "25", "min_notional": "100000"}  # fmt: skip
    assert validator.attest(fits, DEFAULT_POLICY, NOW)["result"] == "ATTESTED"
    with pytest.raises(ApiError):
        decide(venue_precision={"lot_size": "0"})
    for currency in ("INR", "JPY", "USDT"):
        estimate = estimate_costs(order(currency=currency, bid=D("999.4321"), ask=D("1000.5679")), PAPER_SCHEDULE)  # fmt: skip
        unit = D(1).scaleb(-currency_exponent(currency))
        assert all(m.amount % unit == 0 for m in estimate.components.values()), currency


# -- records made before any of this ---------------------------------------------------------


def test_a_decision_made_with_the_first_versions_reads_exactly_as_it_did() -> None:
    first_book = ScheduleBook().pinned("PAPER", "paper-assumed@1")
    assert first_book is not None and ("PAPER", "paper-assumed@1") in SCHEDULES
    candidate = decide(POLICY_V1, first_book, settlement_currency=None)
    later = {
        "short_sale", "available_quantity", "financing", "settlement_currency", "fx_quote",
        "venue_precision", "size_breaches", "cost_coverage", "opportunity_score",
    }  # fmt: skip
    assert not later & set(candidate)
    assert candidate["cost_breakdown"]["total"] == "402.96"
    assert "execution_failure" not in candidate["cost_breakdown"]
    assert candidate["net_edge"]["amount"] == "2597.04" and candidate["policy_version"] == "voro-policy@1"  # fmt: skip
    assert validator.attest(candidate, POLICY_V1, NOW)["result"] == "ATTESTED"
    # And a sale under the first policy is decided as it was, with no holding asked for.
    sale = decide(POLICY_V1, first_book, settlement_currency=None, side="SELL", forecast_range={"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 60})  # fmt: skip
    assert sale["decision_code"] == "PROPOSED" and sale["absences"] == []


def test_a_decision_made_before_the_currency_was_asked_for_reads_exactly_as_it_did() -> None:
    before = decide(POLICY_V2, settlement_currency=None)
    assert before["decision_code"] == "PROPOSED" and "settlement_currency" not in before
    assert "FX" in {entry["component"] for entry in before["cost_coverage"]}
    assert validator.attest(before, POLICY_V2, NOW)["result"] == "ATTESTED"
    quoted = {"bid": "0.0119", "ask": "0.0121", "as_of": stamp(NOW)}
    priced = decide(POLICY_V2, settlement_currency="USD", fx_quote=quoted)
    assert set(priced["fx_quote"]) == {"bid", "ask", "as_of"}, "no field a later version added"


@pytest.mark.parametrize("policy", [DEFAULT_POLICY, SCHEDULED_POLICY])
def test_an_unknown_settlement_currency_is_never_read_as_the_same_one(policy: Any) -> None:
    unknown = decide(policy, settlement_currency=None)
    assert (unknown["decision_code"], unknown["reason_codes"]) == ("NO_TRADE", ["INCOMPLETE_EVIDENCE"])  # fmt: skip
    assert unknown.get("cost_breakdown") is None and unknown.get("opportunity_score") is None
    assert "settlement_currency" in [a["field"] for a in unknown["absences"]]
    # Written down as a proposal all the same, the validator refuses it.
    good = decide(policy)
    assert validator.attest(good, policy, NOW)["result"] == "ATTESTED"
    for change in ({"settlement_currency": None}, {"settlement_currency": "USD"}):
        forged = {**good, **change}
        forged["candidate_hash"] = candidate_hash(forged)
        assert validator.attest(forged, policy, NOW)["result"] == "REJECTED", change


def test_a_recorded_rate_is_too_old_when_the_ledger_says_so_and_a_quote_by_its_age() -> None:
    hours_ago = stamp(NOW - timedelta(hours=6))
    rate = {"bid": "0.012", "ask": "0.012", "as_of": hours_ago}
    for extra, stale in (
        ({"basis": "RECORDED_RATE", "stale": False}, False),
        ({"basis": "RECORDED_RATE", "stale": True}, True),
        ({"basis": "QUOTED"}, True),
        ({}, True),
    ):
        made = decide(settlement_currency="USD", fx_quote={**rate, **extra})
        assert ("STALE_DATA" in made["reason_codes"]) is stale, extra
