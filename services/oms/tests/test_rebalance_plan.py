"""The arithmetic of a rebalancing proposal."""

from __future__ import annotations

from decimal import Decimal

import pytest
from aadhi_oms.rebalance.plan import Line, Terms, plan, unallocated
from hypothesis import given, settings
from hypothesis import strategies as st

D = Decimal
A, B, C = "ins_a", "ins_b", "ins_c"
ALL = frozenset({A, B, C})


def terms(price: str, lot: str = "1", minimum: str = "1", multiplier: str = "1") -> Terms:
    return Terms(price=D(price), multiplier=D(multiplier), lot_size=D(lot), min_quantity=D(minimum))


def by_instrument(lines: list[Line]) -> dict[str, Line]:
    return {line.instrument_id: line for line in lines}


@pytest.mark.req("V3-09.07")
def test_each_target_is_a_share_of_the_capital_and_sales_come_first() -> None:
    lines = plan(
        D("100000"),
        [(A, D("50")), (B, D("30")), (C, D("0"))],
        {A: D("100"), B: D("400"), C: D("25")},
        {A: terms("200"), B: terms("100"), C: terms("40")},
        ALL,
    )
    assert [line.action for line in lines] == ["SELL", "SELL", "BUY"]
    seen = by_instrument(lines)
    assert (seen[A].action, seen[A].quantity, seen[A].notional) == ("BUY", D("150"), D("30000"))
    assert (seen[B].action, seen[B].quantity) == ("SELL", D("100"))  # 40,000 held, 30,000 wanted
    assert (seen[C].action, seen[C].quantity) == ("SELL", D("25"))  # a weight of zero sells it all
    assert seen[A].target_value == D("50000") and seen[A].current_value == D("20000")
    assert unallocated([D("50"), D("30"), D("0")]) == D("20")


@pytest.mark.req("V3-09.07")
def test_a_trade_is_rounded_towards_doing_less() -> None:
    lots = plan(D("10000"), [(A, D("100"))], {}, {A: terms("333", lot="5", minimum="5")}, ALL)
    assert lots[0].quantity == D("30") and lots[0].notional == D("9990")  # 30.03 would fit
    fractional = plan(D("1000"), [(A, D("100"))], {}, {A: terms("30000", lot="0.0001", minimum="0.0001")}, ALL)  # fmt: skip
    assert fractional[0].quantity == D("0.0333")
    futures = plan(D("100000"), [(A, D("100"))], {}, {A: terms("100", multiplier="50")}, ALL)
    assert futures[0].quantity == D("20") and futures[0].notional == D("100000")
    # A difference smaller than what can be traded is no trade, and says so.
    close = plan(D("10000"), [(A, D("50"))], {A: D("49")}, {A: terms("101")}, ALL)
    assert close[0].action == "NONE" and close[0].quantity == 0 and close[0].note
    exact = plan(D("10000"), [(A, D("50"))], {A: D("50")}, {A: terms("100")}, ALL)
    assert exact[0].action == "NONE" and exact[0].note is None
    small = plan(D("10000"), [(A, D("1"))], {}, {A: terms("10", minimum="20")}, ALL)
    assert small[0].action == "NONE"


@pytest.mark.req("V3-09.07", "V3-09.19")
def test_what_cannot_be_sized_safely_is_blocked_and_never_guessed() -> None:
    lines = by_instrument(
        plan(
            D("10000"),
            [(A, D("40")), (B, D("40")), (C, D("20"))],
            {C: D("-5")},
            {A: None, B: terms("100"), C: terms("100")},
            frozenset({A, C}),
        )
    )
    assert lines[A].action == "BLOCKED" and "price" in (lines[A].note or "")
    assert lines[B].action == "BLOCKED" and "mandate" in (lines[B].note or "")
    assert lines[C].action == "BLOCKED" and "short" in (lines[C].note or "")
    assert all(line.quantity == 0 and line.notional is None for line in lines.values())


@pytest.mark.req("V3-09.07")
@pytest.mark.parametrize(
    ("capital", "targets"),
    [
        ("0", [(A, D("50"))]),
        ("1000", [(A, D("60")), (B, D("41"))]),
        ("1000", [(A, D("-1"))]),
        ("1000", [(A, D("101"))]),
        ("1000", [(A, D("10")), (A, D("10"))]),
    ],
)
def test_weights_and_capital_that_make_no_sense_are_refused(capital: str, targets: list[tuple[str, Decimal]]) -> None:  # fmt: skip
    with pytest.raises(ValueError):
        plan(D(capital), targets, {}, {A: terms("100"), B: terms("100")}, ALL)


prices = st.integers(min_value=1, max_value=500_000).map(lambda n: D(n) / 100)
lot_sizes = st.sampled_from([D("1"), D("5"), D("0.01"), D("25")])


@pytest.mark.req("V3-09.07", "V3-09.19")
@settings(max_examples=300, deadline=None)
@given(
    capital=st.integers(min_value=1, max_value=10_000_000),
    weights=st.lists(st.integers(min_value=0, max_value=100), min_size=3, max_size=3),
    held=st.lists(st.integers(min_value=0, max_value=5000), min_size=3, max_size=3),
    price=st.lists(prices, min_size=3, max_size=3),
    lot=st.lists(lot_sizes, min_size=3, max_size=3),
)
def test_a_plan_never_spends_past_the_capital_or_sells_what_is_not_held(
    capital: int, weights: list[int], held: list[int], price: list[Decimal], lot: list[Decimal]
) -> None:
    total = sum(weights)
    if total > 100:
        weights = [w * 100 // total for w in weights]
    names = [A, B, C]
    holdings = {n: D(h) * size for n, h, size in zip(names, held, lot, strict=True)}
    known = {n: Terms(p, D(1), size, size) for n, p, size in zip(names, price, lot, strict=True)}
    lines = plan(D(capital), [(n, D(w)) for n, w in zip(names, weights, strict=True)], holdings, known, ALL)  # fmt: skip
    assert len(lines) == 3
    for line in lines:
        unit, target = known[line.instrument_id].unit, D(capital) * line.weight_pct / 100
        before = holdings[line.instrument_id] * unit
        assert line.quantity >= 0 and line.quantity % known[line.instrument_id].lot_size == 0
        if line.action == "BUY":
            assert before < target and before + line.quantity * unit <= target  # never past it
        elif line.action == "SELL":
            assert line.quantity <= holdings[line.instrument_id]  # never short
            assert before > target and before - line.quantity * unit >= target
        else:
            assert line.action == "NONE" and line.quantity == 0
    # What the targets are worth after the buys is never more than the capital allows.
    bought_to = sum(
        (holdings[line.instrument_id] + line.quantity) * known[line.instrument_id].unit
        for line in lines if line.action == "BUY"
    )  # fmt: skip
    assert bought_to <= D(capital) * sum(line.weight_pct for line in lines if line.action == "BUY") / 100  # fmt: skip
