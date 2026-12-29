"""The check-up of past trades: a plain description of what an imported history shows.

It describes and does not advise. Nothing here says what a person should have done or should
do next, or why something happened: it counts and adds up what the trades say.

Pure arithmetic over the trades, like ``book.py``. The words, the storage and the charges
come from outside.

**A closed trade** is one broker order that closed something, with everything it closed,
paired oldest first (FIFO) whatever method the account's books use. An order that filled in
ten parts is one trade and not ten.

**What was bought before the file begins.** A history that starts in the middle sells shares
it never bought. The books show such a sale as a short position, and every later pair would
be wrong with it. Shares cannot be sold short overnight in the cash market, so wherever more
was sold by the end of a day than was bought, the difference must have been held before. That
stock is taken to be sold first, and has no result because its cost is not known. Selling
first and buying back on the same day is an ordinary trade. A future or an option can be sold
short for as long as it lives, so nothing is taken out for those.

**Charges** are those of cost analysis, an estimate from published rates. An order's charge is
divided over what it opened and closed by value. If the charge of any closed trade in a
currency is not known, every result in that currency is shown before charges: a list in which
some results have charges taken off and others do not would mislead.

**Time of day.** A file may give dates only. The import then dates the trade at the start of
its day, so a trade at exactly midnight has no known time. What needs a time leaves out the
whole of such a day, because what came first on it is not known.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Any, Final
from zoneinfo import ZoneInfo

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, divide

from aadhi_ledger import book
from aadhi_ledger.store import TradeRecord

__all__ = ["METHOD", "MINIMUM_CASES", "NOTICE", "SOON", "Checkup", "Holding", "check"]

SOON: Final = timedelta(hours=1)
"""How soon after a closed trade a new one counts as following it."""
MINIMUM_CASES: Final = 10
"""A comparison with fewer cases on either side shows no figure. It keeps a coincidence or two
from looking like a habit; it does not make ten cases proof of one."""
TOP_INSTRUMENTS: Final = 10
_PLACES: Final = 2
_SHARE_PLACES: Final = 4
_ALLOCATION_PLACES: Final = 12
_ZERO: Final = Decimal(0)
_ZONES: Final = (ZoneInfo("Asia/Kolkata"), UTC)
_SCALING: Final = (book.ActionType.SPLIT, book.ActionType.BONUS)
_GROUPS: Final = (("SAME_DAY", 0), ("UP_TO_7_DAYS", 7), ("UP_TO_30_DAYS", 30), ("OVER_30_DAYS", None))  # fmt: skip

NOTICE: Final = (
    "This describes your past trades as your file lists them. It is not advice, it does not say "
    "why something happened, and past results do not predict future ones."
)
METHOD: Final = (
    "A closed trade is one order that closed something, with everything it closed. What was "
    "bought first is taken to be sold first.",
    "Charges are estimated from published rates. Your contract notes are the authority.",
    "Shares sold that were not bought in the file have no result, because what they cost is "
    "not known.",
    "Splits and bonus issues you recorded are taken into account. Dividends are not included.",
    "Soon after means within one hour, on the same day.",
    f"A comparison is shown only with at least {MINIMUM_CASES} cases on both sides. That a figure "
    "differs does not show that one thing caused the other.",
)

OrderKey = tuple[str, str, str, date]
"""Instrument, side, the broker's order number (or the trade itself), trading day."""


@dataclass(frozen=True, slots=True)
class Holding:
    """One instrument: every imported trade recorded for it, and what changed it since."""

    records: Sequence[TradeRecord]
    actions: Sequence[book.Action] = ()


@dataclass(slots=True)
class _Order:
    key: OrderKey
    currency: str
    at: datetime
    timed: bool
    value: Decimal = _ZERO
    quantity: Decimal = _ZERO
    opened: Decimal = _ZERO
    """Value of the part that opened or added to a position."""
    charge: Decimal | None = None

    def charge_on(self, amount: Decimal) -> Decimal | None:
        if self.charge is None:
            return None
        if self.value == 0:
            return _ZERO
        return divide(self.charge * amount, self.value, _ALLOCATION_PLACES, Rounding.HALF_EVEN)


@dataclass(slots=True)
class _Closed:
    instrument_id: str
    currency: str
    day: date
    at: datetime
    timed: bool
    first_opened: _Order
    gross: Decimal = _ZERO
    charge: Decimal | None = _ZERO
    quantity: Decimal = _ZERO
    days: Decimal = _ZERO
    """Days held times quantity; divided by the quantity at the end."""
    seconds: Decimal | None = _ZERO
    result: Decimal = _ZERO

    @property
    def days_held(self) -> int:
        """The average over the quantity. Anything kept overnight was held at least a day."""
        if self.days == 0:
            return 0
        return max(1, int(divide(self.days, self.quantity, 0, Rounding.HALF_EVEN)))

    @property
    def seconds_held(self) -> Decimal | None:
        if self.seconds is None:
            return None
        return divide(self.seconds, self.quantity, 0, Rounding.HALF_EVEN)


@dataclass(slots=True)
class Checkup:
    """The figures, in the shape of the contract."""

    results: list[dict[str, Any]] = field(default_factory=list)
    left_out: dict[str, int] = field(default_factory=dict)
    orders: int = 0
    first_trade_at: datetime | None = None
    last_trade_at: datetime | None = None
    instruments: set[str] = field(default_factory=set)
    """Every instrument whose trades are in the figures or the counts."""


def _day(record: TradeRecord) -> date:
    return record.trade_date or record.executed_at.astimezone(_ZONES[0]).date()


def _timed(moment: datetime) -> bool:
    return all(moment.astimezone(zone).time() != time(0) for zone in _ZONES)


def _key(record: TradeRecord) -> OrderKey:
    number = record.broker_order_id or record.trade_id
    return (record.instrument_id, record.side.value, number, _day(record))


def _is_contract(record: TradeRecord) -> bool:
    return record.margined or record.settles or record.expiry is not None


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _held_before(
    records: Sequence[TradeRecord], actions: Sequence[book.Action]
) -> tuple[dict[str, Decimal], set[OrderKey]]:
    """How much of each sale was bought before the first trade here, and in which orders."""
    changes = sorted(actions, key=lambda a: a.effective_at)

    def factor_until(position: int, moment: datetime) -> tuple[int, Fraction]:
        factor = Fraction(1)
        while position < len(changes) and changes[position].effective_at <= moment:
            factor *= Fraction(changes[position].numerator, changes[position].denominator)
            position += 1
        return position, factor

    needed, net, scale, position = Fraction(0), Fraction(0), Fraction(1), 0
    for n, record in enumerate(records):
        position, factor = factor_until(position, record.executed_at)
        net, scale = net * factor, scale * factor
        quantity = Fraction(record.quantity)
        net += quantity if record.side is models.Side.BUY else -quantity
        if n + 1 == len(records) or _day(records[n + 1]) != _day(record):
            needed = max(needed, -net / scale)
    if needed == 0:
        return {}, set()
    # Shares are whole where they can be split; without a split the quantity is exact as it is.
    stock = Fraction(math.ceil(needed)) if changes else needed
    taken: dict[str, Decimal] = {}
    orders: set[OrderKey] = set()
    position = 0
    for record in records:
        position, factor = factor_until(position, record.executed_at)
        if factor != 1:
            stock = Fraction(math.floor(stock * factor))
        if record.side is models.Side.SELL and stock > 0:
            part = min(stock, Fraction(record.quantity))
            stock -= part
            taken[record.trade_id] = _decimal(part)
            orders.add(_key(record))
    return taken, orders


def _charges(
    holdings: Iterable[Holding], reports: Sequence[models.TcaReport]
) -> dict[OrderKey, tuple[Decimal, Decimal, Decimal] | None]:
    """The charge, the executed quantity and the executed value cost analysis has for each order. None where it
    says it does not know the charge. An analysis is named after one trade of its order,
    which a correction may have replaced since."""
    by_trade = {r.trade_id: _key(r) for h in holdings for r in h.records}
    found: dict[OrderKey, tuple[Decimal, Decimal, Decimal] | None] = {}
    for report in reports:
        key = by_trade.get(report.subject_id)
        if key is None:
            continue
        known = found.get(key, (_ZERO, _ZERO, _ZERO))
        no_charge = report.cost_source is models.CostSource.NONE
        if known is None or no_charge or report.turnover is None:
            found[key] = None
            continue
        found[key] = (
            known[0] + report.explicit_costs.total,
            known[1] + report.executed_quantity,
            known[2] + report.turnover.amount,
        )
    return found


def _median(values: Sequence[Decimal], places: int = _PLACES) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return _round(ordered[middle], places)
    return divide(ordered[middle - 1] + ordered[middle], 2, places, Rounding.HALF_EVEN)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return divide(sum(values, _ZERO), len(values), _PLACES, Rounding.HALF_EVEN)


def _round(value: Decimal, places: int = _PLACES) -> Decimal:
    return divide(value, 1, places, Rounding.HALF_EVEN)


def check(
    holdings: Sequence[Holding],
    reports: Sequence[models.TcaReport],
    *,
    now: datetime,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Checkup:
    """Describe the trades. ``start`` and ``end`` choose what is described; the pairs of
    purchases and sales are always worked out from the whole history."""
    with book.exact():
        return _check(holdings, reports, now, start, end)


def _check(
    holdings: Sequence[Holding], reports: Sequence[models.TcaReport], now: datetime,
    start: datetime | None, end: datetime | None,
) -> Checkup:  # fmt: skip
    def within(moment: datetime) -> bool:
        return (start is None or moment >= start) and (end is None or moment < end)

    charges = _charges(holdings, reports)
    orders: dict[OrderKey, _Order] = {}
    closed: list[_Closed] = []
    no_purchase: set[OrderKey] = set()
    open_positions = ended = 0
    done = Checkup()
    for holding in holdings:
        superseded = {r.supersedes for r in holding.records if r.supersedes}
        records = sorted(
            (r for r in holding.records if r.trade_id not in superseded),
            key=lambda r: (r.executed_at, r.ordinal, r.trade_id),
        )
        if not records:
            continue
        for record in records:
            order = orders.setdefault(
                _key(record), _Order(_key(record), record.currency, record.executed_at, True)
            )
            order.timed = order.timed and _timed(record.executed_at)
            order.value += record.quantity * record.price * record.multiplier
            order.quantity += record.quantity
            if within(record.executed_at):
                done.instruments.add(record.instrument_id)
        for key in {_key(r) for r in records}:
            known = charges.get(key)
            # An analysis of a part of the order, or of an earlier reading of it, is not its cost.
            if known is not None and known[1:] == (orders[key].quantity, orders[key].value):
                orders[key].charge = known[0]

        contract = any(_is_contract(r) for r in records)
        # A future is described from its purchase to its sale, not day by day.
        counted = (book.ActionType.SETTLEMENT,) if contract else _SCALING
        actions = [a for a in holding.actions if a.type in counted]
        taken: dict[str, Decimal] = {}
        if not contract:
            taken, before = _held_before(records, actions)
            no_purchase |= before
        by_id = {r.trade_id: r for r in records}
        trades = [
            book.Trade(
                trade_id=r.trade_id, instrument_id=r.instrument_id, side=book.Side(r.side.value),
                quantity=left, price=r.price, currency=r.currency, multiplier=r.multiplier,
                executed_at=r.executed_at, funding=book.Funding.BROKER, ordinal=r.ordinal,
                margined=r.margined,
            )
            for r in records
            if (left := r.quantity - taken.get(r.trade_id, _ZERO)) > 0
        ]  # fmt: skip
        replayed = book.replay(trades, book.CostBasis.FIFO, actions)
        for lot in replayed.lots:
            # A future's lot costs nothing in the books, but it is carried at its full value.
            orders[_key(by_id[lot.trade_id])].opened += lot.cost
        if replayed.lots:
            expiry = records[-1].expiry
            if expiry is not None and expiry <= now:
                ended += 1
            else:
                open_positions += 1

        merged: dict[tuple[OrderKey | str, bool], _Closed] = {}
        for closure in replayed.closures:
            opening = by_id[closure.opening_trade_id]
            closing = by_id.get(closure.closing_trade_id)
            opened_for = closure.cost if closure.long else closure.proceeds
            closed_for = closure.proceeds if closure.long else closure.cost
            opener = orders[_key(opening)]
            opener.opened += opened_for
            closing_day = (
                _day(closing) if closing else closure.closed_at.astimezone(_ZONES[0]).date()
            )
            days = (closing_day - _day(opening)).days
            if not contract and not closure.long and days > 0:
                # Less than one share, left over where a split did not come out whole.
                if closing is not None:
                    no_purchase.add(_key(opening))
                continue
            name: OrderKey | str = _key(closing) if closing else closure.closing_trade_id
            # The end of a contract closes it without an order, and its charge is not known.
            closer = orders[_key(closing)] if closing else None
            trade = merged.setdefault(
                (name, closure.long),
                _Closed(closure.instrument_id, closure.currency, closing_day, closure.closed_at,
                        True, opener),
            )  # fmt: skip
            timed = _timed(opening.executed_at) and _timed(closure.closed_at)
            trade.at = max(trade.at, closure.closed_at)
            trade.timed = trade.timed and _timed(closure.closed_at)
            if opener.at < trade.first_opened.at:
                trade.first_opened = opener
            trade.gross += closure.pnl
            paid = (opener.charge_on(opened_for), closer.charge_on(closed_for) if closer else None)
            if trade.charge is None or paid[0] is None or paid[1] is None:
                trade.charge = None
            else:
                trade.charge += paid[0] + paid[1]
            trade.quantity += closure.quantity
            trade.days += days * closure.quantity
            if timed:
                held = Decimal(int((closure.closed_at - closure.opened_at).total_seconds()))
            elif days > 0:
                held = Decimal(days * 86400)
            else:
                trade.seconds = None
            if trade.seconds is not None:
                trade.seconds += held * closure.quantity
        closed += merged.values()

    chosen = [o for o in orders.values() if within(o.at)]
    finished = sorted((c for c in closed if within(c.at)), key=lambda c: (c.at, c.instrument_id))
    done.orders = len(chosen)
    done.first_trade_at = min((o.at for o in chosen), default=None)
    done.last_trade_at = max((o.at for o in chosen), default=None)
    done.left_out = {
        "sales_without_purchase": sum(within(orders[key].at) for key in no_purchase),
        "open_positions": open_positions,
        "ended_contracts": ended,
        "orders_without_time": sum(not o.timed for o in chosen),
    }
    for currency in sorted({c.currency for c in finished}):
        done.results.append(
            _results(
                currency,
                [c for c in finished if c.currency == currency],
                [o for o in chosen if o.currency == currency],
            )
        )
    return done


def _results(currency: str, closed: list[_Closed], orders: list[_Order]) -> dict[str, Any]:
    known = all(c.charge is not None for c in closed)
    for trade in closed:
        trade.result = trade.gross - (trade.charge or _ZERO) if known else trade.gross
    gains = [c for c in closed if c.result > 0]
    losses = [c for c in closed if c.result < 0]
    gross = _round(sum((c.gross for c in closed), _ZERO))
    charges = _round(sum((c.charge or _ZERO for c in closed), _ZERO)) if known else None

    def held(trades: Sequence[_Closed]) -> int | None:
        middle = _median([s for c in trades if (s := c.seconds_held) is not None], 0)
        return None if middle is None else int(middle)

    holding = []
    lowest = -1
    for name, most in _GROUPS:
        inside = [c for c in closed if c.days_held > lowest and (most is None or c.days_held <= most)]  # fmt: skip
        holding.append({"group": name, **_group(inside)})
        lowest = most if most is not None else lowest

    by_instrument: dict[str, list[_Closed]] = defaultdict(list)
    for trade in closed:
        by_instrument[trade.instrument_id].append(trade)
    instruments = [{"instrument_id": i, **_group(trades)} for i, trades in by_instrument.items()]
    instruments.sort(key=lambda row: (-abs(row["result"]), row["instrument_id"]))

    comparisons, soon = _habits(closed, orders)
    return {
        "currency": currency,
        "basis": "AFTER_CHARGES" if known else "BEFORE_CHARGES",
        "trades": len(closed), "gains": len(gains), "losses": len(losses),
        "result_before_charges": gross, "charges": charges,
        "result": gross - (charges or _ZERO),
        "turned_by_charges": sum(c.gross > 0 and c.result <= 0 for c in closed) if known else None,
        "average_gain": _mean([c.result for c in gains]),
        "average_loss": _mean([c.result for c in losses]),
        "largest_gain": _round(max(c.result for c in gains)) if gains else None,
        "largest_loss": _round(min(c.result for c in losses)) if losses else None,
        "median_seconds_held_gains": held(gains), "median_seconds_held_losses": held(losses),
        "holding": holding, "opened_soon_after_loss": soon,
        "instruments": instruments[:TOP_INSTRUMENTS], "instruments_traded": len(instruments),
        "comparisons": comparisons,
    }  # fmt: skip


def _sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


def _group(trades: Sequence[_Closed]) -> dict[str, Any]:
    return {
        "trades": len(trades),
        "gains": sum(c.result > 0 for c in trades),
        "result": _round(sum((c.result for c in trades), _ZERO)),
    }


def _compared(
    habit: str, unit: str, cases: Mapping[bool, list[Decimal]],
    figure: Callable[[Sequence[Decimal]], Decimal | None],
) -> dict[str, Any]:  # fmt: skip
    enough = min(len(cases[True]), len(cases[False])) >= MINIMUM_CASES

    def side(lost: bool) -> dict[str, Any]:
        return {"cases": len(cases[lost]), "value": figure(cases[lost]) if enough else None}

    return {"habit": habit, "unit": unit, "after_loss": side(True), "after_gain": side(False)}


def _habits(
    closed: Sequence[_Closed], orders: Sequence[_Order]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """What was done after a loss beside what was done after a gain, and what became of the
    trades opened soon after a loss."""
    untimed = {o.key[3] for o in orders if not o.timed}
    openings = sorted((o for o in orders if o.opened > 0 and o.key[3] not in untimed), key=lambda o: o.at)  # fmt: skip
    timed = [c for c in closed if c.timed and c.day not in untimed]

    # Keyed by whether the earlier trade, or day, was a loss.
    followed: dict[bool, list[Decimal]] = {True: [], False: []}
    sizes: dict[bool, list[Decimal]] = {True: [], False: []}
    next_day: dict[bool, list[Decimal]] = {True: [], False: []}
    after_loss: set[OrderKey] = set()

    starts = [o.at for o in openings]
    for trade in timed:
        if trade.result == 0:
            continue
        window = openings[bisect_right(starts, trade.at) : bisect_right(starts, trade.at + SOON)]
        window = [o for o in window if o.key[3] == trade.day]
        followed[trade.result < 0].append(Decimal(bool(window)))
        if trade.result < 0:
            after_loss |= {o.key for o in window}

    by_day: dict[date, list[_Closed]] = defaultdict(list)
    for trade in closed:
        by_day[trade.day].append(trade)
    ends = [c.at for c in closed]  # ``closed`` is in order of time
    for order in openings:
        before = bisect_left(ends, order.at)
        if not before:
            continue
        last = closed[before - 1]
        # Which of several was last is not known on a day without times, or at one moment.
        if last.day in untimed or not last.timed:
            signs = {_sign(c.result) for c in by_day[last.day]}
        else:
            signs = {_sign(c.result) for c in closed[bisect_left(ends, last.at) : before]}
        if len(signs) == 1 and signs != {0}:
            sizes[signs == {-1}].append(order.opened)

    per_day: dict[date, int] = defaultdict(int)
    for order in orders:
        per_day[order.key[3]] += 1
    of_day: dict[date, Decimal] = defaultdict(lambda: _ZERO)
    for trade in closed:
        of_day[trade.day] += trade.result
    days = sorted(per_day)
    for day, following in pairwise(days):
        if of_day[day] != 0:
            next_day[of_day[day] < 0].append(Decimal(per_day[following]))

    def share(values: Sequence[Decimal]) -> Decimal | None:
        return divide(sum(values, _ZERO), len(values), _SHARE_PLACES, Rounding.HALF_EVEN)

    soon = None
    if any(o.timed for o in orders):
        soon = {
            "group": "OPENED_SOON_AFTER_LOSS",
            **_group([c for c in closed if c.first_opened.key in after_loss]),
        }
    return [
        _compared("QUICK_REENTRY", "SHARE", followed, share),
        _compared("POSITION_SIZE", "AMOUNT", sizes, _median),
        _compared("ORDERS_NEXT_DAY", "ORDERS", next_day, _mean),
    ], soon
