"""The bookkeeping rules: lots, cost basis, realized P&L and balanced postings.

This module is pure arithmetic over exact decimals. It knows nothing about storage, HTTP or
events, so every rule in it can be checked against a hand calculation.

**How a position is kept.** Each instrument in an account has a queue of open lots. A lot is
a quantity bought (long) or sold short at one price. A trade in the same direction as the
position opens a lot. A trade in the opposite direction closes lots; whatever is left over
opens a lot on the other side. Which lots a closing trade consumes is the cost-basis method:

- ``FIFO``: the oldest lot first. Every figure is an exact product of prices and quantities.
- ``AVERAGE``: one pooled lot. The cost taken out by a partial close is the pooled cost in
  proportion to the quantity, rounded half-even to ``AVERAGE_COST_PLACES``; the close that
  empties the pool takes whatever cost is left, so nothing is ever lost to rounding.

**What a trade posts.** One balanced group of ledger lines per trade, in the trade's
currency. ``position:<instrument>`` carries open quantity at cost, ``realized_pnl:<CUR>`` the
gain or loss of closed quantity, ``fees:<component>:<CUR>`` each recorded fee, and the other
side of every line is the trade's funding account: ``cash:<CUR>`` for an account whose cash
the platform tracks (paper trading), ``broker:<CUR>`` for imported trades, whose cash sits
at a broker and is not known here. Fees are an expense of the period and are never folded
into cost basis, so gross and net P&L can both be reported.

**A margined contract (a future).** Nobody pays the contract's value to buy a future, so a
margined trade moves no money for it: opening posts nothing but fees, and the lot remembers
the price it is carried at. Money moves when the price does. A ``MARK`` (the day's
settlement price) pays or collects the difference between that price and the price each lot
was carried at, and the lots are carried at the mark from then on; closing pays the
difference to the last mark. So the sum of every day's settlement and the closing difference
is exactly quantity x (exit - entry) x multiplier, and cash has moved on the day each part
of it was earned or lost. Margin itself is not posted: it is money set aside, not spent.

**The end of a contract.** A ``SETTLEMENT`` closes whatever is open at the final price the
exchange states, as a closing trade would: a future pays its last difference, a bought
option receives what exercising pays (nothing, when it expired worthless) and a sold option
pays it. Charges on that settlement are rates on its value, rounded half-up to the fee step.

Debits always equal credits in every group. ``replay`` raises if they ever would not.
"""

from __future__ import annotations

import decimal
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.money import Rounding, divide, to_wire

__all__ = [
    "AVERAGE_COST_PLACES",
    "FEE_COMPONENTS",
    "FEE_PLACES",
    "Action",
    "ActionType",
    "Adjustment",
    "Booking",
    "Closure",
    "CostBasis",
    "Direction",
    "Funding",
    "Line",
    "Lot",
    "Replay",
    "Side",
    "Trade",
    "effective_trades",
    "replay",
    "reversal",
    "scaled",
    "unrealized_pnl",
]

AVERAGE_COST_PLACES: Final = 12
FEE_COMPONENTS: Final = (
    "brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees", "funding", "fx",
)  # fmt: skip
"""Fee components that move cash. Spread and slippage are part of the fill price already."""
_ZERO: Final = Decimal(0)


@contextmanager
def exact() -> Iterator[None]:
    """Arithmetic inside this block is exact or it fails: a result that would need rounding
    raises instead of being rounded quietly. Explicit rounding goes through ``divide``."""
    with decimal.localcontext() as context:
        context.prec = 60
        context.traps[decimal.Inexact] = True
        context.traps[decimal.FloatOperation] = True
        yield


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class Direction(StrEnum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


class CostBasis(StrEnum):
    FIFO = "FIFO"
    AVERAGE = "AVERAGE"


class Funding(StrEnum):
    """Where the money for a trade comes from and goes to."""

    CASH = "cash"  # tracked by the platform (paper trading)
    BROKER = "broker"  # held at a broker; imported trades


@dataclass(frozen=True, slots=True)
class Trade:
    """One execution, already normalised: positive quantity, positive price, one currency."""

    trade_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    price: Decimal
    currency: str
    multiplier: Decimal
    executed_at: datetime
    funding: Funding
    ordinal: int = 0
    """Order of the trade inside its source when times are equal (the row of a file)."""
    fees: tuple[tuple[str, Decimal], ...] = ()
    supersedes: str | None = None
    margined: bool = False
    """True for a future: its value is not paid, only the differences in its price."""

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError("a trade's quantity must be positive")
        if self.price < 0:
            raise ValueError("a trade's price may not be negative")
        if self.multiplier <= 0:
            raise ValueError("a contract multiplier must be positive")
        if self.executed_at.tzinfo is None:
            raise ValueError("a trade needs a time with a time zone")
        for component, _ in self.fees:
            if component not in FEE_COMPONENTS:
                raise ValueError(f"{component} is not a fee that moves cash")

    @property
    def sort_key(self) -> tuple[datetime, int, str]:
        return (self.executed_at, self.ordinal, self.trade_id)

    @property
    def value(self) -> Decimal:
        return self.quantity * self.price * self.multiplier


class ActionType(StrEnum):
    SPLIT = "SPLIT"
    BONUS = "BONUS"
    DIVIDEND = "DIVIDEND"
    MARK = "MARK"
    """The settlement price of one day, for a margined contract."""
    SETTLEMENT = "SETTLEMENT"
    """The final settlement of a contract at its expiry."""


FEE_PLACES: Final = 2
"""A charge worked out from a rate is rounded half-up to this many decimal places."""


@dataclass(frozen=True, slots=True)
class Action:
    """A corporate action of the instrument, as the data service states it.

    A SPLIT or BONUS turns the quantity held into quantity x numerator / denominator from
    ``effective_at``; a DIVIDEND pays ``cash_per_share`` on the quantity held then. A MARK
    settles a margined position to ``price``; a SETTLEMENT closes any position at ``price``."""

    action_id: str
    type: ActionType
    effective_at: datetime
    """The start of the ex-date: trades on that day are already without the entitlement."""
    numerator: int = 1
    denominator: int = 1
    cash_per_share: Decimal = Decimal(0)
    price: Decimal | None = None
    """Per unit. The day's settlement price of a MARK, the final price of a SETTLEMENT."""
    fee_rates: tuple[tuple[str, Decimal, Decimal], ...] = ()
    """Charges on a SETTLEMENT: (component, rate for a bought position, rate for a sold
    one), each a fraction of the settlement value."""

    def __post_init__(self) -> None:
        priced = self.type in (ActionType.MARK, ActionType.SETTLEMENT)
        if priced and (self.price is None or self.price < 0):
            raise ValueError("a settlement needs a price that is not negative")
        if self.type is ActionType.MARK and not self.price:
            raise ValueError("a day's settlement price must be positive")
        if not priced and self.price is not None:
            raise ValueError("only a settlement has a price")
        if self.fee_rates and self.type is not ActionType.SETTLEMENT:
            raise ValueError("only a final settlement carries charges")
        for component, bought, sold in self.fee_rates:
            if component not in FEE_COMPONENTS or bought < 0 or sold < 0:
                raise ValueError("a settlement charge needs a known component and a rate")
        if self.numerator < 1 or self.denominator < 1:
            raise ValueError("a corporate action's factor must be positive")
        if self.cash_per_share < 0:
            raise ValueError("a dividend may not be negative")
        if self.effective_at.tzinfo is None:
            raise ValueError("a corporate action needs a time with a time zone")


@dataclass(frozen=True, slots=True)
class Adjustment:
    """What one corporate action did to the position. Nothing when nothing was held."""

    action_id: str
    type: ActionType
    effective_at: datetime
    quantity_before: Decimal
    quantity_after: Decimal
    fraction_not_carried: Decimal
    """The part of a share a split or bonus left over. Companies settle it in cash; the
    ledger does not know the amount, so it carries whole shares and says what it left out."""
    cash: Decimal
    """A dividend's gross amount: received when positive, owed (a short position) when
    negative. For a MARK or a SETTLEMENT, the money it moved before charges, signed alike."""


@dataclass(frozen=True, slots=True)
class Line:
    ledger_account: str
    direction: Direction
    amount: Decimal
    currency: str


@dataclass(frozen=True, slots=True)
class Lot:
    """Open quantity at one price. ``quantity`` is negative for a short lot."""

    trade_id: str
    opened_at: datetime
    quantity: Decimal
    cost: Decimal
    """What the lot's quantity cost (long) or brought in (short). Never negative."""
    unit_cost: Decimal | None = None
    """Cost of one unit, when the whole lot was opened at one price. None for a pooled lot."""


@dataclass(frozen=True, slots=True)
class Closure:
    """Quantity closed by one trade against one lot: one line of a gains and losses report."""

    instrument_id: str
    opening_trade_id: str
    closing_trade_id: str
    opened_at: datetime
    closed_at: datetime
    long: bool
    quantity: Decimal
    cost: Decimal
    proceeds: Decimal
    currency: str

    @property
    def pnl(self) -> Decimal:
        return self.proceeds - self.cost


@dataclass(frozen=True, slots=True)
class Booking:
    """What one trade posts. ``lines`` is empty for a trade that moves no money."""

    trade_id: str
    lines: tuple[Line, ...]
    realized: Decimal

    @property
    def digest(self) -> str:
        """Identifies the booking: the same trade booked the same way has the same digest."""
        return sha256_hex(
            {
                "trade_id": self.trade_id,
                "lines": [
                    [line.ledger_account, line.direction.value, to_wire(line.amount), line.currency]
                    for line in self.lines
                ],
            }
        )


@dataclass(frozen=True, slots=True)
class Replay:
    """The state of one instrument in one account after its trades, in order."""

    bookings: tuple[Booking, ...]
    closures: tuple[Closure, ...]
    lots: tuple[Lot, ...]
    realized_pnl: Decimal
    fees: Decimal
    adjustments: tuple[Adjustment, ...] = ()
    income: Decimal = Decimal(0)
    """Dividends received less dividends owed. Gross: tax withheld is not known."""
    quantity: Decimal = field(init=False)
    cost_basis: Decimal = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", sum((lot.quantity for lot in self.lots), _ZERO))
        object.__setattr__(self, "cost_basis", sum((lot.cost for lot in self.lots), _ZERO))

    @property
    def average_cost(self) -> Decimal:
        """Cost per unit of the open quantity, per unit of the instrument (not per contract
        value), to ``AVERAGE_COST_PLACES`` places. Zero when flat."""
        if self.quantity == 0:
            return _ZERO
        return divide(self.cost_basis, abs(self.quantity), AVERAGE_COST_PLACES, Rounding.HALF_EVEN)


def effective_trades(trades: Iterable[Trade]) -> list[Trade]:
    """The trades that count, in booking order: a trade that another trade supersedes does
    not count, and the correction takes its place at its own execution time."""
    known = list(trades)
    superseded = {trade.supersedes for trade in known if trade.supersedes}
    return sorted((t for t in known if t.trade_id not in superseded), key=lambda t: t.sort_key)


def _merge(lines: Sequence[Line]) -> tuple[Line, ...]:
    """One line per account and direction, without zero lines, in a stable order."""
    merged: dict[tuple[str, Direction, str], Decimal] = {}
    for line in lines:
        key = (line.ledger_account, line.direction, line.currency)
        merged[key] = merged.get(key, _ZERO) + line.amount
    result = [Line(account, direction, amount, currency)
              for (account, direction, currency), amount in merged.items() if amount != 0]  # fmt: skip
    for line in result:
        if line.amount < 0:
            raise AssertionError("a ledger line is never negative; its direction says the sign")
    return tuple(result)


def _balanced(lines: Sequence[Line]) -> bool:
    net: dict[str, Decimal] = {}
    for line in lines:
        signed = line.amount if line.direction is Direction.DEBIT else -line.amount
        net[line.currency] = net.get(line.currency, _ZERO) + signed
    return all(value == 0 for value in net.values())


def _take_average(pool: Lot, quantity: Decimal) -> tuple[Decimal, Lot | None]:
    """Remove ``quantity`` (positive) from a pooled lot. Returns the cost removed and the rest."""
    held = abs(pool.quantity)
    if quantity == held:
        return pool.cost, None
    cost = divide(pool.cost * quantity, held, AVERAGE_COST_PLACES, Rounding.HALF_EVEN)
    sign = 1 if pool.quantity > 0 else -1
    return cost, Lot(pool.trade_id, pool.opened_at, sign * (held - quantity), pool.cost - cost)


def replay(
    trades: Iterable[Trade],
    method: CostBasis = CostBasis.FIFO,
    actions: Iterable[Action] = (),
) -> Replay:
    """Book the trades of ONE instrument in ONE account, in order.

    Pass every trade ever recorded for the instrument; superseded trades are left out here.
    The result is a pure function of the trades and corporate actions, so booking them again
    gives the same bookings, and a late or corrected trade, or an action recorded or removed
    later, shows exactly which bookings change.

    ``actions`` are the instrument's corporate actions that have taken effect. Each applies
    before the trades of its ex-date. A split or bonus changes the quantity of the open lots
    and leaves their cost as it was; a dividend posts cash for the quantity held.
    """
    with exact():
        return _replay(trades, method, actions)


def scaled(quantity: Decimal, action: Action) -> tuple[Decimal, Decimal]:
    """``quantity`` (not negative) after a split or bonus: whole units, and the fraction
    left over. Exact: the fraction is zero unless the result is not a whole number."""
    exact_numerator = quantity * action.numerator
    whole = exact_numerator // action.denominator
    left = exact_numerator - whole * action.denominator
    if left == 0:
        return whole, _ZERO
    return whole, divide(left, Decimal(action.denominator), AVERAGE_COST_PLACES, Rounding.DOWN)


def _rescale(lots: deque[Lot], action: Action) -> tuple[Decimal, Decimal, Decimal]:
    """Apply a split or bonus to the open lots, oldest first. The total becomes the whole
    part of total x factor; each lot keeps its cost and its opening date. Returns the cost
    of lots that no longer hold a whole unit when nothing is left to carry it, and the
    quantity after and the fraction left over."""
    sign = 1 if lots[0].quantity > 0 else -1
    before = list(lots)
    lots.clear()
    prefix = carried_cost = done = _ZERO
    for lot in before:
        prefix += abs(lot.quantity)
        upto, _ = scaled(prefix, action)
        quantity, done = upto - done, upto
        if quantity == 0:
            carried_cost += lot.cost  # too small to become a unit: its cost moves on
            continue
        # One price no longer describes the lot exactly, so it is closed in proportion.
        lots.append(Lot(lot.trade_id, lot.opened_at, sign * quantity, lot.cost + carried_cost))
        carried_cost = _ZERO
    if carried_cost and lots:
        last = lots.pop()
        lots.append(Lot(last.trade_id, last.opened_at, last.quantity, last.cost + carried_cost))
        carried_cost = _ZERO
    after, fraction = scaled(prefix, action)
    return carried_cost, sign * after, fraction


def _replay(trades: Iterable[Trade], method: CostBasis, actions: Iterable[Action]) -> Replay:
    ordered = effective_trades(trades)
    pending = deque(sorted(actions, key=lambda a: (a.effective_at, a.action_id)))
    lots: deque[Lot] = deque()
    bookings: list[Booking] = []
    closures: list[Closure] = []
    adjustments: list[Adjustment] = []
    realized_total = _ZERO
    fees_total = _ZERO
    income_total = _ZERO
    instrument: str | None = None
    currency: str | None = None
    last_funding: str | None = None
    multiplier = Decimal(1)
    margined = False

    def mark(action: Action, held: Decimal) -> None:
        """Pay or collect the day's difference and carry every lot at the mark."""
        nonlocal realized_total
        assert action.price is not None and currency is not None and last_funding is not None
        sign = 1 if held > 0 else -1
        carried = sum((lot.cost for lot in lots), _ZERO)
        unit = action.price * multiplier
        variation = sign * (abs(held) * unit - carried)
        before = list(lots)
        lots.clear()
        pooled = method is CostBasis.AVERAGE
        for lot in before:
            carried_at = abs(lot.quantity) * unit
            lots.append(
                Lot(lot.trade_id, lot.opened_at, lot.quantity, carried_at,
                    None if pooled else unit)
            )  # fmt: skip
            if carried_at != lot.cost:
                # The day's difference is a gain or loss made that day: one line of the
                # gains and losses report, though the lot stays open.
                assert instrument is not None
                closures.append(
                    Closure(instrument, lot.trade_id, action.action_id, lot.opened_at,
                            action.effective_at, held > 0, abs(lot.quantity),
                            lot.cost if held > 0 else carried_at,
                            carried_at if held > 0 else lot.cost, currency)
                )  # fmt: skip
        if variation == 0:
            return
        pnl_account = f"realized_pnl:{currency}"
        amount = abs(variation)
        gained = (Line(last_funding, Direction.DEBIT, amount, currency),
                  Line(pnl_account, Direction.CREDIT, amount, currency))  # fmt: skip
        lost = (Line(pnl_account, Direction.DEBIT, amount, currency),
                Line(last_funding, Direction.CREDIT, amount, currency))  # fmt: skip
        bookings.append(Booking(action.action_id, gained if variation > 0 else lost, variation))
        realized_total += variation
        adjustments.append(
            Adjustment(action.action_id, action.type, action.effective_at, held, held, _ZERO, variation)
        )  # fmt: skip

    def settle(action: Action, held: Decimal) -> None:
        """Close what is open at the final price, as a closing trade at that price would."""
        assert action.price is not None and currency is not None and last_funding is not None
        assert instrument is not None
        long = held > 0
        value = abs(held) * action.price * multiplier
        fees = tuple(
            (component, _round_fee(value * (bought if long else sold)))
            for component, bought, sold in action.fee_rates
        )
        before = realized_total
        book_trade(
            Trade(
                trade_id=action.action_id, instrument_id=instrument,
                side=Side.SELL if long else Side.BUY, quantity=abs(held), price=action.price,
                currency=currency, multiplier=multiplier, executed_at=action.effective_at,
                funding=Funding(last_funding.split(":", 1)[0]),
                fees=tuple((c, f) for c, f in fees if f != 0), margined=margined,
            )
        )  # fmt: skip
        cash = realized_total - before if margined else (value if long else -value)
        adjustments.append(
            Adjustment(action.action_id, action.type, action.effective_at, held, _ZERO, _ZERO, cash)
        )  # fmt: skip

    def act(until: datetime | None) -> None:
        """Apply the actions that take effect up to ``until`` (all of them for None)."""
        nonlocal income_total
        while pending and (until is None or pending[0].effective_at <= until):
            action = pending.popleft()
            if not lots or currency is None or last_funding is None:
                continue  # nothing held: the action changes nothing here
            held = sum((lot.quantity for lot in lots), _ZERO)
            if action.type is ActionType.MARK:
                if margined:
                    mark(action, held)
                continue  # a contract that is paid for in full is not settled day by day
            if action.type is ActionType.SETTLEMENT:
                settle(action, held)
                continue
            if margined:
                raise ValueError("a corporate action on a margined contract is not modelled")
            if action.type is ActionType.DIVIDEND:
                cash = abs(held) * action.cash_per_share
                if cash == 0:
                    continue
                income = f"income:dividend:{currency}"
                received = held > 0
                paid = (Line(last_funding, Direction.DEBIT, cash, currency),
                        Line(income, Direction.CREDIT, cash, currency))  # fmt: skip
                owed = (Line(income, Direction.DEBIT, cash, currency),
                        Line(last_funding, Direction.CREDIT, cash, currency))  # fmt: skip
                bookings.append(Booking(action.action_id, paid if received else owed, _ZERO))
                income_total += cash if received else -cash
                adjustments.append(Adjustment(action.action_id, action.type, action.effective_at,
                                              held, held, _ZERO, cash if received else -cash))  # fmt: skip
                continue
            if action.numerator == action.denominator:
                continue
            stranded, after, fraction = _rescale(lots, action)
            if stranded:
                # Nothing whole is left to carry the cost: it waits, plainly named, for the
                # cash the company pays for the fraction, which the ledger does not know.
                suspense = f"suspense:corporate_action:{currency}"
                position = f"position:{instrument}"
                long = held > 0
                bookings.append(
                    Booking(
                        action.action_id,
                        (Line(suspense if long else position, Direction.DEBIT, stranded, currency),
                         Line(position if long else suspense, Direction.CREDIT, stranded, currency)),
                        _ZERO,
                    )
                )  # fmt: skip
            adjustments.append(Adjustment(action.action_id, action.type, action.effective_at,
                                          held, after, fraction, _ZERO))  # fmt: skip

    def book_trade(trade: Trade) -> None:
        nonlocal realized_total, fees_total, last_funding
        position = f"position:{trade.instrument_id}"
        funding = last_funding = f"{trade.funding.value}:{trade.currency}"
        pnl_account = f"realized_pnl:{trade.currency}"
        unit_value = trade.price * trade.multiplier
        buying = trade.side is Side.BUY
        remaining = trade.quantity
        lines: list[Line] = []
        realized = _ZERO

        def post(
            account: str,
            direction: Direction,
            amount: Decimal,
            cur: str = trade.currency,
            into: list[Line] = lines,
        ) -> None:
            into.append(Line(account, direction, amount, cur))

        # Close lots on the other side first.
        while remaining > 0 and lots and (lots[0].quantity > 0) != buying:
            lot = lots[0]
            held = abs(lot.quantity)
            matched = min(held, remaining)
            if method is CostBasis.AVERAGE or (lot.unit_cost is None and matched != held):
                cost, rest = _take_average(lot, matched)
            elif matched == held:
                cost, rest = lot.cost, None
            else:
                # A FIFO lot holds quantity at one price, so the cost of a part is exact.
                assert lot.unit_cost is not None
                cost = matched * lot.unit_cost
                sign = 1 if lot.quantity > 0 else -1
                rest = Lot(lot.trade_id, lot.opened_at, sign * (held - matched), lot.cost - cost, lot.unit_cost)  # fmt: skip
            lots.popleft()
            if rest is not None:
                lots.appendleft(rest)
            amount = matched * unit_value
            long = lot.quantity > 0
            if trade.margined:  # only the difference to the carried price moves money
                gain = amount - cost if long else cost - amount
                if gain > 0:
                    post(funding, Direction.DEBIT, gain)
                elif gain < 0:
                    post(funding, Direction.CREDIT, -gain)
                closed = Closure(trade.instrument_id, lot.trade_id, trade.trade_id, lot.opened_at,
                                 trade.executed_at, long, matched, cost if long else amount,
                                 amount if long else cost, trade.currency)  # fmt: skip
            elif long:  # selling what was bought: money in, cost out
                post(funding, Direction.DEBIT, amount)
                post(position, Direction.CREDIT, cost)
                gain = amount - cost
                closed = Closure(trade.instrument_id, lot.trade_id, trade.trade_id, lot.opened_at,
                                 trade.executed_at, True, matched, cost, amount, trade.currency)  # fmt: skip
            else:  # buying back what was sold short: money out, the short's proceeds released
                post(funding, Direction.CREDIT, amount)
                post(position, Direction.DEBIT, cost)
                gain = cost - amount
                closed = Closure(trade.instrument_id, lot.trade_id, trade.trade_id, lot.opened_at,
                                 trade.executed_at, False, matched, amount, cost, trade.currency)  # fmt: skip
            if gain > 0:
                post(pnl_account, Direction.CREDIT, gain)
            elif gain < 0:
                post(pnl_account, Direction.DEBIT, -gain)
            realized += gain
            closures.append(closed)
            remaining -= matched

        # Whatever is left opens (or adds to) a position on the trade's own side.
        if remaining > 0:
            amount = remaining * unit_value
            signed = remaining if buying else -remaining
            if trade.margined:
                pass  # nothing is paid for the contract's value: the lot is only carried
            elif buying:
                post(position, Direction.DEBIT, amount)
                post(funding, Direction.CREDIT, amount)
            else:
                post(funding, Direction.DEBIT, amount)
                post(position, Direction.CREDIT, amount)
            if method is CostBasis.AVERAGE and lots:
                pool = lots.pop()
                lots.append(Lot(pool.trade_id, pool.opened_at, pool.quantity + signed, pool.cost + amount))  # fmt: skip
            else:
                unit = None if method is CostBasis.AVERAGE else unit_value
                lots.append(Lot(trade.trade_id, trade.executed_at, signed, amount, unit))

        for component, fee in trade.fees:
            if fee > 0:
                post(f"fees:{component}:{trade.currency}", Direction.DEBIT, fee)
                post(funding, Direction.CREDIT, fee)
            elif fee < 0:  # a rebate
                post(funding, Direction.DEBIT, -fee)
                post(f"fees:{component}:{trade.currency}", Direction.CREDIT, -fee)
            fees_total += fee

        merged = _net_funding(_merge(lines), funding)
        if not _balanced(merged):
            raise AssertionError(f"booking of {trade.trade_id} does not balance")
        bookings.append(Booking(trade.trade_id, merged, realized))
        realized_total += realized

    for trade in ordered:
        act(trade.executed_at)
        if instrument is None:
            instrument, currency = trade.instrument_id, trade.currency
            multiplier, margined = trade.multiplier, trade.margined
        if trade.instrument_id != instrument:
            raise ValueError("replay books one instrument at a time")
        if trade.currency != currency:
            raise ValueError("an instrument's trades must all be in one currency")
        if trade.margined != margined:
            raise ValueError("an instrument is margined in all of its trades or in none")
        if margined and trade.multiplier != multiplier:
            raise ValueError("a margined contract keeps one multiplier")
        book_trade(trade)

    act(None)
    return Replay(
        tuple(bookings), tuple(closures), tuple(lots), realized_total, fees_total,
        tuple(adjustments), income_total,
    )  # fmt: skip


def _round_fee(amount: Decimal) -> Decimal:
    return divide(amount, Decimal(1), FEE_PLACES, Rounding.HALF_UP)


def _net_funding(lines: tuple[Line, ...], funding: str) -> tuple[Line, ...]:
    """A trade moves its funding account once, by the net amount, not once in each direction."""
    debit = sum((ln.amount for ln in lines if ln.ledger_account == funding and ln.direction is Direction.DEBIT), _ZERO)  # fmt: skip
    credit = sum((ln.amount for ln in lines if ln.ledger_account == funding and ln.direction is Direction.CREDIT), _ZERO)  # fmt: skip
    if debit == 0 or credit == 0:
        return lines
    currency = next(ln.currency for ln in lines if ln.ledger_account == funding)
    others = [ln for ln in lines if ln.ledger_account != funding]
    net = debit - credit
    if net > 0:
        others.append(Line(funding, Direction.DEBIT, net, currency))
    elif net < 0:
        others.append(Line(funding, Direction.CREDIT, -net, currency))
    return tuple(others)


def reversal(lines: Sequence[Line]) -> tuple[Line, ...]:
    """The lines that undo ``lines``: the same amounts in the opposite direction."""
    flip = {Direction.DEBIT: Direction.CREDIT, Direction.CREDIT: Direction.DEBIT}
    return tuple(
        Line(ln.ledger_account, flip[ln.direction], ln.amount, ln.currency) for ln in lines
    )


def unrealized_pnl(
    quantity: Decimal, cost_basis: Decimal, price: Decimal, multiplier: Decimal
) -> tuple[Decimal, Decimal]:
    """Market value and unrealized P&L of an open position at ``price``.

    Market value is signed: negative for a short position. For a long position the P&L is
    value less cost; for a short one it is the proceeds of the short less the cost to buy
    it back.
    """
    with exact():
        value = quantity * price * multiplier
        if quantity >= 0:
            return value, value - cost_basis
        return value, cost_basis + value
