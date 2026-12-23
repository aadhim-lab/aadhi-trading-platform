"""The arithmetic of cost analysis against an independent second calculation.

The second calculation is written here from the formulas of Version 3.0 section 28.2 and
from the broker's published rates, with exact fractions and none of the service's code. The
golden figures are also typed out by hand, so a mistake shared by both would still show.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

import pytest
from aadhi_tca.schedules import ZERODHA_EQUITY, schedule_for
from aadhi_tca.shortfall import implementation_shortfall, vwap
from hypothesis import given, settings
from hypothesis import strategies as st

D = Decimal
F = Fraction


def second_shortfall(
    side: str, intended: str, fills: list[tuple[str, str]], reference: str, horizon: str | None,
    multiplier: str, costs: str,
) -> tuple[Fraction, Fraction, Fraction, Fraction]:  # fmt: skip
    """(slippage, opportunity cost, shortfall, bps) straight from the specification."""
    sign = 1 if side == "BUY" else -1
    slippage = sum((sign * F(q) * (F(p) - F(reference)) * F(multiplier) for q, p in fills), F(0))
    unfilled = F(intended) - sum((F(q) for q, _ in fills), F(0))
    opportunity = sign * unfilled * (F(horizon or reference) - F(reference)) * F(multiplier)
    total = slippage + opportunity + F(costs)
    return (
        slippage,
        opportunity,
        total,
        total / (F(intended) * F(reference) * F(multiplier)) * 10000,
    )


def run(
    side: str, intended: str | None, fills: list[tuple[str, str]], reference: str | None,
    horizon: str | None, multiplier: str = "1", costs: str | None = "0",
):  # type: ignore[no-untyped-def]  # fmt: skip
    return implementation_shortfall(
        side=side, intended=D(intended) if intended else None,
        executed=sum((D(q) for q, _ in fills), D(0)),
        fill_value=sum((D(q) * D(p) for q, p in fills), D(0)),
        reference=D(reference) if reference else None, horizon=D(horizon) if horizon else None,
        multiplier=D(multiplier), explicit_costs=D(costs) if costs is not None else None,
    )  # fmt: skip


GOLDEN = [
    # side, intended, fills, reference, horizon, multiplier, costs: slippage, opportunity, total, bps
    ("BUY", "100", [("100", "101.50")], "100", None, "1", "12.40", "150.00", "0", "162.40", "162.4000"),
    ("SELL", "100", [("100", "99.25")], "100", None, "1", "8.10", "75.00", "0", "83.10", "83.1000"),
    # A buy below the benchmark is favourable: the cost is negative.
    ("BUY", "40", [("40", "1498.35")], "1500", None, "1", "0", "-66.00", "0", "-66.00", "-11.0000"),
    # Partial fill: 60 of 100 bought in two fills, the rest never filled and the price ran away.
    ("BUY", "100", [("25", "200.10"), ("35", "200.40")], "200", "203", "1", "5.00", "16.50", "120", "141.50", "70.7500"),
    # Partial fill of a sell: the unfilled 30 could later only have been sold lower.
    ("SELL", "50", [("20", "350.00")], "351", "348.50", "1", "3.30", "20.00", "75.00", "98.30", "56.0114"),
    # No fill at all: the whole cost is opportunity cost.
    ("BUY", "10", [], "500", "512.25", "1", "0", "0", "122.50", "122.50", "245.0000"),
    ("SELL", "10", [], "500", "512.25", "1", "0", "0", "-122.50", "-122.50", "-245.0000"),
    # A future with a contract multiplier of 50.
    ("BUY", "2", [("2", "24010.5")], "24000", None, "50", "92.15", "1050.0", "0", "1142.15", "4.7590"),
]  # fmt: skip


@pytest.mark.req("V3-28.05", "V3-28.13")
@pytest.mark.parametrize("case", GOLDEN, ids=[f"{c[0]}-{c[1]}-{len(c[2])}fills" for c in GOLDEN])
def test_shortfall_matches_the_hand_calculation_and_the_second_calculation(case) -> None:  # type: ignore[no-untyped-def]
    side, intended, fills, reference, horizon, multiplier, costs, slippage, opportunity, total, bps = case  # fmt: skip
    result = run(side, intended, fills, reference, horizon, multiplier, costs)
    assert result.coverage == "FULL_SHORTFALL" and result.absences == ()
    assert (result.arrival_slippage, result.opportunity_cost, result.total, result.bps) == (
        D(slippage), D(opportunity), D(total), D(bps),
    )  # fmt: skip
    again = second_shortfall(side, intended, fills, reference, horizon, multiplier, costs)
    assert F(result.arrival_slippage) == again[0] and F(result.opportunity_cost) == again[1]
    assert F(result.total) == again[2]
    assert abs(F(result.bps) - again[3]) <= F(1, 20000), (
        "bps is the exact figure rounded to 4 places"
    )


@pytest.mark.req("V3-28.05")
def test_a_missing_figure_is_absent_and_nothing_built_on_it_is_reported() -> None:
    no_reference = run("BUY", "10", [("10", "101")], None, None)
    assert no_reference.coverage == "INSUFFICIENT_DATA"
    assert (no_reference.arrival_slippage, no_reference.total, no_reference.bps) == (
        None,
        None,
        None,
    )
    assert ("reference_price", "NOT_YET_AVAILABLE") in no_reference.absences

    no_horizon = run("BUY", "10", [("4", "101")], "100", None)
    assert no_horizon.coverage == "INSUFFICIENT_DATA"
    assert no_horizon.arrival_slippage == D("4") and no_horizon.opportunity_cost is None
    assert (
        no_horizon.total is None and ("horizon_price", "NOT_YET_AVAILABLE") in no_horizon.absences
    )

    no_costs = run("BUY", "10", [("10", "101")], "100", None, costs=None)
    assert no_costs.total is None and no_costs.arrival_slippage == D("10")

    no_order = run("BUY", None, [("10", "101")], "100", None)
    assert no_order.coverage == "FILL_ONLY" and no_order.total is None


def test_vwap_is_exact_where_it_can_be() -> None:
    assert vwap([]) is None
    assert vwap([(D("25"), D("200.10")), (D("35"), D("200.40"))]) == D("200.275")
    assert vwap([(D("1"), D("10")), (D("2"), D("11"))]) == D("10.666666666667")


quantities = st.integers(1, 10**6).map(lambda n: D(n) / 1000)
prices = st.integers(1, 10**8).map(lambda n: D(n) / 10000)


@pytest.mark.req("V3-28.05")
@settings(max_examples=300, deadline=None)
@given(
    side=st.sampled_from(["BUY", "SELL"]), fills=st.lists(st.tuples(quantities, prices), max_size=6),
    extra=st.one_of(st.just(D(0)), quantities), reference=prices, horizon=prices,
    multiplier=st.sampled_from([D(1), D(50), D("0.001")]),
    costs=st.integers(0, 10**7).map(lambda n: D(n) / 100),
)  # fmt: skip
def test_shortfall_properties(side, fills, extra, reference, horizon, multiplier, costs) -> None:  # type: ignore[no-untyped-def]
    """For any order: the parts add up to the total exactly; the same fills on the other
    side give the opposite market cost; an order filled exactly at the benchmark costs only
    its explicit costs; and the result agrees with the second calculation."""
    executed = sum((q for q, _ in fills), D(0))
    intended = executed + extra
    if intended == 0:
        return
    value = sum((q * p for q, p in fills), D(0))

    def at(which: str, cost: Decimal):  # type: ignore[no-untyped-def]
        return implementation_shortfall(
            side=which, intended=intended, executed=executed, fill_value=value,
            reference=reference, horizon=horizon, multiplier=multiplier, explicit_costs=cost,
        )  # fmt: skip

    result = at(side, costs)
    assert result.coverage == "FULL_SHORTFALL"
    assert result.total == result.arrival_slippage + result.opportunity_cost + costs
    other = at("SELL" if side == "BUY" else "BUY", costs)
    assert other.arrival_slippage == -result.arrival_slippage
    assert other.opportunity_cost == -result.opportunity_cost
    again = second_shortfall(
        side, str(intended), [(str(q), str(p)) for q, p in fills], str(reference), str(horizon),
        str(multiplier), str(costs),
    )  # fmt: skip
    assert F(result.total) == again[2]
    flat = implementation_shortfall(
        side=side, intended=intended, executed=intended, fill_value=intended * reference,
        reference=reference, horizon=None, multiplier=multiplier, explicit_costs=costs,
    )  # fmt: skip
    assert flat.total == costs


# -- charges ---------------------------------------------------------------------------


def paisa(value: Fraction) -> Decimal:
    return (D(value.numerator) / D(value.denominator)).quantize(D("0.01"), rounding=ROUND_HALF_UP)


def second_charges(
    side: str, exchange: str, delivery: str, intraday: str, depository: bool
) -> dict[str, Decimal]:
    """Zerodha's equity charges as its charges page stated them on 23 December 2026."""
    d, i = F(delivery), F(intraday)
    brokerage = min(i * F(3, 10000), F(20))  # delivery is free; intraday 0.03% or Rs 20 an order
    transaction = (d + i) * (F(307, 10**7) if exchange == "NSE" else F(375, 10**7))
    sebi = (d + i) * F(10, 10**7)  # Rs 10 a crore
    dp = F(13) if depository and side == "SELL" else F(0)  # Rs 15.34 with GST
    stt = d * F(1, 1000) + (i * F(25, 100000) if side == "SELL" else 0)
    stamp = d * F(15, 100000) + i * F(3, 100000) if side == "BUY" else F(0)
    gst = (brokerage + transaction + sebi + dp) * F(18, 100)
    return {
        "brokerage": paisa(brokerage), "exchange_fees": paisa(transaction),
        "taxes": paisa(stt + gst), "stamp_duty": paisa(stamp), "regulatory_fees": paisa(sebi),
        "depository": paisa(dp),
    }  # fmt: skip


CHARGES = [
    # side, exchange, delivery turnover, intraday turnover, depository sale: the six charges by hand
    ("BUY", "NSE", "23315.00", "0", False, ("0.00", "0.72", "23.45", "3.50", "0.02", "0.00")),
    ("SELL", "NSE", "29403.00", "0", True, ("0.00", "0.90", "31.91", "0.00", "0.03", "13.00")),
    ("BUY", "NSE", "0", "50000.00", False, ("15.00", "1.54", "2.99", "1.50", "0.05", "0.00")),
    ("SELL", "NSE", "0", "50400.00", False, ("15.12", "1.55", "15.61", "0.00", "0.05", "0.00")),
    # Above Rs 66,667 of intraday turnover the brokerage stops at Rs 20 an order.
    ("BUY", "BSE", "0", "250000.00", False, ("20.00", "9.38", "5.33", "7.50", "0.25", "0.00")),
    ("SELL", "BSE", "40000.00", "60000.00", True, ("18.00", "3.75", "61.27", "0.00", "0.10", "13.00")),
]  # fmt: skip


@pytest.mark.req("V3-28.13")
@pytest.mark.parametrize("case", CHARGES, ids=[f"{c[0]}-{c[1]}-{c[2]}-{c[3]}" for c in CHARGES])
def test_estimated_charges_match_the_hand_calculation_and_the_second_calculation(case) -> None:  # type: ignore[no-untyped-def]
    side, exchange, delivery, intraday, depository, by_hand = case
    estimate = ZERODHA_EQUITY.estimate(
        side=side, venue=exchange, delivery_turnover=D(delivery), intraday_turnover=D(intraday),
        depository_sale=depository,
    )  # fmt: skip
    names = ("brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees", "depository")
    assert estimate == dict(zip(names, map(D, by_hand), strict=True))
    assert estimate == second_charges(side, exchange, delivery, intraday, depository)


@settings(max_examples=200, deadline=None)
@given(
    side=st.sampled_from(["BUY", "SELL"]), exchange=st.sampled_from(["NSE", "BSE"]),
    delivery=st.integers(0, 10**10).map(lambda n: D(n) / 100),
    intraday=st.integers(0, 10**10).map(lambda n: D(n) / 100), depository=st.booleans(),
)  # fmt: skip
def test_estimated_charges_agree_with_the_second_calculation_for_any_turnover(
    side: str, exchange: str, delivery: Decimal, intraday: Decimal, depository: bool
) -> None:
    estimate = ZERODHA_EQUITY.estimate(
        side=side, venue=exchange, delivery_turnover=delivery, intraday_turnover=intraday,
        depository_sale=depository,
    )  # fmt: skip
    assert estimate == second_charges(side, exchange, str(delivery), str(intraday), depository)
    assert all(amount >= 0 for amount in estimate.values())


def test_a_schedule_says_where_its_rates_come_from_and_covers_only_what_it_knows() -> None:
    assert (
        ZERODHA_EQUITY.basis == "SOURCED"
        and ZERODHA_EQUITY.source_url == "https://zerodha.com/charges"
    )
    assert ZERODHA_EQUITY.retrieved_on is not None and "Not confirmed" in ZERODHA_EQUITY.description
    assert (
        schedule_for(imported=True, venue="NSE", asset_class="EQUITY", currency="INR")
        is ZERODHA_EQUITY
    )
    assert (
        schedule_for(imported=True, venue="BSE", asset_class="ETF", currency="INR")
        is ZERODHA_EQUITY
    )
    assert schedule_for(imported=True, venue="NSE", asset_class="FUTURE", currency="INR") is None
    assert schedule_for(imported=True, venue="SIM", asset_class="EQUITY", currency="INR") is None
    assert schedule_for(imported=False, venue="NSE", asset_class="EQUITY", currency="INR") is None
