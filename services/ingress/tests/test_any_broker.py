"""Trade files of any broker (V3-28.01, V3-28.06, ADR 0058): the columns are read and
suggested, a person's mapping is applied exactly, and a corrected mapping corrects."""

from __future__ import annotations

import io
import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from aadhi_adapter_zerodha import FileRejected
from aadhi_contracts import models
from aadhi_ingress.anyfile import read_columns, read_mapped
from hypothesis import given
from hypothesis import strategies as st
from openpyxl import Workbook

from .conftest import ACCOUNT_A1, TENANT_A
from .test_imports import auth, confirm, counts, csv, upload

pytestmark = [pytest.mark.req("V3-28.01", "V3-28.06"), pytest.mark.at("AT-21")]

CSV = models.ImportSource.GENERIC_CSV
NOW = datetime(2026, 12, 1, tzinfo=UTC)
FILE = b"""Client,AB1234
Period,01-11-2026 to 30-11-2026

Trade Date,Trade Time,Exch,Scrip Name,ISIN,Buy/Sell,Qty,Rate (Rs),Trade No,Order No
03/11/2026,09:20:15,NSE,RELIANCE-EQ,INE002A01018,B,10,"2,331.50",T1,O1
04/11/2026,03:29 PM,BSE,TCS,INE467B01029,S,2,\xe2\x82\xb9 3890.05,T2,O2
"""


def mapping(data: bytes = FILE, source: models.ImportSource = CSV, **values: Any) -> dict[str, Any]:
    """What a person sends back who accepts every suggestion."""
    read = read_columns(data, source).to_wire()
    return {
        "broker": "Example Securities", "header_row": read["header_row"],
        "columns": read["suggested"], "exchange": None, "date_order": "DAY_FIRST", **values,
    }  # fmt: skip


def parse(data: bytes, source: models.ImportSource = CSV, **values: Any) -> Any:
    chosen = models.ImportMapping.model_validate(mapping(data, source, **values))
    return read_mapped(data, source, chosen, now=NOW)


def send(world: dict[str, Any], data: bytes, chosen: dict[str, Any] | None, **more: Any) -> Any:
    form = {"account_id": ACCOUNT_A1, "source": more.get("source", "GENERIC_CSV")}
    if chosen is not None:
        form["mapping"] = json.dumps(chosen)
    return world["client"].post(
        "/v1/imports", data=form, files={"file": ("trades", io.BytesIO(data))},
        headers=auth("alice", more.get("key")),
    )  # fmt: skip


def without(chosen: dict[str, Any], *fields: str) -> dict[str, Any]:
    return chosen | {"columns": [c for c in chosen["columns"] if c["field"] not in fields]}


def test_the_columns_are_found_under_title_lines_and_suggested() -> None:
    read = read_columns(FILE, CSV)
    assert (read.header_row, read.rows_total) == (4, 2)
    assert {c.field.value: c.name for c in read.suggested} == {
        "TRADE_DATE": "Trade Date", "TRADE_TIME": "Trade Time", "EXCHANGE": "Exch",
        "SYMBOL": "Scrip Name", "ISIN": "ISIN", "SIDE": "Buy/Sell", "QUANTITY": "Qty",
        "PRICE": "Rate (Rs)", "TRADE_ID": "Trade No", "ORDER_ID": "Order No",
    }  # fmt: skip
    assert read.columns[3].samples == ["RELIANCE-EQ", "TCS"]
    assert read.date_order is None and read.date_order_unclear, "3 November or 11 March"
    sure = read_columns(FILE.replace(b"04/11/2026", b"24/11/2026"), CSV)
    assert sure.date_order is models.ImportDateOrder.DAY_FIRST and not sure.date_order_unclear


def test_rows_are_normalised_as_the_mapping_says() -> None:
    first, second = parse(FILE).rows
    assert (first.exchange, first.symbol, first.isin) == ("NSE", "RELIANCE", "INE002A01018")
    assert (first.side, first.quantity, first.price) == (models.Side.BUY, Decimal(10), Decimal("2331.50"))  # fmt: skip
    assert first.executed_at == datetime(2026, 11, 3, 3, 50, 15, tzinfo=UTC)
    assert (second.side, second.price) == (models.Side.SELL, Decimal("3890.05"))
    assert second.executed_at == datetime(2026, 11, 4, 9, 59, tzinfo=UTC)
    assert parse(FILE, time_zone="UTC").rows[0].executed_at == datetime(2026, 11, 3, 9, 20, 15, tzinfo=UTC)  # fmt: skip


def test_a_date_that_can_be_read_two_ways_is_never_guessed() -> None:
    unsure = parse(FILE, date_order=None)
    assert unsure.rows == [] and unsure.rows_invalid == 2
    assert "say which" in unsure.issues[0].message
    swapped = parse(FILE, date_order="MONTH_FIRST")
    assert [r.executed_at.month for r in swapped.rows] == [3, 4]
    clear = FILE.replace(b"03/11/2026", b"03-Nov-2026").replace(b"04/11/2026", b"2026-11-04")
    assert [r.executed_at.day for r in parse(clear, date_order=None).rows] == [3, 4]
    late = parse(FILE.replace(b"03/11/2026", b"03/12/2026"))
    assert "in the future" in late.issues[0].message


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (b",B,", b",GIFT,", "buy or sell"),
        (b",10,", b",-10,", "quantity"),
        (b'"2,331.50"', b"=1+1", "price"),
        (b'"2,331.50"', b"$2331", "rupees"),
        (b"09:20:15", b"25:00", "time"),
        (b"03/11/2026", b"31/02/2026", "date"),
    ],
)
def test_a_bad_row_is_reported_and_left_out(old: bytes, new: bytes, message: str) -> None:
    book = parse(FILE.replace(old, new, 1))
    assert (len(book.rows), book.rows_invalid, book.issues[0].row) == (1, 1, 5)
    assert message in book.issues[0].message


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: without(m, "SIDE", "PRICE"), "buy or sell, the price"),
        (lambda m: without(m, "TRADE_DATE", "TRADE_TIME"), "the date"),
        (lambda m: without(m, "EXCHANGE"), "the exchange"),
        (lambda m: m | {"columns": [*m["columns"][:-1], m["columns"][0]]}, "one thing only"),
        (lambda m: m | {"time_zone": "../etc/passwd"}, "time zone"),
        (lambda m: m | {"header_row": 5}, "not headed"),
        (lambda m: m | {"broker": " | "}, "whose file"),
    ],
)
def test_a_mapping_that_cannot_work_is_refused(change: Any, message: str) -> None:
    chosen = models.ImportMapping.model_validate(change(mapping()))
    with pytest.raises(FileRejected, match=message):
        read_mapped(FILE, CSV, chosen, now=NOW)


@pytest.mark.parametrize("price", ["2331,50", "2.331,50", "1,5", "23,31.50", "1,23,45", ",500"])
def test_a_comma_that_may_be_a_decimal_one_is_refused(price: str) -> None:
    book = parse(FILE.replace(b"2,331.50", price.encode(), 1))
    assert book.rows_invalid == 1 and "price" in book.issues[0].message


@pytest.mark.parametrize(
    ("price", "read"),
    [("12,34,567.5", "1234567.5"), ("1,234,567", "1234567"), ("99,999", "99999"), (".5", "0.5")],
)
def test_groups_of_digits_are_read(price: str, read: str) -> None:
    assert parse(FILE.replace(b"2,331.50", price.encode(), 1)).rows[0].price == Decimal(read)


@pytest.mark.parametrize(
    ("text", "order", "read"),
    [
        ("26-11-03", None, "more than one order"), ("26-11-03", "DAY_FIRST", "year comes first"),
        ("25/10/09", "DAY_FIRST", "year comes first"), ("26-11-03", "YEAR_FIRST", "2026-11-03"),
        ("03/11/26", None, "more than one order"), ("03/11/26", "DAY_FIRST", "2026-11-03"),
        ("20/05/19", "DAY_FIRST", "2019-05-20"), ("03-Nov-26", None, "2026-11-03"),
        ("26-Nov-03", None, "year comes first"), ("03/11/2026", "YEAR_FIRST", "order"),
        ("0001-01-01", None, "cannot be read"), ("2026-11-03", "MONTH_FIRST", "2026-11-03"),
    ],
)  # fmt: skip
def test_a_short_year_is_never_taken_for_a_day(text: str, order: str | None, read: str) -> None:
    book = parse(FILE.replace(b"03/11/2026", text.encode()), date_order=order)
    dates = [r.executed_at.date().isoformat() for r in book.rows if r.row == 5]
    assert dates == [read] if read[:2] == "20" else (not dates and read in book.issues[0].message)


def test_an_order_book_gives_what_was_filled() -> None:
    data = b"""Time,Symbol,Exchange,Side,Quantity,Filled Qty,Price,Avg Price,Status
2026-11-03 10:00:00,TCS,NSE,B,100,40,500,499,COMPLETE
2026-11-03 10:01:00,TCS,NSE,B,100,0,500,0,CANCELLED
2026-11-03 10:02:00,TCS,NSE,B,1,1,500,500,Rejected
"""
    book = parse(data)
    assert [(r.quantity, r.price) for r in book.rows] == [(Decimal(40), Decimal(499))]
    assert [i.row for i in book.issues] == [3, 4]
    assert all("not a finished trade" in i.message for i in book.issues)


def test_the_file_says_its_own_zone_and_currency() -> None:
    data = b"Date(UTC),Pair,Side,Quantity,Price\n2026-11-03 10:00:00,BTCINR,BUY,1,60000\n"
    assert read_columns(data, CSV).time_zone == "UTC"
    [row] = parse(data, exchange="COINDCX").rows
    assert row.executed_at == datetime(2026, 11, 3, 10, tzinfo=UTC)
    for pair in (b"BTCUSDT", b"BTC-USD", b"ETH/BTC"):
        book = parse(data.replace(b"BTCINR", pair), exchange="BINANCE")
        assert not book.rows and "rupees only" in book.issues[0].message
    with pytest.raises(FileRejected, match="rupees only"):
        parse(data.replace(b"Price", b"Price (USDT)"), exchange="BINANCE")


@pytest.mark.parametrize("clock", [b"09:20:15+05:75", b"09:20:15+99:99"])
def test_a_zone_that_does_not_exist_is_refused(clock: bytes) -> None:
    assert "zone" in parse(FILE.replace(b"09:20:15", clock)).issues[0].message


def test_a_very_long_heading_costs_no_time() -> None:
    began = time.monotonic()
    with pytest.raises(FileRejected):
        read_columns(b"a,b,c," + b"(" * 60_000 + b"d\n1,2,3,4\n", CSV)
    assert time.monotonic() - began < 2


def test_a_workbook_and_other_separators_are_read_alike() -> None:
    book = Workbook()
    for line in (
        ["Date", "Symbol", "Type", "Quantity", "Price"],
        [datetime(2026, 11, 3), "RELIANCE", "Buy", 10, 2331.5],  # noqa: DTZ001
    ):
        book.active.append(line)
    out = io.BytesIO()
    book.save(out)
    [row] = parse(out.getvalue(), CSV, exchange="NSE", date_order=None).rows
    assert (row.price, row.timestamp_is_exact) == (Decimal("2331.5"), False)
    text = b"Date;Symbol;Type;Quantity;Price\n2026-11-03;RELIANCE;Buy;10;2331.5\n"
    [same] = parse(text, exchange="NSE").rows
    assert same.row_sha256 == row.row_sha256


@given(st.binary(max_size=400) | st.text(alphabet="a,;1/\n\"'-:=P ", max_size=200).map(str.encode))
def test_any_bytes_are_read_or_refused_with_a_message(data: bytes) -> None:
    for content in (data, b"PK\x03\x04" + data):  # the second is taken for a workbook
        try:
            read_columns(content, CSV)
        except FileRejected as refused:
            assert str(refused)


def test_a_file_is_previewed_and_added_with_its_mapping(world: dict[str, Any]) -> None:
    seen = world["client"].post(
        "/v1/imports/columns", data={"source": "GENERIC_CSV"},
        files={"file": ("trades.csv", io.BytesIO(FILE))}, headers={"Authorization": "Bearer alice"},
    )  # fmt: skip
    assert seen.status_code == 200 and seen.json()["header_row"] == 4
    chosen = mapping()
    job = send(world, FILE, chosen).json()
    assert counts(job) == (2, 2, 0, 0, 0, 0)
    assert job["mapping"]["columns"] == chosen["columns"]
    assert [(r["symbol"], r["side"], r["price"]["amount"]) for r in job["sample"]] == [
        ("RELIANCE", "BUY", "2331.50"), ("TCS", "SELL", "3890.05"),
    ]  # fmt: skip
    assert world["trades"](TENANT_A, ACCOUNT_A1) == [], "nothing counts before it is confirmed"
    assert confirm(world, job["import_id"]).json()["status"] == "APPLIED"
    assert [t.broker_trade_id for t in world["trades"](TENANT_A, ACCOUNT_A1)] == ["T1", "T2"]
    again = send(world, FILE, chosen).json()
    assert counts(again) == (2, 0, 2, 0, 0, 0)


@pytest.mark.parametrize("numbered", [True, False])
def test_a_corrected_mapping_corrects_the_trades(world: dict[str, Any], numbered: bool) -> None:
    """The months were read as days. The same file with the right order replaces the trades,
    with or without a trade number, and the wrong ones stay in the history."""
    chosen = mapping() if numbered else without(mapping(), "TRADE_ID")
    wrong = send(world, FILE, chosen | {"date_order": "MONTH_FIRST"}).json()
    confirm(world, wrong["import_id"])
    right = send(world, FILE, chosen).json()
    assert counts(right) == (2, 0, 0, 2, 0, 0)
    confirm(world, right["import_id"])
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    assert [t.supersedes for t in trades] == [None, None, trades[0].trade_id, trades[1].trade_id]
    assert [t.executed_at.month for t in trades] == [3, 4, 11, 11]


def test_no_choice_a_person_corrects_adds_a_trade_again(world: dict[str, Any]) -> None:
    """Another broker name, no trade number or another date column: the rows of the file are
    the same, so its trades are corrected or left alone, never added. That also holds when both
    readings were previewed before either was confirmed."""
    data = FILE.replace(b"Trade No,Order No", b"Trade No,Order No,Order Date")
    data = data.replace(b"T1,O1", b"T1,O1,02/11/2026").replace(b"T2,O2", b"T2,O2,02/11/2026")
    chosen = mapping(data)
    other = json.loads(json.dumps(chosen))
    [day] = [c for c in other["columns"] if c["field"] == "TRADE_DATE"]
    day.update(column=11, name="Order Date")
    readings = [
        chosen, chosen | {"broker": "Other"}, without(chosen, "TRADE_ID"), other,
        without(other, "TRADE_ID") | {"broker": "Third"},
    ]  # fmt: skip
    jobs = [send(world, data, reading).json() for reading in readings]
    assert [counts(job)[1] for job in jobs] == [2] * 5
    for job in jobs:
        assert confirm(world, job["import_id"]).status_code == 200
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    replaced = {t.supersedes for t in trades}
    assert len([t for t in trades if t.trade_id not in replaced]) == 2
    assert len([t for t in trades if t.supersedes is None]) == 2


def test_a_trade_number_finds_the_trade_in_another_file(world: dict[str, Any]) -> None:
    """An export of a later day writes the same trade with another running balance, and Zerodha
    writes it in its own format. Both are the trade that is there. The same number on another
    exchange, or for another share, is another trade."""
    head = b"Date,Exch,Symbol,ISIN,Side,Qty,Price,Trade No,Balance\n"
    line = b"2026-11-03,%b,%b,%b,%b,10,2331.50,1001,%b\n"
    first = head + line % (b"NSE", b"RELIANCE", b"INE002A01018", b"B", b"500")
    confirm(world, send(world, first, mapping(first)).json()["import_id"])
    later = head + line % (b"NSE", b"RELIANCE", b"INE002A01018", b"B", b"900")
    assert counts(send(world, later, mapping(later)).json())[1:4] == (0, 1, 0)
    fixed = later.replace(b"2331.50", b"2331.55")
    job = send(world, fixed, mapping(fixed)).json()
    assert counts(job)[1:4] == (0, 0, 1)
    confirm(world, job["import_id"])
    assert counts(send(world, first, mapping(first)).json())[1:4] == (0, 0, 1), "one history"
    zerodha = csv("RELIANCE,INE002A01018,2026-11-03,NSE,EQ,A,buy,false,10,2331.55,1001,7,2026-11-03T09:20:15")  # fmt: skip
    assert upload(world, zerodha).json()["counts"]["rows_new"] == 0
    for other in (
        head + line % (b"BSE", b"TCS", b"INE467B01029", b"S", b"1"),
        head + line % (b"NSE", b"TCS", b"INE467B01029", b"S", b"1"),
        later.replace(b"2026-11-03", b"2026-11-04"),
    ):
        assert counts(send(world, other, mapping(other)).json())[1:4] == (1, 0, 0)


OVERLAP = b"Date,Exch,Symbol,ISIN,Side,Qty,Price,Trade No,Balance\n%b,NSE,RELIANCE,INE002A01018,B,10,%b,1001,%b\n"  # fmt: skip


def standing(world: dict[str, Any]) -> list[Any]:
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    replaced = {t.supersedes for t in trades}
    return [t for t in trades if t.trade_id not in replaced]


def to_check(job: dict[str, Any]) -> list[str]:
    """What is said about the rows, apart from the missing time of day."""
    return [i["message"] for i in job["issues"] if i["kind"] != "AMBIGUOUS_TIMESTAMP"]


def add(world: dict[str, Any], data: bytes, chosen: dict[str, Any]) -> dict[str, Any]:
    job = send(world, data, chosen).json()
    done = confirm(world, job["import_id"])
    assert done.status_code == 200, done.text
    return job  # type: ignore[no-any-return]


def test_a_correction_can_be_taken_back(world: dict[str, Any]) -> None:
    """Right, wrong and right again, and an older file after a newer one: the trade returns to
    what it said before."""
    for order in ("DAY_FIRST", "MONTH_FIRST", "DAY_FIRST"):
        add(world, FILE, mapping(date_order=order))
    assert [t.executed_at.month for t in standing(world)] == [11, 11]
    first, fixed = (OVERLAP % (b"2026-11-05", p, b) for p, b in ((b"2331.50", b"5"), (b"2331.55", b"9")))  # fmt: skip
    for data in (first, fixed, first):
        add(world, data, mapping(data))
    assert [t.price.amount for t in standing(world)][2:] == [Decimal("2331.50")]


def test_a_row_of_an_overlapping_file_goes_on_standing_for_its_trade(world: dict[str, Any]) -> None:  # fmt: skip
    """Found by its number once, it is the same trade under every later reading."""
    first, second = (OVERLAP % (b"03/11/2026", b"2331.50", b) for b in (b"5", b"9"))
    add(world, first, mapping(first))
    add(world, second, mapping(second))
    add(world, second, without(mapping(second), "TRADE_ID"))
    add(world, second, mapping(second, date_order="MONTH_FIRST"))
    assert [t.executed_at.month for t in standing(world)] == [3]
    unread = send(world, second, mapping(second, date_order=None)).json()
    assert unread["counts"]["rows_kept"] == 1 and "added before" in unread["issues"][0]["message"]
    add(world, second, mapping(second))
    assert [t.executed_at.month for t in standing(world)] == [11]


def test_a_correction_that_would_double_a_trade_is_refused_by_name(world: dict[str, Any]) -> None:
    """The second file was read wrongly first, so its row has a trade of its own."""
    first, second = (OVERLAP % (b"03/11/2026", b"2331.50", b) for b in (b"5", b"9"))
    add(world, first, mapping(first))
    add(world, second, mapping(second, date_order="MONTH_FIRST"))
    job = add(world, second, mapping(second))
    assert counts(job)[1:4] == (0, 0, 0) and job["counts"]["rows_kept"] == 1
    assert "1001 is in the account already" in job["issues"][0]["message"]
    assert sorted(t.executed_at.month for t in standing(world)) == [3, 11]


def test_two_trades_of_one_number_are_told_apart_when_a_file_is_corrected(world: dict[str, Any]) -> None:  # fmt: skip
    """Numbers start again each day. Read with the wrong date order, the trade of 11 March is
    taken for the other file's trade of 3 November. Its correction says that the other file is
    needed again, and then both are there, whatever is added after that."""
    march, november = (OVERLAP % (d, b"2331.50", b"5") for d in (b"11/03/2026", b"03/11/2026"))
    add(world, march, mapping(march, date_order="MONTH_FIRST"))
    add(world, november, mapping(november))
    job = add(world, march, mapping(march))
    assert "Add the other file again" in job["issues"][0]["message"]
    for data in (november, march, november):
        add(world, data, mapping(data))
        assert sorted(t.executed_at.month for t in standing(world)) == [3, 11]
    # A correction of either changes its own trade.
    cheaper = mapping(march, date_order="DAY_FIRST", time_zone="UTC")
    assert add(world, march, cheaper)["counts"]["rows_amended"] == 1
    assert len(standing(world)) == 2


def test_two_files_read_wrongly_alike_are_corrected_alike(world: dict[str, Any]) -> None:
    first, second = (OVERLAP % (b"03/11/2026", b"2331.50", b) for b in (b"5", b"9"))
    for order in ("MONTH_FIRST", "DAY_FIRST"):
        for data in (first, second):
            job = add(world, data, mapping(data, date_order=order))
    assert not to_check(job)
    assert [t.executed_at.month for t in standing(world)] == [11]


def test_a_clash_that_arises_after_the_preview_is_named_at_the_end(world: dict[str, Any]) -> None:
    first, second = (OVERLAP % (b"03/11/2026", b"2331.50", b) for b in (b"5", b"9"))
    add(world, second, mapping(second, date_order="MONTH_FIRST"))
    waiting = send(world, second, mapping(second)).json()
    assert not to_check(waiting)
    add(world, first, mapping(first))
    done = confirm(world, waiting["import_id"]).json()
    assert done["counts"]["rows_kept"] == 1
    assert "1001 is in the account already" in done["issues"][0]["message"]


def test_a_zerodha_file_is_not_added_a_second_time_as_another_brokers(
    world: dict[str, Any],
) -> None:
    zerodha = csv("TCS,INE467B01029,2026-11-04,BSE,EQ,A,buy,false,2,3890.05,22,17,2026-11-04T15:29:59")  # fmt: skip
    waiting = send(world, zerodha, without(mapping(zerodha), "TRADE_ID")).json()
    confirm(world, upload(world, zerodha).json()["import_id"])
    refused = send(world, zerodha, mapping(zerodha))
    assert refused.status_code == 409 and "Zerodha" in refused.json()["detail"]
    assert confirm(world, waiting["import_id"]).status_code == 409, "previewed before the other"
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 1


def test_a_row_that_a_corrected_reading_leaves_out_is_named(world: dict[str, Any]) -> None:
    data = FILE.replace(b"Order No", b"Status").replace(b"O1", b"Executed").replace(b"O2", b"Rejected")  # fmt: skip
    confirm(world, send(world, data, without(mapping(data), "STATUS")).json()["import_id"])
    job = send(world, data, mapping(data)).json()
    assert counts(job) == (2, 0, 1, 0, 0, 1) and job["counts"]["rows_kept"] == 1
    assert "added before" in job["issues"][0]["message"] and job["issues"][0]["row"] == 6
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 2
    fresh = send(world, FILE, mapping()).json()
    assert fresh["counts"]["rows_kept"] == 0


def test_a_symbol_without_an_isin_is_matched_once_the_person_names_it(
    world: dict[str, Any],
) -> None:
    data = FILE.replace(b"RELIANCE-EQ", b"DMART-EQ").replace(b"TCS", b"NOSUCH")
    chosen = without(mapping(data), "ISIN")
    job = send(world, data, chosen).json()
    assert (job["status"], job["unmapped_symbols"]) == ("NEEDS_MAPPING", ["DMART", "NOSUCH"])
    named = send(world, data, chosen | {"isins": {"DMART": "INE192R01011"}}).json()
    assert counts(named) == (2, 1, 0, 0, 1, 0) and named["unmapped_symbols"] == ["NOSUCH"]


def test_a_company_name_is_found_by_its_isin(world: dict[str, Any]) -> None:
    long = b"A VERY LONG COMPANY NAME THAT NO SYMBOL COULD HOLD (INDIA) LTD."
    data = FILE.replace(b"RELIANCE-EQ", b"Reliance Industries Ltd.").replace(b"TCS", long)
    data = data.replace(b"INE467B01029", b"INE192R01011")
    job = send(world, data, mapping(data)).json()
    assert counts(job) == (2, 2, 0, 0, 0, 0)
    confirm(world, job["import_id"])
    held = [t.instrument_id for t in world["trades"](TENANT_A, ACCOUNT_A1)]
    other = FILE.replace(b"T1", b"T3")
    known = send(world, other, mapping(broker="Another")).json()
    confirm(world, known["import_id"])
    assert world["trades"](TENANT_A, ACCOUNT_A1)[2].instrument_id == held[0], "the same share"


def test_the_mapping_belongs_to_the_request(world: dict[str, Any]) -> None:
    key = "generic-key-000000001"
    chosen = mapping()
    first = send(world, FILE, chosen, key=key)
    assert send(world, FILE, chosen, key=key).json() == first.json()
    assert send(world, FILE, chosen | {"date_order": "MONTH_FIRST"}, key=key).status_code == 409
    assert send(world, FILE, None).status_code == 422
    assert send(world, FILE, chosen, source="ZERODHA_TRADEBOOK_CSV").status_code == 422
    assert send(world, FILE, chosen | {"surprise": 1}).status_code == 422
    unknown = send(world, FILE, chosen | {"header_row": 5}).json()
    assert unknown["status"] == "REJECTED" and "not headed" in unknown["issues"][0]["message"]
