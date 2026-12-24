"""Comparing the books with a venue or broker statement (V3-12.02).

The statement is data the caller gives: the executions of a period and, when it has them,
the holdings and cash at the end of the period. ``compare`` lists every difference. It is
pure: it changes nothing, and nothing is adjusted to make the two sides agree.

Executions are paired by the venue's execution ID. A trade the books hold without such an
ID (a tradebook file does not always carry one) is paired with a statement row that is the
same in instrument, side, quantity, price and time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.money import to_wire

from aadhi_ledger.store import TradeRecord

__all__ = ["Books", "Comparison", "Outside", "compare", "execution_id", "outside"]

_ZERO: Final = Decimal(0)


def execution_id(record: TradeRecord) -> str | None:
    """The venue's ID of a trade in the books, when the ledger was given one."""
    if record.natural_key:
        return record.natural_key.split("|", 2)[2]
    return record.broker_trade_id


@dataclass(frozen=True, slots=True)
class Books:
    """What the ledger holds for the statement's venue and period."""

    trades: Sequence[TradeRecord]
    """Trades of the period that count, oldest first."""
    positions: Mapping[str, Decimal]
    """Quantity of every instrument at the end of the period."""
    cash: Mapping[str, Decimal] | None
    """Cash of every currency at the end of the period; None when cash is not tracked."""


@dataclass(frozen=True, slots=True)
class Comparison:
    breaks: list[dict[str, Any]]
    compared: list[str]
    matched: int


def _text(value: Decimal) -> str:
    # Without trailing zeros, so that equal figures read the same.
    return to_wire(value.normalize())


def _plain(value: Decimal) -> Decimal:
    """The same number without trailing zeros and without an exponent."""
    return Decimal(_text(value))


def _break(kind: str, detail: str, **fields: Any) -> dict[str, Any]:
    return {
        "kind": kind, "instrument_id": None, "venue_execution_id": None, "trade_id": None,
        "field": None, "ledger": None, "statement": None, "detail": detail,
    } | fields  # fmt: skip


def _same_time(mine: datetime, theirs: datetime) -> bool:
    """A statement usually prints whole seconds while a fill carries a fraction: a time
    given without a fraction is compared to the second, one with a fraction exactly."""
    if theirs.microsecond == 0:
        return mine.replace(microsecond=0) == theirs
    return mine == theirs


def _same(mine: TradeRecord, theirs: models.StatementTrade) -> bool:
    return (
        mine.instrument_id == theirs.instrument_id
        and mine.side is theirs.side
        and mine.quantity == theirs.quantity
        and mine.price == theirs.price.amount
        and mine.currency == theirs.price.currency
        and _same_time(mine.executed_at, theirs.executed_at)
    )


def _differences(mine: TradeRecord, theirs: models.StatementTrade) -> list[dict[str, Any]]:
    pairs: list[tuple[str, str, str]] = []
    if mine.instrument_id != theirs.instrument_id:
        pairs.append(("instrument_id", mine.instrument_id, theirs.instrument_id))
    if mine.side is not theirs.side:
        pairs.append(("side", mine.side.value, theirs.side.value))
    if mine.quantity != theirs.quantity:
        pairs.append(("quantity", _text(mine.quantity), _text(theirs.quantity)))
    if mine.price != theirs.price.amount:
        pairs.append(("price", _text(mine.price), _text(theirs.price.amount)))
    if mine.currency != theirs.price.currency:
        pairs.append(("currency", mine.currency, theirs.price.currency))
    if not _same_time(mine.executed_at, theirs.executed_at):
        pairs.append(("executed_at", mine.executed_at.isoformat(), theirs.executed_at.isoformat()))
    if theirs.fees is not None:
        fees = sum((amount for _, amount in mine.fees), _ZERO)
        if fees != theirs.fees.amount or (fees != 0 and mine.currency != theirs.fees.currency):
            pairs.append(
                (
                    "fees",
                    f"{_text(fees)} {mine.currency}",
                    f"{_text(theirs.fees.amount)} {theirs.fees.currency}",
                )
            )
    return [
        _break(
            "TRADE_DIFFERS",
            f"The books have {field} {ledger}; the statement has {statement}.",
            instrument_id=mine.instrument_id, venue_execution_id=theirs.venue_execution_id,
            trade_id=mine.trade_id, field=field, ledger=ledger, statement=statement,
        )
        for field, ledger, statement in pairs
    ]  # fmt: skip


def _describe(side: str, quantity: Decimal, price: Decimal, currency: str, at: datetime) -> str:
    return f"{side} {_text(quantity)} at {_text(price)} {currency} on {at.isoformat()}"


def compare(statement: models.VenueStatement, books: Books) -> Comparison:
    """Every difference between the statement and the books, trades first."""
    breaks: list[dict[str, Any]] = []
    matched = 0

    # -- executions -----------------------------------------------------------------
    listed: dict[str, models.StatementTrade] = {}
    for row in statement.trades:
        if row.venue_execution_id in listed:
            breaks.append(
                _break(
                    "DUPLICATE_IN_STATEMENT",
                    f"The statement lists execution {row.venue_execution_id} more than once.",
                    instrument_id=row.instrument_id, venue_execution_id=row.venue_execution_id,
                    statement=_describe(
                        row.side.value, row.quantity, row.price.amount, row.price.currency,
                        row.executed_at,
                    ),
                )
            )  # fmt: skip
        else:
            listed[row.venue_execution_id] = row

    unpaired: list[TradeRecord] = []
    for record in books.trades:
        key = execution_id(record)
        theirs = listed.pop(key, None) if key is not None else None
        if theirs is None:
            unpaired.append(record)
            continue
        matched += 1
        breaks += _differences(record, theirs)

    # What has no partner by ID is paired when it is the same in every other respect.
    for record in unpaired:
        twin = (
            next((key for key, row in listed.items() if _same(record, row)), None)
            if execution_id(record) is None
            else None
        )
        if twin is not None:
            theirs = listed.pop(twin)
            matched += 1
            if theirs.fees is not None:
                breaks += [b for b in _differences(record, theirs) if b["field"] == "fees"]
            continue
        breaks.append(
            _break(
                "TRADE_NOT_IN_STATEMENT",
                "The books have a trade in the period that the statement does not list.",
                instrument_id=record.instrument_id, venue_execution_id=execution_id(record),
                trade_id=record.trade_id,
                ledger=_describe(
                    record.side.value, record.quantity, record.price, record.currency,
                    record.executed_at,
                ),
            )
        )  # fmt: skip
    for row in listed.values():
        breaks.append(
            _break(
                "TRADE_NOT_IN_LEDGER",
                "The statement lists an execution that the books do not have.",
                instrument_id=row.instrument_id, venue_execution_id=row.venue_execution_id,
                statement=_describe(
                    row.side.value, row.quantity, row.price.amount, row.price.currency,
                    row.executed_at,
                ),
            )
        )  # fmt: skip

    compared = ["TRADES"]

    # -- holdings -------------------------------------------------------------------
    if statement.positions is not None:
        compared.append("POSITIONS")
        stated: dict[str, Decimal] = {}
        for holding in statement.positions:
            stated[holding.instrument_id] = (
                stated.get(holding.instrument_id, _ZERO) + holding.quantity
            )
        for instrument_id in sorted(books.positions.keys() | stated.keys()):
            mine, theirs_q = books.positions.get(instrument_id, _ZERO), stated.get(instrument_id, _ZERO)  # fmt: skip
            if mine != theirs_q:
                breaks.append(
                    _break(
                        "POSITION_DIFFERS",
                        f"The books hold {_text(mine)}; the statement shows {_text(theirs_q)}.",
                        instrument_id=instrument_id, field="quantity", ledger=_text(mine),
                        statement=_text(theirs_q),
                    )
                )  # fmt: skip

    # -- cash -----------------------------------------------------------------------
    if statement.cash is not None and books.cash is not None:
        compared.append("CASH")
        balances: dict[str, Decimal] = {}
        for money in statement.cash:
            balances[money.currency] = balances.get(money.currency, _ZERO) + money.amount
        for currency in sorted(books.cash.keys() | balances.keys()):
            mine, theirs_c = books.cash.get(currency, _ZERO), balances.get(currency, _ZERO)
            if mine != theirs_c:
                breaks.append(
                    _break(
                        "CASH_DIFFERS",
                        f"The books have {_text(mine)} {currency}; the statement shows "
                        f"{_text(theirs_c)} {currency}.",
                        field=currency, ledger=_text(mine), statement=_text(theirs_c),
                    )
                )  # fmt: skip

    return Comparison(breaks, compared, matched)


# -- activity outside the platform ------------------------------------------------------

_TRADE_BREAKS: Final = frozenset(
    {"TRADE_NOT_IN_LEDGER", "TRADE_NOT_IN_STATEMENT", "TRADE_DIFFERS", "DUPLICATE_IN_STATEMENT"}
)


@dataclass(frozen=True, slots=True)
class Outside:
    """Something the statement shows that the platform did not do."""

    key: str
    """The same for the same activity in every statement that shows it."""
    kind: str  # TRADE, DEPOSIT, WITHDRAWAL or HOLDING_CHANGE
    case_kind: str
    detail: str
    instrument_id: str | None = None
    venue_execution_id: str | None = None
    side: models.Side | None = None
    quantity: Decimal | None = None
    price: models.Money | None = None
    amount: models.Money | None = None
    occurred_at: datetime | None = None


def outside(statement: models.VenueStatement, breaks: Sequence[Mapping[str, Any]]) -> list[Outside]:
    """The differences that can only be activity outside the platform.

    An execution the books do not have is a trade made elsewhere. A cash or holding
    difference is called a deposit, a withdrawal or a holding change only when every trade
    agrees: otherwise it may simply follow from the trade differences, and it stays an
    ordinary break."""
    rows = {row.venue_execution_id: row for row in reversed(statement.trades)}
    found: list[Outside] = []
    trades_agree = not any(b["kind"] in _TRADE_BREAKS for b in breaks)
    end = statement.period_end.isoformat()
    for b in breaks:
        if b["kind"] == "TRADE_NOT_IN_LEDGER":
            row = rows[b["venue_execution_id"]]
            found.append(
                Outside(
                    key=f"TRADE|{statement.venue}|{row.venue_execution_id}", kind="TRADE",
                    case_kind="UNKNOWN_FILL",
                    detail=f"The statement of {statement.venue} lists execution "
                    f"{row.venue_execution_id}, which the platform did not make or record.",
                    instrument_id=row.instrument_id, venue_execution_id=row.venue_execution_id,
                    side=row.side, quantity=row.quantity, price=row.price,
                    occurred_at=row.executed_at,
                )
            )  # fmt: skip
        elif b["kind"] == "CASH_DIFFERS" and trades_agree:
            change = _plain(Decimal(b["statement"]) - Decimal(b["ledger"]))
            kind = "DEPOSIT" if change > 0 else "WITHDRAWAL"
            currency = b["field"]
            found.append(
                Outside(
                    key=f"{kind}|{statement.venue}|{currency}|{end}|{_text(abs(change))}",
                    kind=kind, case_kind="CASH_MISMATCH",
                    detail=f"Every trade agrees, yet the statement shows {_text(abs(change))} "
                    f"{currency} {'more' if change > 0 else 'less'} cash than the books: "
                    f"money was {'paid in' if change > 0 else 'taken out'} outside the platform.",
                    amount=models.Money(amount=abs(change), currency=currency),
                )
            )  # fmt: skip
        elif b["kind"] == "POSITION_DIFFERS" and trades_agree:
            change = _plain(Decimal(b["statement"]) - Decimal(b["ledger"]))
            found.append(
                Outside(
                    key=f"HOLDING_CHANGE|{statement.venue}|{b['instrument_id']}|{end}|{_text(change)}",
                    kind="HOLDING_CHANGE", case_kind="POSITION_MISMATCH",
                    detail=f"Every trade agrees, yet the statement holds {_text(abs(change))} "
                    f"{'more' if change > 0 else 'fewer'} than the books: the holding changed "
                    "outside the platform, for example by a transfer.",
                    instrument_id=b["instrument_id"], quantity=change,
                )
            )  # fmt: skip
    return found
