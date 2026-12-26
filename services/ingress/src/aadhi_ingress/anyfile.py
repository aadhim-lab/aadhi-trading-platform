"""Reading a trade file of any broker, with a mapping that says which column is which.

Two steps. ``read_columns`` finds the row of headings and suggests what each column means, by
fixed rules on the headings alone. A person checks that and sends it back as an
``ImportMapping``; ``read_mapped`` then turns the rows into the same normalised trades as a
Zerodha tradebook. Nothing is guessed on the way: a date that can be read two ways is refused
until the person says which way, and prices are in rupees.

The file is untrusted. It is opened by the same reader as a tradebook, with the same limits.

The business key that recognises a trade again is made from the text of the file, not from how
the text was read: the broker, the trade number and the date as written, or the whole row when
there is no trade number. So importing a file again with a corrected mapping corrects the
trades already recorded instead of adding them a second time.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from aadhi_adapter_zerodha import (
    FileRejected,
    Limits,
    TradebookFile,
    TradebookRow,
    cell_text,
    read_table,
)
from aadhi_contracts import models
from aadhi_contracts.base import format_decimal
from aadhi_sdk.canonical import sha256_hex

__all__ = ["GENERIC", "identity", "read_columns", "read_mapped"]

F = models.ImportField
Order = models.ImportDateOrder
GENERIC: Final = models.ImportSource.GENERIC_CSV
_WORKBOOK: Final = b"PK\x03\x04"
_HEADER_ROWS = 40
_SAMPLES = 3

# Headings, in small letters and without signs, in the order in which they are preferred.
_HEADINGS: Final = {
    F.ISIN: ("isin", "isincode", "isinno", "isinnumber"),
    F.SYMBOL: (
        "symbol", "tradingsymbol", "tradesymbol", "scripsymbol", "scripname", "scrip", "stocksymbol",
        "stockname", "stock", "scripcode", "securityname", "security", "instrument", "companyname",
        "company", "ticker", "market", "pair", "coin",
    ),
    F.EXCHANGE: ("exchange", "exch", "exchangename", "exchangesegment", "venue"),
    F.SIDE: (
        "tradetype", "buysell", "side", "transactiontype", "type", "action", "buyorsell", "bs",
        "ordertype", "ordersside", "orderside", "transaction",
    ),
    F.QUANTITY: (
        "quantity", "qty", "tradedquantity", "tradequantity", "tradedqty", "tradeqty", "filledqty",
        "executedqty", "executedquantity", "filledquantity", "shares", "noofshares", "volume",
    ),
    F.PRICE: (
        "price", "tradeprice", "tradedprice", "executedprice", "executionprice", "avgprice",
        "averageprice", "rate", "pricepershare", "pricepercoin", "marketrate", "grossrate",
    ),
    F.EXECUTED_AT: (
        "orderexecutiontime", "executiontime", "executiondateandtime", "executiondatetime",
        "tradedatetime", "tradedateandtime", "datetime", "dateandtime", "timestamp", "executedat",
        "createdat", "filltime",
    ),
    F.TRADE_DATE: ("tradedate", "date", "transactiondate", "orderdate", "executiondate"),
    F.TRADE_TIME: ("tradetime", "time", "tradedtime", "ordertime"),
    F.TRADE_ID: ("tradeid", "tradeno", "tradenumber", "tradenum", "fillid", "executionid"),
    F.ORDER_ID: ("orderid", "orderno", "ordernumber", "exchangeorderid", "exchangeorderno"),
}  # fmt: skip
_BUY = {"buy", "b", "bought", "purchase", "purchased"}
_SELL = {"sell", "s", "sold", "sale"}
_MONTHS = {
    name: n + 1
    for n, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
    )
}
_WHEN = re.compile(
    r"(?P<a>\d{1,4})[-/. ](?P<b>\d{1,2}|[A-Za-z]{3,9})[-/. ,]+(?P<c>\d{4}|\d{1,2})"
    r"(?:[T ,]+(?P<time>\d{1,2}:.*))?",
    re.ASCII,
)
_CLOCK = re.compile(
    r"(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2})(?:\.\d{1,9})?)? ?(?P<half>[AaPp]\.?[Mm]\.?)?"
    r" ?(?P<zone>Z|[+-]\d{2}:?\d{2}|IST|UTC|GMT)?",
    re.ASCII,
)
_MONEY = re.compile(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)(?:\s*inr)?", re.IGNORECASE | re.ASCII)  # fmt: skip


def _plain(heading: str) -> str:
    return re.sub(r"[^a-z]", "", re.sub(r"\(.*?\)", "", heading.lower()))


def _suggest(headings: Sequence[str]) -> dict[models.ImportField, int]:
    """What each heading names, by the lists above. A column stands for one thing only."""
    names = [_plain(heading) for heading in headings]
    found: dict[models.ImportField, int] = {}
    for field, words in _HEADINGS.items():
        for word in words:
            if word in names and (at := names.index(word)) not in found.values():
                found[field] = at
                break
    if F.EXECUTED_AT in found:
        found.pop(F.TRADE_TIME, None)
    return found


def _filled(table: Sequence[Sequence[Any]], start: int) -> list[tuple[int, list[str]]]:
    """The rows after ``start`` that hold anything, with their number in the file."""
    rows = ((n, [cell_text(cell) for cell in row]) for n, row in enumerate(table[start:], start + 1))  # fmt: skip
    return [(n, cells) for n, cells in rows if any(cells)]


def _open(data: bytes, source: models.ImportSource, limits: Limits) -> list[list[Any]]:
    if source is not GENERIC:
        raise FileRejected(f"{source.value} is read without a mapping.")
    return read_table(data, workbook=data.startswith(_WORKBOOK), limits=limits)


# -- dates ----------------------------------------------------------------------------


def _date(text: str, order: models.ImportDateOrder | None) -> tuple[date, str] | None:
    """The date and what follows it. None when it is no date, or could be two."""
    match = _WHEN.fullmatch(text)
    if match is None:
        return None
    first, middle, last = match["a"], match["b"], match["c"]
    named = _MONTHS.get(middle[:3].lower()) if middle[0].isalpha() else None
    if middle[0].isalpha() and named is None:
        return None
    if len(first) == 4:
        year, month, day = int(first), named or int(middle), int(last)
    elif len(first) == 3:
        return None
    else:
        year = int(last) if len(last) == 4 else 2000 + int(last)
        if named:
            month, day = named, int(first)
        else:
            order = order or _shows(text)
            if order is None:
                return None
            pair = (int(first), int(middle))
            day, month = pair if order is Order.DAY_FIRST else pair[::-1]
    try:
        return date(year, month, day), match["time"] or ""
    except ValueError:
        return None


def _shows(text: str) -> models.ImportDateOrder | None:
    """The order a date shows by itself: the 25th cannot be a month."""
    match = _WHEN.fullmatch(text)
    if match is None or len(match["a"]) > 2 or not match["b"].isdigit():
        return None
    first, second = int(match["a"]), int(match["b"])
    if first == second or (first <= 12) == (second <= 12):
        return None
    return Order.DAY_FIRST if first > 12 else Order.MONTH_FIRST


def _readable_twice(text: str) -> bool:
    match = _WHEN.fullmatch(text)
    if match is None or len(match["a"]) > 2 or not match["b"].isdigit():
        return False
    return match["a"].lstrip("0") != match["b"].lstrip("0") and _shows(text) is None


def _clock(text: str) -> tuple[time, str] | None:
    match = _CLOCK.fullmatch(text.strip())
    if match is None:
        return None
    hour, half = int(match["h"]), (match["half"] or "")[:1].lower()
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "p" else 0)
    try:
        return time(hour, int(match["m"]), int(match["s"] or 0)), match["zone"] or ""
    except ValueError:
        return None


def _zone(name: str, default: ZoneInfo) -> Any:
    if not name:
        return default
    if name == "IST":
        return ZoneInfo("Asia/Kolkata")
    if name in ("Z", "UTC", "GMT"):
        return UTC
    return datetime.strptime(name.replace(":", ""), "%z").tzinfo


# -- step one: the columns ------------------------------------------------------------


def read_columns(
    data: bytes, source: models.ImportSource, limits: Limits | None = None
) -> models.ImportFileColumns:
    limits = limits or Limits()
    table = _open(data, source, limits)
    best: tuple[int, int, dict[models.ImportField, int]] | None = None
    for index, record in enumerate(table[:_HEADER_ROWS]):
        headings = [cell_text(cell) for cell in record]
        if sum(any(c.isalpha() for c in heading) for heading in headings) < 4:
            continue
        found = _suggest(headings)
        if best is None or len(found) > best[0]:
            best = (len(found), index, found)
    if best is None:
        raise FileRejected("No row of column headings was found in this file.")
    _, at, found = best
    headings = [cell_text(cell) for cell in table[at]]
    if len(headings) > limits.max_columns:
        raise FileRejected("The file has too many columns.")
    if any(len(heading) > limits.max_cell_chars for heading in headings):
        raise FileRejected("A column heading is too long.")
    rows = _filled(table, at + 1)
    if len(rows) > limits.max_rows:
        raise FileRejected(f"The file has more than {limits.max_rows} rows.")

    def values(column: int) -> list[str]:
        return [cells[column] for _, cells in rows if column < len(cells) and cells[column]]

    dated = found.get(F.EXECUTED_AT, found.get(F.TRADE_DATE))
    dates = [] if dated is None else values(dated)
    shown = {order for text in dates if (order := _shows(text)) is not None}
    order = shown.pop() if len(shown) == 1 else None
    return models.ImportFileColumns(
        header_row=at + 1,
        rows_total=len(rows),
        columns=[
            models.ImportFileColumn(
                column=n + 1,
                name=heading,
                samples=[value[:60] for value in values(n)[:_SAMPLES]],
            )
            for n, heading in enumerate(headings)
            if heading or values(n)
        ],
        suggested=[
            models.ImportColumnChoice(field=field, column=n + 1, name=headings[n])
            for field, n in found.items()
        ],
        date_order=order,
        date_order_unclear=order is None and any(_readable_twice(text) for text in dates),
    )


# -- step two: the trades -------------------------------------------------------------


def identity(mapping: models.ImportMapping | None) -> str:
    """What a file's trades are recognised by. Two readings of one file must agree on it, or
    the second would add every trade again."""
    if mapping is None:
        return "ZERODHA"
    number = next((c.column for c in mapping.columns if c.field is F.TRADE_ID), None)
    return f"{_broker(mapping)}|{number or '-'}"


def _broker(mapping: models.ImportMapping) -> str:
    return " ".join(mapping.broker.upper().replace("|", " ").split())


def _checked(mapping: models.ImportMapping) -> tuple[dict[models.ImportField, int], ZoneInfo]:
    """The columns by what they hold. Raises ``FileRejected`` when the mapping cannot work."""
    columns = {choice.field: choice.column - 1 for choice in mapping.columns}
    if len(columns) != len(mapping.columns) or len(set(columns.values())) != len(columns):
        raise FileRejected("Each column can stand for one thing only.")
    missing = [
        name
        for field, name in (
            (F.SIDE, "buy or sell"), (F.QUANTITY, "the quantity"), (F.PRICE, "the price"),
        )
        if field not in columns
    ]  # fmt: skip
    if F.SYMBOL not in columns:
        missing.insert(0, "the symbol")
    if F.EXECUTED_AT not in columns and F.TRADE_DATE not in columns:
        missing.append("the date")
    if F.EXCHANGE not in columns and not (mapping.exchange or "").strip():
        missing.append("the exchange")
    if missing:
        raise FileRejected("Choose the column for " + ", ".join(missing) + ".")
    if not _broker(mapping):
        raise FileRejected("Say whose file this is.")
    try:
        return columns, ZoneInfo(mapping.time_zone)
    except (KeyError, ValueError, OSError):
        raise FileRejected("The time zone is not known.") from None


def _exchange(text: str) -> str:
    """NSE and BSE in the ways files write them; any other name as it stands."""
    name = " ".join(text.upper().split())
    for known in ("NSE", "BSE"):
        if re.match(rf"{known}(?:[ _-]?(?:EQ|CM|CASH|EQUITY))?$", name):
            return known
    return name


def _symbol(text: str, exchange: str) -> str:
    name = " ".join(text.upper().split())
    if exchange in ("NSE", "BSE"):
        name = re.sub(r"(?:-(?:EQ|BE)|\.(?:NS|BO))$", "", name)
    return name


def _number(text: str) -> Decimal | None:
    match = _MONEY.fullmatch(text.strip())
    return Decimal(match[1].replace(",", "")) if match else None


def read_mapped(
    data: bytes,
    source: models.ImportSource,
    mapping: models.ImportMapping,
    limits: Limits | None = None,
    *,
    now: datetime | None = None,
) -> TradebookFile:
    """The trades of a file, read by its mapping. Raises ``FileRejected`` for a whole file."""
    limits = limits or Limits()
    now = now or datetime.now(UTC)
    columns, zone = _checked(mapping)
    table = _open(data, source, limits)
    headings = [cell_text(cell) for cell in table[mapping.header_row - 1]] if len(table) >= mapping.header_row else []  # fmt: skip
    if len(headings) > limits.max_columns:
        raise FileRejected("The file has too many columns.")
    for choice in mapping.columns:
        if choice.column > len(headings) or headings[choice.column - 1] != choice.name:
            raise FileRejected(
                f'Column {choice.column} is not headed "{choice.name[:60]}" in this file. '
                "Choose the columns again."
            )
    records = _filled(table, mapping.header_row)
    if len(records) > limits.max_rows:
        raise FileRejected(f"The file has more than {limits.max_rows} rows.")

    broker, isins = _broker(mapping), {k.upper(): v.root for k, v in (mapping.isins or {}).items()}
    rows: list[TradebookRow] = []
    issues: list[models.ImportIssue] = []
    seen: Counter[str] = Counter()
    invalid = 0

    def note(row: int, kind: str, message: str) -> None:
        if len(issues) < limits.max_issues:
            issues.append(
                models.ImportIssue.model_validate({"row": row, "kind": kind, "message": message})
            )

    for number, cells in records:

        def cell(field: models.ImportField, cells: list[str] = cells) -> str:
            at = columns.get(field)
            return cells[at] if at is not None and at < len(cells) else ""

        if any(len(value) > limits.max_cell_chars for value in cells):
            invalid += 1
            note(number, "INVALID_VALUE", "A cell is too long.")
            continue
        when = cell(F.EXECUTED_AT) or cell(F.TRADE_DATE)
        # Counted before the row is judged, so that a row keeps its key when an earlier one
        # becomes readable or unreadable by a corrected mapping.
        raw = sha256_hex(cells)
        seen[raw] += 1
        required = {
            "the symbol": cell(F.SYMBOL), "buy or sell": cell(F.SIDE),
            "the quantity": cell(F.QUANTITY), "the price": cell(F.PRICE), "the date": when,
            "the exchange": cell(F.EXCHANGE) or (mapping.exchange or "").strip(),
        }  # fmt: skip
        if missing := [name for name, value in required.items() if not value]:
            invalid += 1
            note(number, "MISSING_FIELD", "Missing: " + ", ".join(missing) + ".")
            continue

        problems = []
        word = cell(F.SIDE).lower()
        side = models.Side.BUY if word in _BUY else models.Side.SELL if word in _SELL else None
        if side is None:
            problems.append("the row does not say buy or sell")
        amount = cell(F.QUANTITY)
        if side is models.Side.SELL:
            amount = amount.removeprefix("-")  # some files write what was sold as a minus
        quantity, price = _number(amount), _number(cell(F.PRICE))
        if quantity is None or quantity <= 0:
            problems.append("the quantity must be a positive number")
        if price is None or price <= 0:
            problems.append("the price must be a positive number in rupees")
        executed, exact, problem = _executed(when, cell(F.TRADE_TIME), mapping.date_order, zone)
        if problem:
            problems.append(problem)
        elif executed and executed > now + timedelta(days=1):
            problems.append("the date is in the future")
        if problems or side is None or quantity is None or price is None or executed is None:
            invalid += 1
            text = "; ".join(problems)
            note(number, "INVALID_VALUE", text[:1].upper() + text[1:] + ".")
            continue

        exchange = _exchange(required["the exchange"])
        symbol = _symbol(cell(F.SYMBOL), exchange)
        isin = cell(F.ISIN).upper() or isins.get(symbol)
        trade_id, order_id = cell(F.TRADE_ID) or None, cell(F.ORDER_ID) or None
        if trade_id:
            key = f"FILE|{broker}|{when}|{trade_id}"
            if seen[key]:
                invalid += 1
                note(
                    number, "INVALID_VALUE",
                    f"Trade number {trade_id} appears more than once on one date. If the column "
                    "holds order numbers, choose it as the order number.",
                )  # fmt: skip
                continue
            seen[key] += 1
        else:
            key = f"FILE|{broker}|~{raw}|{seen[raw]}"
        if not exact:
            note(
                number, "AMBIGUOUS_TIMESTAMP",
                "No time of day; the trade is dated at the start of its day.",
            )  # fmt: skip
        rows.append(
            TradebookRow(
                row=number, exchange=exchange, symbol=symbol, isin=isin, segment=None, series=None,
                side=side, quantity=quantity, price=price, currency="INR", executed_at=executed,
                timestamp_is_exact=exact, trade_id=trade_id, order_id=order_id, expiry_date=None,
                row_sha256=sha256_hex({
                    "exchange": exchange, "symbol": symbol, "isin": isin, "side": side.value,
                    "quantity": format_decimal(quantity.normalize()),
                    "price": format_decimal(price.normalize()),
                    "executed_at": executed.isoformat(), "trade_id": trade_id, "order_id": order_id,
                }),
                business_key=key,
            )
        )  # fmt: skip
    return TradebookFile(hashlib.sha256(data).hexdigest(), rows, issues, len(records), invalid)


def _executed(
    when: str, clock: str, order: models.ImportDateOrder | None, zone: ZoneInfo
) -> tuple[datetime | None, bool, str | None]:
    """The moment of a trade, whether its time of day is known, and what is wrong with it."""
    if order is None and _readable_twice(when):
        return None, False, "the date can be read with the day or the month first; say which"
    dated = _date(when, order)
    if dated is None:
        return None, False, "the date cannot be read"
    day, rest = dated
    text = clock or rest
    if not text or (not clock and text == "00:00:00"):  # a spreadsheet writes a bare date so
        return datetime.combine(day, time(0), tzinfo=zone).astimezone(UTC), False, None
    read = _clock(text)
    if read is None:
        return None, False, "the time cannot be read"
    return datetime.combine(day, read[0], tzinfo=_zone(read[1], zone)).astimezone(UTC), True, None
