"""Reading a Zerodha Console tradebook (CSV or XLSX).

The tradebook has one row per executed trade with these columns, in any order and with
either ``snake_case`` or ``Title Case`` names::

    symbol, isin, trade_date, exchange, segment, series, trade_type, auction,
    quantity, price, trade_id, order_id, order_execution_time [, expiry_date]

The XLSX download puts a few title lines above the table, so the header row is searched for
rather than assumed to be first.

A file is untrusted input. Size, row count, column count and cell length are capped; an
XLSX is checked for decompression bombs before it is opened and is read for cell values
only. Nothing in a file is executed and nothing here makes a network call.

What each row becomes:

- ``quantity`` and ``price`` are exact decimals. Prices are in rupees.
- ``order_execution_time`` is Indian time without a zone; it is converted to UTC. When it
  is missing the trade is dated at 00:00 IST of ``trade_date`` and flagged
  ``AMBIGUOUS_TIMESTAMP``, so nothing downstream mistakes it for a real execution time.
- A row keeps its row number in the file and a SHA-256 of its normalised content.
- The business key that identifies a trade across files is its exchange, segment, trade
  date and trade ID. A row without a trade ID is keyed by its content and its position
  among identical rows.
"""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, BinaryIO
from zoneinfo import ZoneInfo

from aadhi_contracts import models
from aadhi_contracts.base import format_decimal
from aadhi_sdk.adapters import CapabilityManifest, ParsedImport
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.ids import new_id

from aadhi_adapter_zerodha import ADAPTER, __version__

__all__ = [
    "FileRejected",
    "InstrumentLookup",
    "Limits",
    "TradebookFile",
    "TradebookRow",
    "ZerodhaTradebookParser",
    "cell_text",
    "read_table",
    "read_tradebook",
]

IST = ZoneInfo("Asia/Kolkata")
REQUIRED = ("symbol", "exchange", "trade_type", "quantity", "price")
KNOWN = (
    *REQUIRED, "isin", "trade_date", "segment", "series", "auction", "trade_id", "order_id",
    "order_execution_time", "expiry_date",
)  # fmt: skip
_HEADER_SEARCH_ROWS = 40
_SIDES = {
    "buy": models.Side.BUY,
    "b": models.Side.BUY,
    "sell": models.Side.SELL,
    "s": models.Side.SELL,
}
_TIME_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S")
_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y")


class FileRejected(ValueError):
    """The whole file cannot be read as a tradebook. The message is safe to show the user."""


@dataclass(frozen=True, slots=True)
class Limits:
    max_bytes: int = 10 * 1024 * 1024
    max_rows: int = 200_000
    max_columns: int = 64
    max_cell_chars: int = 256
    max_unpacked_bytes: int = 200 * 1024 * 1024
    max_issues: int = 500


@dataclass(frozen=True, slots=True)
class TradebookRow:
    """One trade, normalised, before it is matched to an instrument."""

    row: int  # row number in the original file, counting the first line as 1
    exchange: str
    symbol: str
    isin: str | None
    segment: str | None
    series: str | None
    side: models.Side
    quantity: Decimal
    price: Decimal
    currency: str
    executed_at: datetime
    timestamp_is_exact: bool
    trade_id: str | None
    order_id: str | None
    expiry_date: date | None
    row_sha256: str
    business_key: str


@dataclass(frozen=True, slots=True)
class TradebookFile:
    source_sha256: str
    rows: Sequence[TradebookRow]
    issues: Sequence[models.ImportIssue]
    rows_total: int
    rows_invalid: int


def _issue(row: int, kind: str, message: str) -> models.ImportIssue:
    return models.ImportIssue.model_validate({"row": row, "kind": kind, "message": message})


def _name(cell: Any) -> str:
    return str(cell or "").strip().lower().replace(" ", "_").replace("-", "_")


def cell_text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, datetime):
        return cell.strftime("%Y-%m-%dT%H:%M:%S")
    if isinstance(cell, date):
        return cell.isoformat()
    if isinstance(cell, float):
        # A spreadsheet number. repr() is the shortest text that round-trips, which is what
        # the user saw in the cell; it is then parsed as an exact decimal.
        return repr(cell).removesuffix(".0")
    return str(cell).strip()


def _decimal(text: str) -> Decimal | None:
    cleaned = text.replace(",", "")
    body = cleaned.replace(".", "", 1)
    if not body.isascii() or not body.isdigit():
        return None
    return Decimal(cleaned)


def _moment(text: str) -> datetime | None:
    for pattern in _TIME_FORMATS:
        try:
            return datetime.strptime(text[:19], pattern).replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            continue
    return None


def _day(text: str) -> date | None:
    for pattern in _DATE_FORMATS:
        try:
            return datetime.strptime(text[:10], pattern).replace(tzinfo=IST).date()
        except ValueError:
            continue
    return None


# -- reading the raw table ------------------------------------------------------------


def _delimiter(text: str) -> str:
    """The separator the first lines agree on most. A comma unless another one clearly wins."""
    lines = [line for line in text[:20_000].splitlines() if line.strip()][:_HEADER_SEARCH_ROWS]
    return max(",;\t|", key=lambda mark: (sum(line.count(mark) > 2 for line in lines), mark == ","))


def _csv_rows(data: bytes, limits: Limits) -> list[list[Any]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileRejected("The file is not a UTF-8 CSV.") from None
    if "\x00" in text:
        raise FileRejected("The file is not a CSV.")
    rows: list[list[Any]] = []
    try:
        for record in csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text)):
            rows.append(list(record))
            if len(rows) > limits.max_rows + _HEADER_SEARCH_ROWS:
                raise FileRejected(f"The file has more than {limits.max_rows} rows.")
    except csv.Error:
        raise FileRejected("The file is not a readable CSV.") from None
    return rows


def _xlsx_rows(data: bytes, limits: Limits) -> list[list[Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            unpacked = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile:
        raise FileRejected("The file is not an XLSX workbook.") from None
    if unpacked > limits.max_unpacked_bytes:
        raise FileRejected("The workbook is too large when unpacked.")
    if "xl/vbaProject.bin" in names:
        raise FileRejected("Workbooks with macros are not accepted.")
    if "xl/workbook.xml" not in names:
        raise FileRejected("The file is not an XLSX workbook.")
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    except Exception:
        raise FileRejected("The workbook could not be read.") from None
    try:
        rows: list[list[Any]] = []
        for record in workbook.worksheets[0].iter_rows(values_only=True):
            rows.append(list(record))
            if len(rows) > limits.max_rows + _HEADER_SEARCH_ROWS:
                raise FileRejected(f"The file has more than {limits.max_rows} rows.")
        return rows
    finally:
        workbook.close()


def read_table(data: bytes, *, workbook: bool, limits: Limits) -> list[list[Any]]:
    """The cells of an untrusted CSV or XLSX file, under every limit. Raises ``FileRejected``."""
    if not data:
        raise FileRejected("The file is empty.")
    if len(data) > limits.max_bytes:
        raise FileRejected(f"The file is larger than {limits.max_bytes // (1024 * 1024)} MB.")
    if workbook:
        return _xlsx_rows(data, limits)
    if data[:4] == b"PK\x03\x04":
        raise FileRejected("This is a workbook, not a CSV. Choose the XLSX source.")
    return _csv_rows(data, limits)


def _find_header(rows: list[list[Any]]) -> tuple[int, dict[str, int]]:
    for index, record in enumerate(rows[:_HEADER_SEARCH_ROWS]):
        names = [_name(cell) for cell in record]
        if all(required in names for required in REQUIRED):
            columns = {name: names.index(name) for name in KNOWN if name in names}
            return index, columns
    raise FileRejected(
        "This does not look like a Zerodha tradebook: no header row with the columns "
        + ", ".join(REQUIRED) + "."
    )  # fmt: skip


# -- rows -----------------------------------------------------------------------------


def read_tradebook(
    data: bytes, source: models.ImportSource, limits: Limits | None = None
) -> TradebookFile:
    """Parse a tradebook file. Raises ``FileRejected`` when the file as a whole is unusable."""
    limits = limits or Limits()
    if source not in (
        models.ImportSource.ZERODHA_TRADEBOOK_CSV, models.ImportSource.ZERODHA_TRADEBOOK_XLSX,
    ):  # fmt: skip
        raise FileRejected(f"{source.value} is not a Zerodha tradebook format.")
    workbook = source is models.ImportSource.ZERODHA_TRADEBOOK_XLSX
    table = read_table(data, workbook=workbook, limits=limits)
    header_index, columns = _find_header(table)
    if len(table[header_index]) > limits.max_columns:
        raise FileRejected("The file has too many columns.")

    rows: list[TradebookRow] = []
    issues: list[models.ImportIssue] = []
    seen: Counter[str] = Counter()
    total = invalid = 0

    def note(row: int, kind: str, message: str) -> None:
        if len(issues) < limits.max_issues:
            issues.append(_issue(row, kind, message))

    for offset, record in enumerate(table[header_index + 1 :]):
        number = header_index + 2 + offset
        cells = {
            name: cell_text(record[i]) if i < len(record) else "" for name, i in columns.items()
        }
        if not any(cells.values()):
            continue  # blank line
        total += 1
        if total > limits.max_rows:
            raise FileRejected(f"The file has more than {limits.max_rows} rows.")
        if any(len(value) > limits.max_cell_chars for value in cells.values()):
            invalid += 1
            note(number, "INVALID_VALUE", "A cell is too long.")
            continue
        missing = [name for name in REQUIRED if not cells.get(name)]
        if missing:
            invalid += 1
            note(number, "MISSING_FIELD", "Missing: " + ", ".join(missing) + ".")
            continue
        side = _SIDES.get(cells["trade_type"].lower())
        quantity, price = _decimal(cells["quantity"]), _decimal(cells["price"])
        problems = []
        if side is None:
            problems.append("trade_type must be buy or sell")
        if quantity is None or quantity <= 0:
            problems.append("quantity must be a positive number")
        if price is None or price <= 0:
            problems.append("price must be a positive number")
        executed = _moment(cells.get("order_execution_time", ""))
        exact = executed is not None
        if executed is None:
            day = _day(cells.get("trade_date", ""))
            if day is None:
                problems.append("neither order_execution_time nor trade_date is a readable date")
            else:
                executed = datetime.combine(day, time(0, 0), tzinfo=IST).astimezone(UTC)
        if problems or side is None or quantity is None or price is None or executed is None:
            invalid += 1
            note(number, "INVALID_VALUE", "; ".join(problems).capitalize() + ".")
            continue
        if not exact:
            note(
                number, "AMBIGUOUS_TIMESTAMP",
                "No execution time; the trade is dated at the start of its trade date.",
            )  # fmt: skip
        exchange = cells["exchange"].upper()
        symbol = cells["symbol"].upper()
        trade_id = cells.get("trade_id") or None
        order_id = cells.get("order_id") or None
        expiry = _day(cells.get("expiry_date", ""))
        normalised = {
            "exchange": exchange,
            "symbol": symbol,
            "isin": (cells.get("isin") or "").upper() or None,
            "segment": (cells.get("segment") or "").upper() or None,
            "series": (cells.get("series") or "").upper() or None,
            "side": side.value,
            "quantity": format_decimal(quantity.normalize()),
            "price": format_decimal(price.normalize()),
            "executed_at": executed.isoformat(),
            "trade_id": trade_id,
            "order_id": order_id,
            "expiry_date": expiry.isoformat() if expiry else None,
        }
        row_hash = sha256_hex(normalised)
        if trade_id:
            # Exchanges reuse trade numbers from day to day, so the day is part of the key.
            traded_on = _day(cells.get("trade_date", "")) or executed.astimezone(IST).date()
            key = f"ZERODHA|{exchange}|{normalised['segment'] or '-'}|{traded_on.isoformat()}|{trade_id}"
            if seen[key]:
                invalid += 1
                note(
                    number,
                    "INVALID_VALUE",
                    f"Trade ID {trade_id} appears more than once in the file.",
                )
                continue
        else:
            # No trade ID: identical rows are told apart by their position among themselves.
            key = f"ZERODHA|{exchange}|~{row_hash}|{seen[row_hash]}"
            seen[row_hash] += 1
        seen[key] += 1
        rows.append(
            TradebookRow(
                row=number,
                exchange=exchange,
                symbol=symbol,
                isin=normalised["isin"],
                segment=normalised["segment"],
                series=normalised["series"],
                side=side,
                quantity=quantity,
                price=price,
                currency="INR",
                executed_at=executed,
                timestamp_is_exact=exact,
                trade_id=trade_id,
                order_id=order_id,
                expiry_date=expiry,
                row_sha256=row_hash,
                business_key=key,
            )
        )
    return TradebookFile(hashlib.sha256(data).hexdigest(), rows, issues, total, invalid)


# -- the SDK interface ----------------------------------------------------------------

InstrumentLookup = Callable[[TradebookRow], str | None]
"""Returns the instrument ID for a row, or None when it is not recognised."""


class ZerodhaTradebookParser:
    """Implements ``aadhi_sdk.adapters.ImportParser`` for one tradebook format."""

    def __init__(
        self,
        source: models.ImportSource,
        lookup: InstrumentLookup,
        limits: Limits | None = None,
    ) -> None:
        if source not in (
            models.ImportSource.ZERODHA_TRADEBOOK_CSV,
            models.ImportSource.ZERODHA_TRADEBOOK_XLSX,
        ):
            raise ValueError(f"{source.value} is not a Zerodha tradebook format")
        self._source = source
        self._lookup = lookup
        self._limits = limits or Limits()
        self._manifest = CapabilityManifest(
            adapter=ADAPTER,
            version=__version__,
            venue="ZERODHA",
            kind="IMPORT",
            asset_classes=frozenset({models.AssetClass.EQUITY, models.AssetClass.ETF}),
            countries=frozenset({"IN"}),
            data_source=models.DataSource.USER_HISTORY,
            simulated=False,
            notes="Reads exported tradebook files. Makes no network call and holds no credential.",
        )

    @property
    def manifest(self) -> CapabilityManifest:
        return self._manifest

    @property
    def source(self) -> models.ImportSource:
        return self._source

    def parse(self, file: BinaryIO, *, account_id: str, import_id: str) -> ParsedImport:
        data = file.read(self._limits.max_bytes + 1)
        book = read_tradebook(data, self._source, self._limits)
        trades: list[models.ImportedTrade] = []
        issues = list(book.issues)
        for row in book.rows:
            instrument_id = self._lookup(row)
            if instrument_id is None:
                issues.append(
                    _issue(
                        row.row,
                        "UNMAPPED_INSTRUMENT",
                        f"{row.exchange}:{row.symbol} is not recognised.",
                    )
                )
                continue
            trades.append(
                models.ImportedTrade(
                    trade_id=new_id("trade"),
                    account_id=account_id,
                    import_id=import_id,
                    source_row=row.row,
                    row_sha256=row.row_sha256,
                    broker_trade_id=row.trade_id,
                    broker_order_id=row.order_id,
                    instrument_id=instrument_id,
                    side=row.side,
                    quantity=row.quantity,
                    price=models.Money(amount=row.price, currency=row.currency),
                    executed_at=row.executed_at,
                    source_confidence=models.SourceConfidence.USER_IMPORTED,
                )
            )
        return ParsedImport(book.source_sha256, trades, issues, book.rows_total)
