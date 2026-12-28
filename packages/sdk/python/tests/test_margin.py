"""Margin and largest possible loss of simulated futures and options (``aadhi_sdk.margin``)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from aadhi_sdk.margin import MARGIN_TABLES, SIM_MARGIN
from hypothesis import given
from hypothesis import strategies as st

D = Decimal
pytestmark = [pytest.mark.req("V3-02.03", "V3-02.04", "V3-11.03"), pytest.mark.at("AT-03")]

values = st.decimals("0", "50000000", places=4)
strikes = st.decimals("0.05", "100000", places=2)


def test_the_table_says_what_it_is() -> None:
    assert SIM_MARGIN.basis == "ASSUMED" and MARGIN_TABLES[SIM_MARGIN.version] is SIM_MARGIN
    assert 0 < SIM_MARGIN.future_rate <= 1
    assert "not the margin of any real" in SIM_MARGIN.description


def test_a_bought_future_of_155000_holds_18600_and_can_lose_all_155000() -> None:
    """500 units at 310 on the simulated index: 12% is held, and the whole contract value
    is what is lost if the price falls to zero."""
    found = SIM_MARGIN.bought_future(D(500) * D(310))
    assert (found.margin, found.largest_loss) == (D("18600.00"), D("155000.00"))
    assert (found.version, found.basis) == (SIM_MARGIN.version, "ASSUMED")


def test_a_requirement_is_rounded_up_never_down() -> None:
    assert SIM_MARGIN.bought_future(D("100.01")).margin == D("12.01")  # 12.0012
    assert SIM_MARGIN.bought_option(D("0.001")).largest_loss == D("0.01")


@given(value=values, more=values)
def test_a_future_never_holds_less_than_the_rule_or_more_than_it_can_lose(
    value: Decimal, more: Decimal
) -> None:
    found = SIM_MARGIN.bought_future(value)
    assert value * SIM_MARGIN.future_rate <= found.margin < value * SIM_MARGIN.future_rate + D("0.01")  # fmt: skip
    assert 0 <= found.margin <= found.largest_loss and found.largest_loss >= value
    assert SIM_MARGIN.bought_future(value + more).margin >= found.margin


@given(premium=values)
def test_a_bought_option_holds_nothing_and_can_lose_its_premium(premium: Decimal) -> None:
    found = SIM_MARGIN.bought_option(premium)
    assert found.margin == 0 and premium <= found.largest_loss < premium + D("0.01")


groups = st.dictionaries(strikes, st.integers(-20, 20).map(Decimal), max_size=5).filter(
    lambda held: sum(held.values()) >= 0
)


@given(kind=st.sampled_from(["CALL", "PUT"]), held=groups, final=st.decimals("0", "250000", places=2))  # fmt: skip
def test_a_group_never_loses_more_at_expiry_than_is_held(
    kind: str, held: dict[Decimal, Decimal], final: Decimal
) -> None:
    """Whatever the underlying is worth at the end, what the sold options owe less what the
    bought ones pay is within the figure, and some price reaches it."""
    found = SIM_MARGIN.options_of_one_expiry(kind, held)

    def lost(price: Decimal) -> Decimal:
        return -sum(
            (max(price - k if kind == "CALL" else k - price, D(0)) * n for k, n in held.items()),
            D(0),
        )

    assert found.margin == found.largest_loss >= 0
    assert lost(final) <= found.largest_loss
    assert found.largest_loss - D("0.01") < max(D(0), *(lost(k) for k in (D(0), *held)))


@given(kind=st.sampled_from(["CALL", "PUT"]), held=groups, strike=strikes)
def test_one_more_bought_option_never_raises_what_is_held(
    kind: str, held: dict[Decimal, Decimal], strike: Decimal
) -> None:
    more = {**held, strike: held.get(strike, D(0)) + 1}
    assert (
        SIM_MARGIN.options_of_one_expiry(kind, more).margin
        <= SIM_MARGIN.options_of_one_expiry(kind, held).margin
    )


def test_a_sale_covered_ten_higher_holds_5000_and_a_better_cover_leaves_nothing_to_lose() -> None:
    held = SIM_MARGIN.options_of_one_expiry
    spread = held("CALL", {D(310): D(-500), D(320): D(500)})
    assert (spread.margin, spread.largest_loss) == (D("5000.00"), D("5000.00"))
    assert held("CALL", {D(320): D(-500), D(310): D(500)}).largest_loss == 0
    assert held("PUT", {D(300): D(-500), D(310): D(500)}).largest_loss == 0
    assert held("PUT", {}).margin == 0


def test_what_makes_no_sense_is_refused() -> None:
    held = SIM_MARGIN.options_of_one_expiry
    for refused in (
        lambda: SIM_MARGIN.bought_future(D(-1)),
        lambda: SIM_MARGIN.bought_option(D(-1)),
        lambda: held("FUTURE", {D(1): D(1)}),
        lambda: held("CALL", {D(0): D(1)}),
        lambda: held("CALL", {D(310): D(-1)}),
        lambda: held("PUT", {D(310): D(-2), D(300): D(1)}),
    ):
        with pytest.raises(ValueError):
            refused()
