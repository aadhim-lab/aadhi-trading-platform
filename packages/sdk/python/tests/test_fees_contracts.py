"""The charges schedule for simulated futures and options: hand-worked figures."""

from __future__ import annotations

from decimal import Decimal

import pytest
from aadhi_sdk import fees
from hypothesis import given
from hypothesis import strategies as st

D = Decimal
S = fees.SIM_CONTRACTS


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_the_schedule_says_it_is_a_placeholder_and_where_its_shape_comes_from() -> None:
    assert S.basis == "ASSUMED" and S.source_url and S.retrieved_on is not None
    assert (
        "placeholders" in S.description and "not the charges of any real account" in S.description
    )
    assert fees.CONTRACT_SCHEDULES[S.version] is S and S.version not in fees.SCHEDULES


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_a_future_bought_and_sold() -> None:
    """500 units at 310 is 155,000. Brokerage is 0.03% (46.50) capped at 20. Exchange
    0.00183% = 2.8365. SEBI 0.0001% = 0.155. GST 18% of 22.9915 = 4.13847.
    Buying adds stamp duty 0.002% = 3.10; selling adds STT 0.05% = 77.50."""
    value = D(500) * D(310)
    assert S.brokerage("FUTURE", value) == D(20)
    assert S.brokerage("FUTURE", D(10000)) == D("3.0000")
    bought = S.estimate(asset_class="FUTURE", side="BUY", value=value, brokerage=D(20))
    assert bought == {
        "brokerage": D("20.00"), "exchange_fees": D("2.84"), "taxes": D("4.14"),
        "stamp_duty": D("3.10"), "regulatory_fees": D("0.16"),
    }  # fmt: skip
    sold = S.estimate(asset_class="FUTURE", side="SELL", value=value, brokerage=D(20))
    assert sold["taxes"] == D("81.64") and sold["stamp_duty"] == D("0.00")


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_an_option_is_charged_on_its_premium() -> None:
    """500 units at 4.20 is a premium of 2,100. Brokerage is a flat 20. Exchange 0.03553%
    = 0.74613. SEBI 0.0021. GST 18% of 20.74823 = 3.7346814. Buying adds stamp duty
    0.003% = 0.063; selling adds STT 0.15% = 3.15."""
    value = D(500) * D("4.20")
    assert S.brokerage("OPTION", value) == D(20) and S.brokerage("OPTION", D(0)) == D(0)
    bought = S.estimate(asset_class="OPTION", side="BUY", value=value, brokerage=D(20))
    assert bought == {
        "brokerage": D("20.00"), "exchange_fees": D("0.75"), "taxes": D("3.73"),
        "stamp_duty": D("0.06"), "regulatory_fees": D("0.00"),
    }  # fmt: skip
    sold = S.estimate(asset_class="OPTION", side="SELL", value=value, brokerage=D(20))
    assert sold["taxes"] == D("6.88") and sold["stamp_duty"] == D("0.00")


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_only_a_bought_contract_is_taxed_when_it_ends() -> None:
    assert S.settlement_rates("FUTURE") == (("taxes", D("0.0005"), D(0)),)
    assert S.settlement_rates("OPTION") == (("taxes", D("0.0015"), D(0)),)


@given(
    kind=st.sampled_from(["FUTURE", "OPTION"]),
    parts=st.lists(st.decimals("0.05", "500000", places=2), min_size=1, max_size=6),
)
def test_an_order_filled_in_parts_pays_one_orders_brokerage(
    kind: str, parts: list[Decimal]
) -> None:
    """Charging each fill the difference to the order's brokerage so far adds up to the
    brokerage of the whole order, never more."""
    charged = so_far = D(0)
    for part in parts:
        so_far += part
        now = S.brokerage(kind, so_far)
        assert now >= charged
        charged = now
    assert charged == S.brokerage(kind, sum(parts, D(0))) <= D(20)
