"""Booking of futures and options: margined trades, daily settlement and expiry.

Hand calculations first, then the invariants for any trades and any prices. Evidence for
V3-02.03 and V3-02.04 (margin, settlement, exercise) and V3-12.01. The ledger does not make
a contract tradable; the eligibility table does, and it still refuses them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from aadhi_ledger.book import (
    Action,
    ActionType,
    CostBasis,
    Funding,
    Replay,
    Side,
    Trade,
    replay,
)
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.req("V3-02.03", "V3-02.04", "V3-12.01")

T0 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
D = Decimal
DAY = timedelta(days=1)
LOT = 500


def future(n: int, side: str, quantity: int, price: str, *, day: int = 0, fees: str = "0") -> Trade:
    return Trade(
        trade_id=f"t{n}", instrument_id="ins_fut", side=Side(side), quantity=D(quantity),
        price=D(price), currency="INR", multiplier=D(1),
        executed_at=T0 + day * DAY + timedelta(minutes=n), funding=Funding.CASH, ordinal=n,
        fees=(("brokerage", D(fees)),) if D(fees) else (), margined=True,
    )  # fmt: skip


def option(n: int, side: str, quantity: int, premium: str, *, day: int = 0) -> Trade:
    return Trade(
        trade_id=f"t{n}", instrument_id="ins_opt", side=Side(side), quantity=D(quantity),
        price=D(premium), currency="INR", multiplier=D(1),
        executed_at=T0 + day * DAY + timedelta(minutes=n), funding=Funding.CASH, ordinal=n,
    )  # fmt: skip


def mark(day: int, price: str) -> Action:
    """The settlement price of ``day``, at the close of its session."""
    return Action(f"mark{day}", ActionType.MARK, T0 + day * DAY + timedelta(hours=6), price=D(price))  # fmt: skip


def final(day: int, price: str, **rates: tuple[str, str]) -> Action:
    return Action(
        "final", ActionType.SETTLEMENT, T0 + day * DAY + timedelta(hours=6), price=D(price),
        fee_rates=tuple((name, D(bought), D(sold)) for name, (bought, sold) in rates.items()),
    )  # fmt: skip


def cash(result: Replay) -> Decimal:
    """Net money into the account over every booking."""
    total = D(0)
    for booking in result.bookings:
        for line in booking.lines:
            if line.ledger_account == "cash:INR":
                total += line.amount if line.direction.value == "DEBIT" else -line.amount
    return total


def balance(result: Replay, account: str) -> Decimal:
    total = D(0)
    for booking in result.bookings:
        for line in booking.lines:
            if line.ledger_account == account:
                total += line.amount if line.direction.value == "DEBIT" else -line.amount
    return total


def lines(result: Replay, source: str) -> set[tuple[str, str, str]]:
    (booking,) = [b for b in result.bookings if b.trade_id == source]
    return {(ln.ledger_account, ln.direction.value, str(ln.amount)) for ln in booking.lines}


# -- a future --------------------------------------------------------------------------


def test_buying_a_future_pays_nothing_for_its_value() -> None:
    """One lot of 500 bought at 310.00 is a contract worth 155,000. No money moves for it;
    only the charge of 20 does."""
    result = replay([future(1, "BUY", LOT, "310.00", fees="20")])
    assert lines(result, "t1") == {
        ("fees:brokerage:INR", "DEBIT", "20"),
        ("cash:INR", "CREDIT", "20"),
    }
    assert cash(result) == D(-20) and result.realized_pnl == 0 and result.fees == D(20)
    assert result.quantity == D(LOT) and result.cost_basis == D(155000)
    assert balance(result, "position:ins_fut") == 0
    free = replay([future(1, "BUY", LOT, "310.00")])
    assert free.bookings[0].lines == () and free.quantity == D(LOT)


def test_each_day_settles_the_difference_in_cash_and_carries_the_position_at_the_mark() -> None:
    """Bought 500 at 310. Day 0 closes at 312: +1,000. Day 1 at 307: -2,500. Sold on day 2
    at 309: +1,000. In all 500 x (309 - 310) = -500."""
    trades = [future(1, "BUY", LOT, "310"), future(2, "SELL", LOT, "309", day=2)]
    result = replay(trades, actions=[mark(0, "312"), mark(1, "307")])
    assert lines(result, "mark0") == {("cash:INR", "DEBIT", "1000"), ("realized_pnl:INR", "CREDIT", "1000")}  # fmt: skip
    assert lines(result, "mark1") == {("realized_pnl:INR", "DEBIT", "2500"), ("cash:INR", "CREDIT", "2500")}  # fmt: skip
    assert lines(result, "t2") == {("cash:INR", "DEBIT", "1000"), ("realized_pnl:INR", "CREDIT", "1000")}  # fmt: skip
    assert [b.realized for b in result.bookings] == [D(0), D(1000), D(-2500), D(1000)]
    assert result.realized_pnl == cash(result) == D(-500) and result.quantity == 0
    assert [(a.type, a.quantity_before, a.quantity_after, a.cash) for a in result.adjustments] == [
        (ActionType.MARK, D(LOT), D(LOT), D(1000)),
        (ActionType.MARK, D(LOT), D(LOT), D(-2500)),
    ]
    # Between the marks the position is carried at the last one.
    open_still = replay(trades[:1], actions=[mark(0, "312")])
    assert open_still.cost_basis == D(312) * LOT and open_still.average_cost == D(312)
    assert open_still.lots[0].unit_cost == D(312) and open_still.lots[0].trade_id == "t1"


def test_a_sold_future_gains_when_the_price_falls() -> None:
    """Sold 500 at 310, marked at 305 (+2,500), bought back at 308 (-1,500): +1,000."""
    result = replay(
        [future(1, "SELL", LOT, "310"), future(2, "BUY", LOT, "308", day=1)],
        actions=[mark(0, "305")],
    )
    assert lines(result, "mark0") == {("cash:INR", "DEBIT", "2500"), ("realized_pnl:INR", "CREDIT", "2500")}  # fmt: skip
    assert lines(result, "t2") == {("realized_pnl:INR", "DEBIT", "1500"), ("cash:INR", "CREDIT", "1500")}  # fmt: skip
    assert result.realized_pnl == cash(result) == D(1000)
    # One line of the gains report for the day's settlement, one for the close since then.
    day, closing = result.closures
    assert (day.closing_trade_id, day.long, day.pnl) == ("mark0", False, D(2500))
    assert (closing.closing_trade_id, closing.long, closing.pnl) == ("t2", False, D(-1500))
    assert sum(c.pnl for c in result.closures) == result.realized_pnl


def test_a_future_ends_at_the_final_price_with_its_charges() -> None:
    """Two lots bought at 310 and 311, marked at 312, end at 313.37 (the underlying's close,
    not on the contract's tick). The last difference is 1,000 x 1.37 = 1,370. A charge of
    0.0125% of the settled value of 313,370 is 39.17 (39.17125 rounded)."""
    result = replay(
        [future(1, "BUY", LOT, "310"), future(2, "BUY", LOT, "311")],
        actions=[mark(0, "312"), final(1, "313.37", taxes=("0.000125", "0"))],
    )
    assert lines(result, "mark0") == {("cash:INR", "DEBIT", "1500"), ("realized_pnl:INR", "CREDIT", "1500")}  # fmt: skip
    assert lines(result, "final") == {
        ("cash:INR", "DEBIT", "1330.83"),
        ("realized_pnl:INR", "CREDIT", "1370.00"),
        ("fees:taxes:INR", "DEBIT", "39.17"),
    }
    assert result.quantity == 0 and result.lots == ()
    assert result.realized_pnl == D("2870.00") == 500 * (D("313.37") - 310) + 500 * (D("313.37") - 311)  # fmt: skip
    assert result.fees == D("39.17") and cash(result) == D("2830.83")
    last = result.adjustments[-1]
    assert (last.type, last.quantity_before, last.quantity_after, last.cash) == (
        ActionType.SETTLEMENT, D(1000), D(0), D("1370.00"),
    )  # fmt: skip
    # A sold future pays the other rate: none here.
    sold = replay([future(1, "SELL", LOT, "310")], actions=[final(1, "313.37", taxes=("0.000125", "0"))])  # fmt: skip
    assert sold.fees == 0 and sold.realized_pnl == D("-1685.00")


def test_marks_and_the_end_change_nothing_when_nothing_is_held() -> None:
    flat = [future(1, "BUY", LOT, "310"), future(2, "SELL", LOT, "311")]
    result = replay(flat, actions=[mark(0, "320"), mark(1, "300"), final(2, "305")])
    assert [b.trade_id for b in result.bookings] == ["t1", "t2"] and result.adjustments == ()
    assert result.realized_pnl == D(500)
    # A mark equal to the carried price moves nothing but is still where the lot stands.
    same = replay(flat[:1], actions=[mark(0, "310")])
    assert [b.trade_id for b in same.bookings] == ["t1"] and same.cost_basis == D(155000)
    assert replay([], actions=[mark(0, "320"), final(1, "300")]).bookings == ()


def test_a_trade_after_a_mark_is_measured_from_its_own_price() -> None:
    """500 bought at 310, marked at 312; 500 more bought the next day at 313, marked at
    315: day 1 pays 500 x 3 + 500 x 2 = 2,500."""
    result = replay(
        [future(1, "BUY", LOT, "310"), future(2, "BUY", LOT, "313", day=1)],
        actions=[mark(0, "312"), mark(1, "315")],
    )
    assert [a.cash for a in result.adjustments] == [D(1000), D(2500)]
    assert result.realized_pnl == D(3500) and result.cost_basis == D(315) * 1000


# -- an option -------------------------------------------------------------------------


def test_a_bought_option_costs_its_premium_and_can_lose_no_more() -> None:
    """500 of a call bought at 6.90 cost 3,450. It expires worthless: the 3,450 is lost and
    nothing else moves."""
    result = replay([option(1, "BUY", LOT, "6.90")], actions=[mark(0, "5.10"), final(20, "0")])
    assert lines(result, "t1") == {("position:ins_opt", "DEBIT", "3450.00"), ("cash:INR", "CREDIT", "3450.00")}  # fmt: skip
    assert lines(result, "final") == {
        ("realized_pnl:INR", "DEBIT", "3450.00"),
        ("position:ins_opt", "CREDIT", "3450.00"),
    }
    # The day's price of an option is no settlement: nothing is paid until it ends.
    assert [b.trade_id for b in result.bookings] == ["t1", "final"]
    assert cash(result) == result.realized_pnl == D("-3450.00")
    assert result.quantity == 0 and balance(result, "position:ins_opt") == 0
    (closure,) = result.closures
    assert (closure.long, closure.cost, closure.proceeds) == (True, D("3450.00"), D(0))


def test_a_bought_option_that_ends_with_a_value_is_paid_it_less_the_charge() -> None:
    """The same call ends 9.37 in the money: 500 x 9.37 = 4,685.00 received, less 0.125% of
    it (5.86, from 5.85625). Gain before charges 4,685 - 3,450 = 1,235."""
    result = replay(
        [option(1, "BUY", LOT, "6.90")], actions=[final(20, "9.37", taxes=("0.00125", "0"))]
    )
    assert lines(result, "final") == {
        ("cash:INR", "DEBIT", "4679.14"),
        ("position:ins_opt", "CREDIT", "3450.00"),
        ("realized_pnl:INR", "CREDIT", "1235.00"),
        ("fees:taxes:INR", "DEBIT", "5.86"),
    }
    assert result.realized_pnl == D("1235.00") and result.fees == D("5.86")
    assert cash(result) == D("-3450.00") + D("4679.14")
    assert result.adjustments[-1].cash == D("4685.00")


def test_a_sold_option_keeps_its_premium_only_if_it_ends_worthless() -> None:
    """500 of a put sold at 4.00 bring in 2,000. Worthless at the end: kept. Ending 11.00
    in the money: 5,500 paid, a loss of 3,500."""
    kept = replay([option(1, "SELL", LOT, "4.00")], actions=[final(20, "0")])
    assert kept.realized_pnl == cash(kept) == D("2000.00") and kept.quantity == 0
    paid = replay([option(1, "SELL", LOT, "4.00")], actions=[final(20, "11.00", taxes=("0.00125", "0"))])  # fmt: skip
    assert lines(paid, "final") == {
        ("cash:INR", "CREDIT", "5500.00"),
        ("position:ins_opt", "DEBIT", "2000.00"),
        ("realized_pnl:INR", "DEBIT", "3500.00"),
    }
    assert paid.realized_pnl == D("-3500.00") and paid.fees == 0  # the buyer's charge, not ours
    assert paid.adjustments[-1].cash == D("-5500.00")
    assert balance(paid, "position:ins_opt") == 0


def test_only_what_is_still_open_is_settled_at_the_end() -> None:
    """1,000 bought at 6.00, 500 sold at 8.00 before expiry (+1,000), the rest ends at 2.00
    (500 x (2 - 6) = -2,000)."""
    result = replay(
        [option(1, "BUY", 2 * LOT, "6.00"), option(2, "SELL", LOT, "8.00", day=3)],
        actions=[final(20, "2.00")],
    )
    assert [b.realized for b in result.bookings] == [D(0), D("1000.00"), D("-2000.00")]
    assert result.adjustments[-1].quantity_before == D(LOT)
    assert cash(result) == D("-6000") + D("4000") + D("1000")


# -- what is refused -------------------------------------------------------------------


def test_what_the_rules_refuse() -> None:
    with pytest.raises(ValueError, match="margined in all"):
        unmargined = Trade(
            trade_id="t2", instrument_id="ins_fut", side=Side.SELL, quantity=D(LOT), price=D(310),
            currency="INR", multiplier=D(1), executed_at=T0 + DAY, funding=Funding.CASH,
        )  # fmt: skip
        replay([future(1, "BUY", LOT, "310"), unmargined])
    split = Action("split", ActionType.SPLIT, T0 + DAY, numerator=2, denominator=1)
    with pytest.raises(ValueError, match="not modelled"):
        replay([future(1, "BUY", LOT, "310")], actions=[split])
    for bad in (
        {"type": ActionType.MARK},
        {"type": ActionType.MARK, "price": D(0)},
        {"type": ActionType.SETTLEMENT},
        {"type": ActionType.SETTLEMENT, "price": D(-1)},
        {"type": ActionType.DIVIDEND, "price": D(5)},
        {"type": ActionType.MARK, "price": D(5), "fee_rates": (("taxes", D("0.1"), D(0)),)},
        {"type": ActionType.SETTLEMENT, "price": D(5), "fee_rates": (("spread", D("0.1"), D(0)),)},
        {"type": ActionType.SETTLEMENT, "price": D(5), "fee_rates": (("taxes", D("-0.1"), D(0)),)},
    ):
        with pytest.raises(ValueError):
            Action("a", effective_at=T0, **bad)  # type: ignore[arg-type]


# -- for any trades and any prices -----------------------------------------------------

prices = st.integers(min_value=20_00, max_value=900_00).map(lambda paise: D(paise) / 100)
lots = st.integers(min_value=1, max_value=6).map(lambda n: n * LOT)
methods = st.sampled_from(list(CostBasis))


@st.composite
def histories(draw: st.DrawFn, *, margined: bool) -> tuple[list[Trade], list[Action], Decimal]:
    """Trades over some days, a price for every day, and the final price."""
    days = draw(st.integers(min_value=1, max_value=6))
    trades: list[Trade] = []
    actions: list[Action] = []
    n = 0
    for day in range(days):
        for _ in range(draw(st.integers(min_value=0, max_value=3))):
            n += 1
            side = draw(st.sampled_from(["BUY", "SELL"]))
            price = draw(prices)
            if margined:
                trades.append(future(n, side, draw(lots), str(price), day=day))
            else:
                trades.append(option(n, side, draw(lots), str(price), day=day))
        if draw(st.booleans()):
            actions.append(mark(day, str(draw(prices))))
    end = draw(prices) if margined else draw(st.one_of(st.just(D(0)), prices))
    actions.append(final(days, str(end)))
    return trades, actions, end


@given(history=histories(margined=True), method=methods)
@settings(max_examples=300, deadline=None)
def test_a_future_pays_exactly_its_price_differences_however_it_is_marked(
    history: tuple[list[Trade], list[Action], Decimal], method: CostBasis
) -> None:
    trades, actions, end = history
    result = replay(trades, method, actions)
    # Every unit bought costs its price and every unit sold brings its price; what is
    # still open at the end is closed at the final price. Marks only decide the day.
    bought = sum((t.quantity * t.price for t in trades if t.side is Side.BUY), D(0))
    sold = sum((t.quantity * t.price for t in trades if t.side is Side.SELL), D(0))
    net = sum((t.quantity if t.side is Side.BUY else -t.quantity for t in trades), D(0))
    assert result.realized_pnl == cash(result) == sold - bought + net * end
    assert result.quantity == 0 and result.lots == () and result.fees == 0
    assert balance(result, "position:ins_fut") == 0
    assert sum((b.realized for b in result.bookings), D(0)) == result.realized_pnl
    # The same without any mark: the days differ, the total does not.
    unmarked = replay(trades, method, actions[-1:])
    assert unmarked.realized_pnl == result.realized_pnl


@given(history=histories(margined=True), method=methods)
@settings(max_examples=200, deadline=None)
def test_after_a_mark_a_future_is_carried_at_it(
    history: tuple[list[Trade], list[Action], Decimal], method: CostBasis
) -> None:
    trades, actions, _ = history
    marks = [a for a in actions if a.type is ActionType.MARK]
    if not marks:
        return
    last = marks[-1]
    upto = [t for t in trades if t.executed_at <= last.effective_at]
    result = replay(upto, method, [a for a in marks if a.effective_at <= last.effective_at])
    assert last.price is not None
    assert result.cost_basis == abs(result.quantity) * last.price
    assert all(lot.cost == abs(lot.quantity) * last.price for lot in result.lots)


@given(history=histories(margined=False), method=methods)
@settings(max_examples=300, deadline=None)
def test_an_option_ends_with_nothing_open_and_its_cash_is_premiums_and_the_final_value(
    history: tuple[list[Trade], list[Action], Decimal], method: CostBasis
) -> None:
    trades, actions, end = history
    result = replay(trades, method, actions)
    bought = sum((t.quantity * t.price for t in trades if t.side is Side.BUY), D(0))
    sold = sum((t.quantity * t.price for t in trades if t.side is Side.SELL), D(0))
    net = sum((t.quantity if t.side is Side.BUY else -t.quantity for t in trades), D(0))
    assert cash(result) == sold - bought + net * end
    assert result.realized_pnl == cash(result)  # nothing is left in the position account
    assert result.quantity == 0 and balance(result, "position:ins_opt") == 0
    assert all(a.type is ActionType.SETTLEMENT for a in result.adjustments)


@given(quantity=lots, premium=prices, end=st.one_of(st.just(D(0)), prices), method=methods)
@settings(max_examples=200, deadline=None)
def test_a_bought_option_never_loses_more_than_its_premium(
    quantity: int, premium: Decimal, end: Decimal, method: CostBasis
) -> None:
    result = replay([option(1, "BUY", quantity, str(premium))], method, [final(9, str(end))])
    assert result.realized_pnl >= -quantity * premium
    assert result.realized_pnl == quantity * (end - premium)
