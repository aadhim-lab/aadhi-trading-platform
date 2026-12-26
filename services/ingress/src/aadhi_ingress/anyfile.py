"""Reading a trade file of any broker, with a mapping that says which column is which.

Two steps. ``read_columns`` finds the row of headings and suggests what each column means, by
fixed rules on the headings alone. A person checks that and sends it back as an
``ImportMapping``; ``read_mapped`` then turns the rows into the same normalised trades as a
Zerodha tradebook. Nothing is guessed on the way: a date that can be read two ways is refused
until the person says which way, and prices are in rupees.

The file is untrusted. It is opened by the same reader as a tradebook, with the same limits.

The business key that recognises a trade again is made from the whole row as the file holds
it, and from nothing a person chose. So whatever was wrong in a mapping, importing the file
again with a corrected one corrects the trades already recorded instead of adding them a
second time. A trade that another file writes differently is found by its trade number
(``service.py``).
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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

__all__ = ["GENERIC", "MappedFile", "read_columns", "read_mapped"]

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
    # What was filled before what was ordered: an order book has both.
    F.QUANTITY: (
        "filledqty", "filledquantity", "executedqty", "executedquantity", "tradedqty",
        "tradedquantity", "tradeqty", "tradequantity", "quantity", "qty", "shares", "noofshares",
        "volume",
    ),
    F.PRICE: (
        "executedprice", "executionprice", "tradedprice", "tradeprice", "avgprice",
        "averageprice", "avgtradedprice", "averagetradedprice", "price", "rate", "pricepershare",
        "pricepercoin", "marketrate", "grossrate",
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
    F.STATUS: ("status", "orderstatus", "tradestatus", "state"),
}  # fmt: skip
_BUY = {"buy", "b", "bought", "purchase", "purchased"}
_SELL = {"sell", "s", "sold", "sale"}
_DONE = {
    "complete", "completed", "executed", "filled", "fullyfilled", "traded", "success",
    "successful", "settled",
}  # fmt: skip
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
# Commas in groups as they are written in India (12,34,567) or elsewhere (1,234,567). Any other
# comma may be a decimal one, so 2331,50 is refused and not read as 233150.
_MONEY = re.compile(
    r"(?:₹|rs\.?|inr)?\s*((?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3}|\d+)(?:\.\d+)?|\.\d+)(?:\s*inr)?",
    re.IGNORECASE | re.ASCII,
)
_FOREIGN = re.compile(r"USDT|USDC|BUSD|FDUSD|TUSD|USD|EUR|GBP|\$|€|£")
_FOREIGN_PAIR = re.compile(
    r".*[A-Z0-9][-/_: ]?(USDT|USDC|BUSD|FDUSD|TUSD|USD|EUR|GBP)|.*[-/_:](BTC|ETH|BNB)"
)
_OLDEST = date(1990, 1, 1)
# A two-digit year that gives a date before this, where the year could stand first and give a
# later one, is more likely read the wrong way round.
_UNLIKELY = 2015


@dataclass(frozen=True, slots=True)
class MappedFile(TradebookFile):
    refused: Mapping[str, int]
    """The business keys of the rows that could not be read, with their row numbers."""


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


def _readings(text: str) -> tuple[dict[models.ImportDateOrder, date], str] | None:
    """What a date is in each order it can be read in, and the text after it. A date that
    starts with a four-digit year is the same in all of them. None when it is no date."""
    match = _WHEN.fullmatch(text)
    if match is None:
        return None
    first, middle, last = match["a"], match["b"], match["c"]
    named = _MONTHS.get(middle[:3].lower()) if middle[0].isalpha() else None
    if (middle[0].isalpha() and named is None) or len(first) == 3:
        return None
    short = len(last) != 4
    month = named or int(middle)
    parts: dict[models.ImportDateOrder, tuple[int, int, int]] = {}
    if len(first) == 4:
        parts = dict.fromkeys(Order, (int(first), month, int(last)))
    else:
        year = 2000 + int(last) if short else int(last)
        parts[Order.DAY_FIRST] = (year, month, int(first))
        if not named:
            parts[Order.MONTH_FIRST] = (year, int(first), int(middle))
        if short and len(first) == 2:
            parts[Order.YEAR_FIRST] = (2000 + int(first), month, int(last))
    found = {}
    for order, ymd in parts.items():
        try:
            if (day := date(*ymd)) >= _OLDEST:
                found[order] = day
        except ValueError:
            continue
    return found, match["time"] or ""


_TWO_WAYS = "the date can be read in more than one order; say which of day, month and year is first"


def _date(text: str, order: models.ImportDateOrder | None) -> tuple[date, str] | str:
    """The date and what follows it, or what is wrong with it. Nothing is guessed."""
    read = _readings(text)
    if read is None or not read[0]:
        return "the date cannot be read"
    found, rest = read
    if order is None:
        if _month_is_named(text) and Order.DAY_FIRST in found:
            order = Order.DAY_FIRST  # 03-Nov-26 is written in this order everywhere
        elif len(set(found.values())) > 1 or _short_year(text):
            return _TWO_WAYS
        else:
            order = next(iter(found))
    elif _month_is_named(text) and order is Order.MONTH_FIRST:
        order = Order.DAY_FIRST
    if order not in found:
        return "the date cannot be read in the order that was chosen"
    day, turned = found[order], found.get(Order.YEAR_FIRST)
    if day.year < _UNLIKELY and turned is not None and turned > day:
        return f"the date would be in {day.year}; if the year comes first, choose that"
    return day, rest


def _month_is_named(text: str) -> bool:
    match = _WHEN.fullmatch(text)
    return match is not None and match["b"].isalpha()


def _short_year(text: str) -> bool:
    match = _WHEN.fullmatch(text)
    return match is not None and len(match["a"]) < 3 and len(match["c"]) < 3


def _shows(text: str) -> models.ImportDateOrder | None:
    """The order a date shows by itself: the 25th cannot be a month."""
    read = _readings(text)
    if read is None or _month_is_named(text) or len(read[0]) != 1 or _short_year(text):
        return None
    return next(iter(read[0]))


def _readable_twice(text: str) -> bool:
    return _date(text, None) == _TWO_WAYS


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
    try:
        return datetime.strptime(name.replace(":", ""), "%z").tzinfo
    except ValueError:  # +05:75 is no zone
        return None


def _zone_of(heading: str) -> str | None:
    """The time zone a heading names, such as "Date(UTC)"."""
    words = re.findall(r"[A-Z]+", heading.upper())
    if "UTC" in words or "GMT" in words:
        return "UTC"
    return "Asia/Kolkata" if "IST" in words else None


# -- step one: the columns ------------------------------------------------------------


def read_columns(
    data: bytes, source: models.ImportSource, limits: Limits | None = None
) -> models.ImportFileColumns:
    limits = limits or Limits()
    table = _open(data, source, limits)
    best: tuple[int, int, dict[models.ImportField, int]] | None = None
    for index, record in enumerate(table[:_HEADER_ROWS]):
        headings = [cell_text(cell) for cell in record]
        if len(headings) > limits.max_columns or any(len(h) > limits.max_cell_chars for h in headings):  # fmt: skip
            continue
        if sum(any(c.isalpha() for c in heading) for heading in headings) < 4:
            continue
        found = _suggest(headings)
        if best is None or len(found) > best[0]:
            best = (len(found), index, found)
    if best is None:
        raise FileRejected("No row of column headings was found in this file, or it is too long.")
    _, at, found = best
    headings = [cell_text(cell) for cell in table[at]]
    rows = _filled(table, at + 1)
    if len(rows) > limits.max_rows:
        raise FileRejected(f"The file has more than {limits.max_rows} rows.")

    def values(column: int) -> list[str]:
        return [cells[column] for _, cells in rows if column < len(cells) and cells[column]]

    if not {F.EXECUTED_AT, F.TRADE_DATE} & set(found) and F.TRADE_TIME in found:
        times = values(found[F.TRADE_TIME])
        if times and _readings(times[0]):  # headed "Time", with the date in the same cell
            found[F.EXECUTED_AT] = found.pop(F.TRADE_TIME)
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
        time_zone=next(
            (
                zone
                for f in (F.TRADE_TIME, F.EXECUTED_AT, F.TRADE_DATE)
                if f in found and (zone := _zone_of(headings[found[f]]))
            ),
            None,
        ),
    )


# -- step two: the trades -------------------------------------------------------------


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
    if not mapping.broker.strip(" |"):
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
) -> MappedFile:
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

    for field in (F.PRICE, F.QUANTITY):
        at = columns[field]
        if named := _FOREIGN.search(headings[at].upper()):
            raise FileRejected(
                f'Prices are read in rupees only, and "{headings[at]}" names {named[0]}.'
            )
    for field in (F.TRADE_DATE, F.EXECUTED_AT, F.TRADE_TIME):
        if field in columns and (named_zone := _zone_of(headings[columns[field]])):
            zone = ZoneInfo(named_zone)  # what the file says of itself comes first

    isins = {k.upper(): v.root for k, v in (mapping.isins or {}).items()}
    refused: dict[str, int] = {}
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

        # From the row as it stands, before it is judged: it is the same under every mapping.
        raw = sha256_hex(cells)
        seen[raw] += 1
        key = f"FILE|{raw}|{seen[raw]}"
        if any(len(value) > limits.max_cell_chars for value in cells):
            invalid += 1
            refused[key] = number
            note(number, "INVALID_VALUE", "A cell is too long.")
            continue
        when = cell(F.EXECUTED_AT) or cell(F.TRADE_DATE)
        required = {
            "the symbol": cell(F.SYMBOL), "buy or sell": cell(F.SIDE),
            "the quantity": cell(F.QUANTITY), "the price": cell(F.PRICE), "the date": when,
            "the exchange": cell(F.EXCHANGE) or (mapping.exchange or "").strip(),
        }  # fmt: skip
        if missing := [name for name, value in required.items() if not value]:
            invalid += 1
            refused[key] = number
            note(number, "MISSING_FIELD", "Missing: " + ", ".join(missing) + ".")
            continue

        problems = []
        status = cell(F.STATUS)
        if status and re.sub(r"[^a-z]", "", status.lower()) not in _DONE:
            problems.append(f'the status is "{status[:40]}", so this is not a finished trade')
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
            refused[key] = number
            text = "; ".join(problems)
            note(number, "INVALID_VALUE", text[:1].upper() + text[1:] + ".")
            continue

        exchange = _exchange(required["the exchange"])
        symbol = _symbol(cell(F.SYMBOL), exchange)
        isin = cell(F.ISIN).upper() or isins.get(symbol)
        trade_id, order_id = cell(F.TRADE_ID) or None, cell(F.ORDER_ID) or None
        if (exchange not in ("NSE", "BSE")) and (priced := _FOREIGN_PAIR.fullmatch(symbol)):
            invalid += 1
            refused[key] = number
            note(
                number, "INVALID_VALUE",
                f"Prices are read in rupees only, and {symbol} is priced in {priced[1] or priced[2]}.",
            )  # fmt: skip
            continue
        if trade_id:
            once = f"{exchange}|{executed.astimezone(zone).date()}|{trade_id}"
            if seen[once]:
                invalid += 1
                refused[key] = number
                note(
                    number, "INVALID_VALUE",
                    f"Trade number {trade_id} appears more than once on one date. If the column "
                    "holds order numbers, choose it as the order number.",
                )  # fmt: skip
                continue
            seen[once] += 1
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
    return MappedFile(
        hashlib.sha256(data).hexdigest(), rows, issues, len(records), invalid, refused
    )


def _executed(
    when: str, clock: str, order: models.ImportDateOrder | None, zone: ZoneInfo
) -> tuple[datetime | None, bool, str | None]:
    """The moment of a trade, whether its time of day is known, and what is wrong with it."""
    dated = _date(when, order)
    if isinstance(dated, str):
        return None, False, dated
    day, rest = dated
    text = clock or rest
    if not text or (not clock and text == "00:00:00"):  # a spreadsheet writes a bare date so
        return datetime.combine(day, time(0), tzinfo=zone).astimezone(UTC), False, None
    read = _clock(text)
    if read is None:
        return None, False, "the time cannot be read"
    where = _zone(read[1], zone)
    if where is None:
        return None, False, "the time zone cannot be read"
    return datetime.combine(day, read[0], tzinfo=where).astimezone(UTC), True, None
