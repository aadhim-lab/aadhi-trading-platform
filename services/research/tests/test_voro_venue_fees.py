"""VORO costs an NSE or BSE cash-equity candidate with the same published fee schedule
cost analysis uses (``aadhi_sdk.fees``), and says where the rates come from.

Evidence for V3-09.14 (every cost is estimated from a versioned schedule), V3-12.01 (cost
components are explicit), V3-09.23 (no schedule means no estimate, never zero) and AT-13.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from aadhi_research.voro.costs import (
    EQUITY_SCHEDULES,
    PAPER_SCHEDULE,
    SCHEDULES,
    CostInput,
    ScheduleBook,
    basis_of,
    estimate_costs,
)
from aadhi_sdk import fees
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.14", "V3-12.01", "V3-09.23"), pytest.mark.at("AT-13")]

D = Decimal
NSE = ScheduleBook().for_venue("NSE")
VERSION = "zerodha-equity@2026-12-23+execution-assumed@2"
FIRST_VERSION = "zerodha-equity@2026-12-23+slippage-assumed@1"


def order(**overrides: object) -> CostInput:
    values: dict[str, object] = {
        "side": "BUY", "quantity": D(100), "multiplier": D(1), "currency": "INR",
        "asset_class": "EQUITY", "bid": D("999.50"), "ask": D("1000.50"),
        "bid_size": D(5000), "ask_size": D(5000),
    }  # fmt: skip
    values.update(overrides)
    return CostInput(**values)  # type: ignore[arg-type]


def test_nse_and_bse_are_priced_from_the_shared_schedule_under_its_own_version() -> None:
    assert [s.venue_id for s in EQUITY_SCHEDULES] == ["BSE", "NSE"]
    for schedule in EQUITY_SCHEDULES:
        assert schedule.fees is fees.ZERODHA_EQUITY, "the same object cost analysis reads"
        assert schedule.version == VERSION
        assert ScheduleBook().for_venue(schedule.venue_id) is schedule
        assert SCHEDULES[(schedule.venue_id, VERSION)] is schedule
    assert ScheduleBook().for_venue("PAPER") is PAPER_SCHEDULE


def test_a_delivery_round_trip_matches_an_independent_calculation() -> None:
    """100 shares at a mid of 1000.00: turnover 100000.00 a side, bought and sold again.
    Worked by hand from the published rates, not through the schedule's own code."""
    estimate = estimate_costs(order(), NSE)
    assert estimate.available and estimate.fee_schedule_version == VERSION
    wire = estimate.to_wire()
    assert wire["brokerage"] == "0.00", "delivery brokerage is zero at these rates"
    assert wire["exchange_fees"] == "6.14"  # 2 x 100000 x 0.00307 %
    assert wire["regulatory_fees"] == "0.20"  # 2 x 100000 x 0.0001 %
    assert wire["stamp_duty"] == "15.00"  # the buy only: 100000 x 0.015 %
    assert wire["depository"] == "13.00"  # the sale only
    # STT 0.1 % on each side = 200.00. GST 18 % on exchange and SEBI charges each side
    # (3.07 + 0.10 = 3.17 -> 0.57) and on the depository charge of the sale (13 -> 2.34):
    # 0.57 + (0.57 + 2.34) = 3.48.
    assert wire["taxes"] == "203.48"
    assert wire["spread"] == "100.00"  # half the 1.00 spread, 100 shares, both ways
    # Slippage, assumed: (0.02 % + 0.1 % x 100/5000) x 100000, both ways.
    assert wire["slippage"] == "44.00"
    assert (wire["funding"], wire["fx"]) == ("0.00", "0.00")
    # Sending the purchase again, assumed at 5%: 50.00 spread + 22.00 slippage + the buy's
    # own charges (3.07 + 0.10 + 15.00 + 100.00 + 0.57) = 190.74.
    assert wire["execution_failure"] == "9.54"
    assert wire["total"] == "391.36"
    # The version the first records were priced with has no such line and its old total.
    first = estimate_costs(order(), SCHEDULES[("NSE", FIRST_VERSION)]).to_wire()
    assert "execution_failure" not in first and first["total"] == "381.82"
    assert D(wire["total"]) == sum(
        D(v) for k, v in wire.items() if k not in ("currency", "total", "fee_schedule_version")
    )


def test_cost_analysis_and_voro_charge_the_same_for_the_same_trade() -> None:
    estimate = estimate_costs(order(side="SELL", round_trip=False), ScheduleBook().for_venue("BSE"))
    shared = fees.ZERODHA_EQUITY.estimate(
        side="SELL", venue="BSE", delivery_turnover=D(100000), intraday_turnover=D(0),
        depository_sale=True,
    )  # fmt: skip
    wire = estimate.to_wire()
    assert {name: D(wire[name]) for name in shared} == shared


def test_the_paper_venue_keeps_its_own_assumed_schedule_and_shape() -> None:
    wire = estimate_costs(order(), PAPER_SCHEDULE).to_wire()
    assert wire["fee_schedule_version"] == "paper-assumed@2"
    assert "depository" not in wire, "recorded paper estimates keep the form they had"


@pytest.mark.parametrize(
    "overrides",
    [{"asset_class": "EQUITY_DERIVATIVE"}, {"asset_class": "CRYPTO_SPOT"}, {"currency": "USD"}],
)
def test_a_trade_the_published_schedule_does_not_cover_gets_no_estimate(
    overrides: dict[str, object],
) -> None:
    estimate = estimate_costs(order(**overrides), NSE)
    assert estimate.missing == ("fee_schedule",) and estimate.fee_schedule_version is None
    with pytest.raises(ValueError, match="no total"):
        _ = estimate.total


def test_the_basis_says_the_rates_are_published_unconfirmed_and_an_estimate() -> None:
    basis = basis_of("NSE", VERSION)
    assert basis is not None
    for words in (
        "Zerodha's published",
        "Not confirmed by the account owner",
        "An estimate",
        "delivery trade bought and sold again",
        "depository charge of 13.00 plus GST",
        "Slippage is assumed",
    ):
        assert words in basis, words
    assert "Assumed" in (basis_of("PAPER", "paper-assumed@1") or "")
    assert basis_of("NSE", "paper-assumed@1") is None and basis_of("NSE", None) is None


def test_a_recorded_version_is_pinned_to_its_venue_for_replay() -> None:
    pinned = ScheduleBook().pinned("NSE", VERSION)
    assert pinned is not None and pinned.for_venue("NSE") is NSE
    first = ScheduleBook().pinned("NSE", FIRST_VERSION)
    assert first is not None and first.for_venue("NSE").version == FIRST_VERSION  # type: ignore[union-attr]
    assert pinned.for_venue("BSE") is None and pinned.for_venue("PAPER") is None
    assert ScheduleBook().pinned("PAPER", VERSION) is None
    assert ScheduleBook().pinned("NSE", "zerodha-equity@2026-12-23") is None


@given(
    price=st.decimals(min_value=D("1"), max_value=D("100000"), places=2),
    quantity=st.integers(min_value=1, max_value=100000),
    side=st.sampled_from(["BUY", "SELL"]),
)
def test_every_component_is_exact_never_negative_and_adds_up(
    price: Decimal, quantity: int, side: str
) -> None:
    estimate = estimate_costs(
        order(side=side, quantity=D(quantity), bid=price, ask=price + D("0.05")), NSE
    )
    assert estimate.available
    amounts = [money.amount for money in estimate.components.values()]
    assert all(a >= 0 and a == a.quantize(D("0.01")) for a in amounts)
    assert estimate.total.amount == sum(amounts)
    assert estimate.components["depository"].amount == D("13.00"), "one sale either way"
