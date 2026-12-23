"""The Zerodha tradebook parser. Evidence for V3-28.01 (normalisation, provenance, row
checksum) and V3-28.13 (golden import cases), acceptance group AT-21."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from aadhi_adapter_zerodha import (
    FileRejected,
    Limits,
    TradebookRow,
    ZerodhaTradebookParser,
    read_tradebook,
)
from aadhi_contracts import models
from aadhi_sdk.adapters import ImportParser
from aadhi_sdk.ids import new_id
from openpyxl import Workbook

pytestmark = [pytest.mark.req("V3-28.01", "V3-28.13"), pytest.mark.at("AT-21")]

CSV = models.ImportSource.ZERODHA_TRADEBOOK_CSV
XLSX = models.ImportSource.ZERODHA_TRADEBOOK_XLSX
HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
GOLDEN = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,sell,false,4,2340.00,75123999,1100000012349999,2026-11-03T14:05:59
TCS,INE467B01029,2026-11-04,BSE,EQ,A,buy,false,2,3890.05,2200431,1730707200000000123,2026-11-04T15:29:59
"""


def book(text: str, **limits: int) -> object:
    return read_tradebook(text.encode(), CSV, Limits(**limits) if limits else None)


def test_golden_csv() -> None:
    parsed = read_tradebook(GOLDEN.encode(), CSV)
    assert (parsed.rows_total, parsed.rows_invalid, list(parsed.issues)) == (3, 0, [])
    first, second, third = parsed.rows
    assert first == TradebookRow(
        row=2, exchange="NSE", symbol="RELIANCE", isin="INE002A01018", segment="EQ", series="EQ",
        side=models.Side.BUY, quantity=Decimal("10"), price=Decimal("2331.5"), currency="INR",
        executed_at=datetime(2026, 11, 3, 3, 50, 15, tzinfo=UTC),  # 09:20:15 IST
        timestamp_is_exact=True, trade_id="75123456", order_id="1100000012345678",
        expiry_date=None, row_sha256=first.row_sha256,
        business_key="ZERODHA|NSE|EQ|2026-11-03|75123456",
    )  # fmt: skip
    assert len(first.row_sha256) == 64 and len({r.row_sha256 for r in parsed.rows}) == 3
    assert (second.row, second.side, second.price) == (3, models.Side.SELL, Decimal("2340.00"))
    assert (third.exchange, third.order_id) == ("BSE", "1730707200000000123")  # 19 digits, exact
    assert third.executed_at == datetime(2026, 11, 4, 9, 59, 59, tzinfo=UTC)
    assert len(parsed.source_sha256) == 64


def test_row_checksum_ignores_formatting_but_not_content() -> None:
    base = read_tradebook(GOLDEN.encode(), CSV).rows[0]
    restyled = GOLDEN.replace(",10,2331.5,", ",10.0,2331.50,").replace(
        "RELIANCE,INE", "reliance,INE"
    )
    assert read_tradebook(restyled.encode(), CSV).rows[0].row_sha256 == base.row_sha256
    changed = read_tradebook(GOLDEN.replace("2331.5", "2331.55").encode(), CSV).rows[0]
    assert changed.row_sha256 != base.row_sha256 and changed.business_key == base.business_key


def test_header_is_found_below_title_lines_in_any_case_and_order() -> None:
    text = (
        "\ufeffClient ID,AB1234\nTradebook for Equity from 2026-11-01 to 2026-11-30\n\n"
        "Trade Type,Symbol,Exchange,Quantity,Price,Trade ID,Trade Date,Order Execution Time\n"
        "buy,INFY,NSE,5,1502.35,991,2026-11-05,2026-11-05 10:00:00\n"
    )
    (row,) = read_tradebook(text.encode(), CSV).rows
    assert (row.row, row.symbol, row.isin, row.price) == (5, "INFY", None, Decimal("1502.35"))
    assert row.executed_at == datetime(2026, 11, 5, 4, 30, tzinfo=UTC)


def test_a_missing_execution_time_is_flagged_not_invented() -> None:
    text = f"{HEADER}\nITC,INE154A01025,2026-11-06,NSE,EQ,EQ,buy,false,100,455.10,1,2,\n"
    parsed = read_tradebook(text.encode(), CSV)
    (row,) = parsed.rows
    assert row.timestamp_is_exact is False
    assert row.executed_at == datetime(2026, 11, 5, 18, 30, tzinfo=UTC)  # 00:00 IST on the 6th
    assert [(i.row, i.kind.value) for i in parsed.issues] == [(2, "AMBIGUOUS_TIMESTAMP")]


def test_bad_rows_are_listed_and_good_rows_survive() -> None:
    text = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,1,11,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,hold,false,10,2331.5,2,12,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,-5,2331.5,3,13,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,1e3,4,14,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,=1+1,5,15,2026-11-03T09:20:15
RELIANCE,INE002A01018,,NSE,EQ,EQ,buy,false,10,2331.5,6,16,yesterday
,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,7,17,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,1,11,2026-11-03T09:20:15

RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,sell,false,10,2335,8,18,2026-11-03T09:25:00
"""
    parsed = read_tradebook(text.encode(), CSV)
    assert [r.row for r in parsed.rows] == [2, 11]
    assert (parsed.rows_total, parsed.rows_invalid) == (9, 7)
    assert [(i.row, i.kind.value) for i in parsed.issues] == [
        (3, "INVALID_VALUE"), (4, "INVALID_VALUE"), (5, "INVALID_VALUE"), (6, "INVALID_VALUE"),
        (7, "INVALID_VALUE"), (8, "MISSING_FIELD"), (9, "INVALID_VALUE"),
    ]  # fmt: skip
    assert "more than once" in parsed.issues[-1].message


def test_trade_numbers_reused_on_another_day_are_different_trades() -> None:
    text = f"""{HEADER}
SBIN,INE062A01020,2026-11-03,NSE,EQ,EQ,buy,false,1,800,555,1,2026-11-03T09:20:15
SBIN,INE062A01020,2026-11-04,NSE,EQ,EQ,buy,false,1,800,555,2,2026-11-04T09:20:15
"""
    rows = read_tradebook(text.encode(), CSV).rows
    assert len({r.business_key for r in rows}) == 2


def test_rows_without_a_trade_id_get_stable_distinct_keys() -> None:
    header = "symbol,exchange,trade_type,quantity,price,trade_date"
    line = "SBIN,NSE,buy,1,800,2026-11-03"
    once = read_tradebook(f"{header}\n{line}\n{line}\n".encode(), CSV)
    again = read_tradebook(f"{header}\n{line}\n{line}\n".encode(), CSV)
    keys = [r.business_key for r in once.rows]
    assert len(set(keys)) == 2 and keys == [r.business_key for r in again.rows]
    assert once.rows_invalid == 0  # two identical fills are both real


@pytest.mark.parametrize(
    "data,message",
    [
        (b"", "empty"),
        (b"\xff\xfe\x00garbage", "UTF-8"),
        (b"just,some\nother,file\n", "does not look like a Zerodha tradebook"),
        (b"PK\x03\x04rest-of-a-zip", "workbook, not a CSV"),
    ],
)
def test_a_file_that_is_not_a_tradebook_is_rejected(data: bytes, message: str) -> None:
    with pytest.raises(FileRejected, match=message):
        read_tradebook(data, CSV)
    with pytest.raises(FileRejected):
        read_tradebook(GOLDEN.encode(), models.ImportSource.GENERIC_CSV)


def test_size_limits() -> None:
    with pytest.raises(FileRejected, match="larger than"):
        read_tradebook(GOLDEN.encode() * 10, CSV, Limits(max_bytes=1024))
    with pytest.raises(FileRejected, match="more than 2 rows"):
        book(GOLDEN, max_rows=2)
    long_cell = GOLDEN.replace(
        "RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy", "R" * 300 + ",I,2026-11-03,NSE,EQ,EQ,buy"
    )
    parsed = read_tradebook(long_cell.encode(), CSV)
    assert parsed.rows_invalid == 1 and parsed.issues[0].message == "A cell is too long."
    many = HEADER + "\n" + "\n".join("X,,,,,,,,,,,," for _ in range(50)) + "\n"
    assert len(read_tradebook(many.encode(), CSV, Limits(max_issues=5)).issues) == 5


# -- XLSX -----------------------------------------------------------------------------


def workbook(*rows: list[object]) -> bytes:
    wb = Workbook()
    sheet = wb.active
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_golden_xlsx_matches_the_csv() -> None:
    data = workbook(
        ["Client ID", "AB1234"],
        ["Tradebook for Equity from 2026-11-01 to 2026-11-30"],
        [],
        ["Symbol", "ISIN", "Trade Date", "Exchange", "Segment", "Series", "Trade Type", "Auction",
         "Quantity", "Price", "Trade ID", "Order ID", "Order Execution Time"],
        ["RELIANCE", "INE002A01018", "2026-11-03", "NSE", "EQ", "EQ", "buy", False, 10, 2331.5,
         75123456, 1100000012345678, "2026-11-03T09:20:15"],
        # Spreadsheet date cells carry no time zone.
        ["TCS", "INE467B01029", datetime(2026, 11, 4), "BSE", "EQ", "A", "buy", False, 2, 3890.05,  # noqa: DTZ001
         "2200431", "1730707200000000123", datetime(2026, 11, 4, 15, 29, 59)],  # noqa: DTZ001
    )  # fmt: skip
    parsed = read_tradebook(data, XLSX)
    from_csv = read_tradebook(GOLDEN.encode(), CSV).rows
    assert [r.row for r in parsed.rows] == [5, 6]
    # The same trade has the same checksum and key whichever format it came in.
    assert parsed.rows[0].row_sha256 == from_csv[0].row_sha256
    assert parsed.rows[1].row_sha256 == from_csv[2].row_sha256
    assert parsed.rows[1].business_key == from_csv[2].business_key
    assert parsed.rows[1].price == Decimal("3890.05")


def test_unsafe_or_broken_workbooks_are_rejected() -> None:
    with pytest.raises(FileRejected, match="not an XLSX"):
        read_tradebook(GOLDEN.encode(), XLSX)
    good = workbook(["symbol", "exchange", "trade_type", "quantity", "price"])
    with_macro = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good)) as src, zipfile.ZipFile(with_macro, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(FileRejected, match="macros"):
        read_tradebook(with_macro.getvalue(), XLSX)
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"0" * 5_000_000)
    with pytest.raises(FileRejected, match="too large when unpacked"):
        read_tradebook(bomb.getvalue(), XLSX, Limits(max_unpacked_bytes=1_000_000))
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("hello.txt", b"hi")
    with pytest.raises(FileRejected, match="not an XLSX"):
        read_tradebook(other.getvalue(), XLSX)


# -- the SDK interface ----------------------------------------------------------------


def test_parser_implements_the_import_interface_and_never_guesses_an_instrument() -> None:
    reliance = new_id("instrument")
    parser = ZerodhaTradebookParser(CSV, lambda row: reliance if row.symbol == "RELIANCE" else None)
    assert isinstance(parser, ImportParser)
    assert parser.manifest.kind == "IMPORT" and parser.manifest.order_types == frozenset()
    account, job = new_id("account"), new_id("import")
    result = parser.parse(io.BytesIO(GOLDEN.encode()), account_id=account, import_id=job)
    assert result.rows_total == 3 and len(result.trades) == 2
    trade = result.trades[0]
    assert (trade.instrument_id, trade.account_id, trade.import_id) == (reliance, account, job)
    assert trade.price.to_wire() == {"amount": "2331.5", "currency": "INR"}
    assert trade.source_confidence is models.SourceConfidence.USER_IMPORTED
    assert [(i.row, i.kind.value) for i in result.issues] == [(4, "UNMAPPED_INSTRUMENT")]
    with pytest.raises(ValueError):
        ZerodhaTradebookParser(models.ImportSource.GENERIC_CSV, lambda row: None)
