"""The bookkeeping rules against hand calculations, and their invariants for any trades."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from aadhi_ledger.book import (
    CostBasis,
    Direction,
    Funding,
    Side,
    Trade,
    effective_trades,
    replay,
    reversal,
    unrealized_pnl,
)
from hypothesis import given, settings
from hypothesis import strategies as st

T0 = datetime(2026, 4, 1, 4, 0, tzinfo=UTC)
D = Decimal


def trade(
    n: int, side: str, quantity: str, price: str, *, multiplier: str = "1",
    fees: tuple[tuple[str, str], ...] = (), supersedes: str | None = None,
    funding: Funding = Funding.BROKER, at: datetime | None = None, instrument: str = "ins_x",
) -> Trade:  # fmt: skip
    return Trade(
        trade_id=f"t{n}", instrument_id=instrument, side=Side(side), quantity=D(quantity),
        price=D(price), currency="INR", multiplier=D(multiplier),
        executed_at=at or T0 + timedelta(minutes=n), funding=funding, ordinal=n,
        fees=tuple((name, D(amount)) for name, amount in fees), supersedes=supersedes,
    )  # fmt: skip


def lines(booking) -> set[tuple[str, str, str]]:  # type: ignore[no-untyped-def]
    return {(ln.ledger_account, ln.direction.value, str(ln.amount)) for ln in booking.lines}


@pytest.mark.req("V3-12.01")
def test_fifo_closes_the_oldest_lot_first() -> None:
    """Buy 10 at 100, buy 10 at 110, sell 15 at 120: the sale takes all of the first lot and
    5 of the second. Realized (120-100)*10 + (120-110)*5 = 250; 5 remain at 110."""
    result = replay(
        [trade(1, "BUY", "10", "100"), trade(2, "BUY", "10", "110"), trade(3, "SELL", "15", "120")]
    )
    assert result.realized_pnl == D(250)
    assert result.quantity == D(5) and result.cost_basis == D(550) and result.average_cost == D(110)
    assert [(c.opening_trade_id, c.quantity, c.cost, c.proceeds) for c in result.closures] == [
        ("t1", D(10), D(1000), D(1200)),
        ("t2", D(5), D(550), D(600)),
    ]
    assert lines(result.bookings[2]) == {
        ("broker:INR", "DEBIT", "1800"),
        ("position:ins_x", "CREDIT", "1550"),
        ("realized_pnl:INR", "CREDIT", "250"),
    }


@pytest.mark.req("V3-12.01")
def test_average_cost_pools_the_lots() -> None:
    """The same trades at average cost: the pool is 20 at 105, so selling 15 at 120 realizes
    15 * 15 = 225 and leaves 5 at 105."""
    result = replay(
        [trade(1, "BUY", "10", "100"), trade(2, "BUY", "10", "110"), trade(3, "SELL", "15", "120")],
        CostBasis.AVERAGE,
    )
    assert result.realized_pnl == D(225)
    assert result.quantity == D(5) and result.cost_basis == D(525) and result.average_cost == D(105)


@pytest.mark.req("V3-12.01")
def test_average_cost_loses_nothing_to_rounding() -> None:
    """A pool of 3 that cost 100 (one at 40, two at 30) is sold one at a time. One third of
    100 does not terminate, yet the three costs taken out add up to exactly 100."""
    result = replay(
        [trade(1, "BUY", "1", "40"), trade(2, "BUY", "2", "30"),
         trade(3, "SELL", "1", "40"), trade(4, "SELL", "1", "40"), trade(5, "SELL", "1", "40")],
        CostBasis.AVERAGE,
    )  # fmt: skip
    assert result.closures[0].cost == D("33.333333333333")
    assert sum(c.cost for c in result.closures) == D(100)
    assert result.realized_pnl == D(20)
    assert result.quantity == 0 and result.cost_basis == 0


@pytest.mark.req("V3-12.01")
def test_a_short_sale_and_its_cover() -> None:
    """Sell 10 at 200 with nothing held, then buy 10 at 180: a short position of 10 that
    brought in 2000 is closed for 1800, a gain of 200."""
    result = replay([trade(1, "SELL", "10", "200"), trade(2, "BUY", "10", "180")])
    assert result.bookings[0].realized == 0
    assert lines(result.bookings[0]) == {
        ("broker:INR", "DEBIT", "2000"),
        ("position:ins_x", "CREDIT", "2000"),
    }
    assert result.realized_pnl == D(200) and result.quantity == 0
    assert result.closures[0].long is False and result.closures[0].pnl == D(200)


@pytest.mark.req("V3-12.01")
def test_one_trade_can_close_a_long_and_open_a_short() -> None:
    """Hold 10 at 100, sell 25 at 90: 10 close at a loss of 100 and 15 open short at 90.
    The funding account moves once, by the whole 2250."""
    result = replay([trade(1, "BUY", "10", "100"), trade(2, "SELL", "25", "90")])
    assert result.realized_pnl == D(-100)
    assert result.quantity == D(-15) and result.cost_basis == D(1350)
    assert lines(result.bookings[1]) == {
        ("broker:INR", "DEBIT", "2250"),
        ("position:ins_x", "CREDIT", "2350"),
        ("realized_pnl:INR", "DEBIT", "100"),
    }


@pytest.mark.req("V3-12.01")
def test_the_contract_multiplier_scales_value_and_pnl() -> None:
    """One futures lot with multiplier 50 bought at 22000 and sold at 22010.50 makes
    10.50 * 50 = 525."""
    result = replay(
        [
            trade(1, "BUY", "1", "22000", multiplier="50"),
            trade(2, "SELL", "1", "22010.50", multiplier="50"),
        ]
    )
    assert result.realized_pnl == D("525.00")
    assert result.bookings[0].lines[0].amount == D(1100000)


@pytest.mark.req("V3-12.01")
def test_fees_are_an_expense_and_never_part_of_cost() -> None:
    """Buy 10 at 100 from tracked cash with brokerage 20 and tax 1.50: cash falls by 1021.50,
    the position still costs 1000 and the fees are on their own accounts."""
    result = replay(
        [
            trade(
                1,
                "BUY",
                "10",
                "100",
                funding=Funding.CASH,
                fees=(("brokerage", "20"), ("taxes", "1.50")),
            )
        ]
    )
    assert lines(result.bookings[0]) == {
        ("position:ins_x", "DEBIT", "1000"),
        ("fees:brokerage:INR", "DEBIT", "20"),
        ("fees:taxes:INR", "DEBIT", "1.50"),
        ("cash:INR", "CREDIT", "1021.50"),
    }
    assert result.cost_basis == D(1000) and result.fees == D("21.50")


@pytest.mark.req("V3-12.01")
def test_a_correction_takes_the_place_of_the_trade_it_supersedes() -> None:
    """The buy was really at 101, not 100. With the correction the sale's gain is 190, not 200."""
    trades = [trade(1, "BUY", "10", "100"), trade(2, "SELL", "10", "120")]
    assert replay(trades).realized_pnl == D(200)
    corrected = [*trades, trade(3, "BUY", "10", "101", supersedes="t1", at=trades[0].executed_at)]
    assert [t.trade_id for t in effective_trades(corrected)] == ["t3", "t2"]
    assert replay(corrected).realized_pnl == D(190)


def test_unrealized_pnl_for_long_and_short() -> None:
    assert unrealized_pnl(D(5), D(550), D(120), D(1)) == (D(600), D(50))
    assert unrealized_pnl(D(-15), D(1350), D(80), D(1)) == (D(-1200), D(150))
    assert unrealized_pnl(D(2), D(2200000), D("21990.5"), D(50)) == (D("2199050.0"), D("-950.0"))


def test_a_trade_must_be_well_formed() -> None:
    for bad in ({"quantity": "0"}, {"quantity": "-1"}, {"price": "-1"}):
        with pytest.raises(ValueError):
            trade(1, "BUY", bad.get("quantity", "1"), bad.get("price", "1"))
    with pytest.raises(ValueError):
        trade(1, "BUY", "1", "1", fees=(("slippage", "1"),))
    with pytest.raises(ValueError):
        replay([trade(1, "BUY", "1", "1"), trade(2, "BUY", "1", "1", instrument="ins_y")])


# -- invariants for any sequence of trades ---------------------------------------------

QUANTITY = st.decimals(min_value=D("0.00000001"), max_value=D("100000"), places=8)
PRICE = st.decimals(min_value=D("0.01"), max_value=D("1000000"), places=4)
FEE = st.decimals(min_value=D("-5"), max_value=D("500"), places=2)
TRADES = st.lists(
    st.tuples(st.sampled_from(["BUY", "SELL"]), QUANTITY, PRICE, FEE, st.integers(0, 600)),
    min_size=1, max_size=25,
)  # fmt: skip
METHODS = st.sampled_from(list(CostBasis))
MULTIPLIER = st.sampled_from(["1", "50", "0.001"])


def build(raw: list[tuple[str, Decimal, Decimal, Decimal, int]], multiplier: str) -> list[Trade]:
    return [
        trade(n, side, format(q, "f"), format(p, "f"), multiplier=multiplier, funding=Funding.CASH,
              fees=(("brokerage", format(fee, "f")),), at=T0 + timedelta(seconds=offset))
        for n, (side, q, p, fee, offset) in enumerate(raw)
    ]  # fmt: skip


@pytest.mark.req("V3-12.01", "V3-13.13")
@settings(max_examples=300, deadline=None)
@given(raw=TRADES, method=METHODS, multiplier=MULTIPLIER)
def test_every_booking_balances_and_the_books_agree_with_the_position(
    raw: list[tuple[str, Decimal, Decimal, Decimal, int]], method: CostBasis, multiplier: str
) -> None:
    """For any trades: each booking has equal debits and credits; the position account's
    balance is the open cost; the realized P&L account is the realized P&L; and cash moved
    by exactly what was bought, sold and paid in fees."""
    trades = build(raw, multiplier)
    result = replay(trades, method)
    balance: dict[str, Decimal] = {}
    for booking in result.bookings:
        debit = sum(ln.amount for ln in booking.lines if ln.direction is Direction.DEBIT)
        credit = sum(ln.amount for ln in booking.lines if ln.direction is Direction.CREDIT)
        assert debit == credit
        assert all(ln.amount > 0 for ln in booking.lines)
        for ln in booking.lines:
            signed = ln.amount if ln.direction is Direction.DEBIT else -ln.amount
            balance[ln.ledger_account] = balance.get(ln.ledger_account, D(0)) + signed
    position = balance.get("position:ins_x", D(0))
    assert position == (result.cost_basis if result.quantity >= 0 else -result.cost_basis)
    assert -balance.get("realized_pnl:INR", D(0)) == result.realized_pnl
    assert balance.get("fees:brokerage:INR", D(0)) == result.fees
    signed_quantity = sum((t.quantity if t.side is Side.BUY else -t.quantity) for t in trades)
    assert result.quantity == signed_quantity
    flow = sum((-t.value if t.side is Side.BUY else t.value) for t in trades) - result.fees
    assert balance.get("cash:INR", D(0)) == flow
    assert sum(c.pnl for c in result.closures) == result.realized_pnl
    assert all(lot.cost >= 0 for lot in result.lots)
    assert len({lot.quantity > 0 for lot in result.lots}) <= 1, "lots are all long or all short"


@pytest.mark.req("V3-12.01")
@settings(max_examples=200, deadline=None)
@given(raw=TRADES, multiplier=MULTIPLIER)
def test_fifo_pnl_is_the_exact_rational_result(
    raw: list[tuple[str, Decimal, Decimal, Decimal, int]], multiplier: str
) -> None:
    """Under FIFO nothing is rounded: once flat, realized P&L is exactly what was received
    less what was paid, computed again here with fractions."""
    trades = build(raw, multiplier)
    result = replay(trades, CostBasis.FIFO)
    net = sum((Fraction(t.value) * (1 if t.side is Side.SELL else -1) for t in trades), Fraction(0))
    open_value = Fraction(result.cost_basis) * (1 if result.quantity >= 0 else -1)
    assert Fraction(result.realized_pnl) == net + open_value


@pytest.mark.req("V3-12.01")
@settings(max_examples=200, deadline=None)
@given(raw=TRADES, method=METHODS, data=st.data())
def test_booking_does_not_depend_on_the_order_trades_arrive(
    raw: list[tuple[str, Decimal, Decimal, Decimal, int]], method: CostBasis, data: st.DataObject
) -> None:
    """Trades are booked in the order they happened, whatever order they were delivered in."""
    trades = build(raw, "1")
    shuffled = data.draw(st.permutations(trades))
    assert replay(shuffled, method) == replay(trades, method)


@pytest.mark.req("V3-12.01")
@settings(max_examples=100, deadline=None)
@given(raw=TRADES)
def test_a_reversal_undoes_a_booking_exactly(
    raw: list[tuple[str, Decimal, Decimal, Decimal, int]],
) -> None:
    for booking in replay(build(raw, "1")).bookings:
        net: dict[str, Decimal] = {}
        for ln in (*booking.lines, *reversal(booking.lines)):
            signed = ln.amount if ln.direction is Direction.DEBIT else -ln.amount
            net[ln.ledger_account] = net.get(ln.ledger_account, D(0)) + signed
        assert all(value == 0 for value in net.values())
