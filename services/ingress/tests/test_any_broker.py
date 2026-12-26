"""Trade files of any broker (V3-28.01, V3-28.06, ADR 0058): the columns are read and
suggested, a person's mapping is applied exactly, and a corrected mapping corrects."""

from __future__ import annotations

import io
import json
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


def test_a_file_already_added_is_not_added_again_under_another_reading(
    world: dict[str, Any],
) -> None:
    chosen = mapping()
    confirm(world, send(world, FILE, chosen).json()["import_id"])
    for other in (chosen | {"broker": "Other"}, without(chosen, "TRADE_ID")):
        refused = send(world, FILE, other)
        assert refused.status_code == 409 and "Example Securities" in refused.json()["detail"]
    zerodha = csv("TCS,INE467B01029,2026-11-04,BSE,EQ,A,buy,false,2,3890.05,22,17,2026-11-04T15:29:59")  # fmt: skip
    confirm(world, upload(world, zerodha).json()["import_id"])
    as_other = send(world, zerodha, mapping(zerodha))
    assert as_other.status_code == 409 and "Zerodha" in as_other.json()["detail"]
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 3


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
    known = send(world, FILE, mapping(broker="Another")).json()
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
