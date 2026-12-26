"""AT-21.08: a trade file of any broker, read by the columns a person chooses (ADR 0058)."""

from __future__ import annotations

import json
import secrets
from decimal import Decimal as D
from typing import Any

import pytest
from playwright.async_api import expect

pytestmark = [
    pytest.mark.at("AT-21"),
    pytest.mark.scenario("AT-21.08"),
    pytest.mark.req("V3-28.01"),
]


def history(quantity: int = 10) -> bytes:
    """A file in the shape of no broker in particular: title lines, own headings, dates that can
    be read two ways, a sale written as a minus, and one share under a name nobody lists."""
    a, b, c = (secrets.token_hex(5) for _ in range(3))
    return (
        "Trade history,Client AB1234\n\n"
        "Deal No,Deal Date,Scrip,Buy/Sell,Qty,Net Rate,Exch\n"
        f'{a},03/11/2026,RELIANCE-EQ,B,{quantity},"2,331.50",NSE\n'
        f'{b},04/11/2026,RELIANCE-EQ,S,-4,"2,340.00",NSE\n'
        f"{c},05/11/2026,AVENUE SUPER,B,2,4000,NSE\n"
    ).encode()


def chosen(read: dict[str, Any], **values: Any) -> str:
    """The mapping of a person who takes the suggestions and adds what no heading tells."""
    headings = {column["name"]: column["column"] for column in read["columns"]}
    columns = {choice["field"]: choice["name"] for choice in read["suggested"]}
    columns |= {"TRADE_ID": "Deal No", "TRADE_DATE": "Deal Date", "PRICE": "Net Rate"}
    return json.dumps({
        "broker": "Example Securities", "header_row": read["header_row"], "date_order": "DAY_FIRST",
        "columns": [{"field": f, "column": headings[n], "name": n} for f, n in columns.items()],
        **values,
    })  # fmt: skip


async def holdings(p: Any, who: Any, account: str) -> dict[str, tuple[D, D]]:
    """What the ledger holds, by instrument: the quantity and its average cost."""
    found = await p.call("listPositions", who, account_id=account)
    return {
        item["instrument_id"]: (D(item["quantity"]), D(item["average_cost"]["amount"]))
        for item in found["items"]
        if D(item["quantity"])
    }


async def test_a_corrected_mapping_corrects_the_books_and_counts_nothing_twice(
    organisation: Any,
) -> None:
    """The dates are first read the wrong way round and one share is not recognised. The same file with the right order and the share's ISIN replaces the trades and adds the missing one; a third time changes nothing. The import keeps its mapping, and no order exists."""
    ws, p = organisation, organisation.platform
    who, data = ws.manager, history()
    read = await p.call("readImportColumns", who, file=data, data={"source": "GENERIC_CSV"})
    assert (read["header_row"], read["rows_total"], read["date_order_unclear"]) == (3, 3, False)
    assert {c["field"] for c in read["suggested"]} == {"SYMBOL", "SIDE", "QUANTITY", "EXCHANGE"}

    async def add(mapping: str) -> dict[str, Any]:
        form = {"account_id": ws.imported, "source": "GENERIC_CSV", "mapping": mapping}
        job = await p.call("createImport", who, file=data, data=form)
        assert (await p.call("getImport", who, import_id=job["import_id"]))["mapping"] == job["mapping"]  # fmt: skip
        await p.call("confirmImport", who, import_id=job["import_id"])
        await p.deliver()
        return job  # type: ignore[no-any-return]

    def counts(job: dict[str, Any]) -> tuple[int, ...]:
        c = job["counts"]
        return c["rows_new"], c["rows_amended"], c["rows_duplicate"], c["rows_unmapped"]

    before = await holdings(p, who, ws.imported)
    wrong = await add(chosen(read, date_order="MONTH_FIRST"))
    assert counts(wrong) == (2, 0, 0, 1) and wrong["unmapped_symbols"] == ["AVENUE SUPER"]
    assert wrong["sample"][0]["executed_at"].startswith("2026-03-10"), "read as 11 March"

    right = await add(chosen(read, isins={"AVENUE SUPER": "INE192R01011"}))
    assert counts(right) == (1, 2, 0, 0) and right["duplicate_of"] == wrong["import_id"]
    assert right["sample"][0]["executed_at"] == "2026-11-02T18:30:00Z"
    after = await holdings(p, who, ws.imported)
    assert before == {} and sorted(quantity for quantity, _ in after.values()) == [2, 6]

    again = await add(chosen(read, isins={"AVENUE SUPER": "INE192R01011"}))
    assert counts(again) == (0, 0, 3, 0)
    assert await holdings(p, who, ws.imported) == after
    other = json.loads(chosen(read, broker="Other", isins={"AVENUE SUPER": "INE192R01011"}))
    other["columns"] = [c for c in other["columns"] if c["field"] != "TRADE_ID"]
    assert counts(await add(json.dumps(other)))[0] == 0, "no choice adds a trade again"
    assert await holdings(p, who, ws.imported) == after
    assert (await p.call("listOrders", who))["items"] == []


async def test_the_web_and_the_phone_read_the_same_file_alike(
    site: Any, phone: Any, organisation: Any
) -> None:
    """A person chooses the columns on the web and on the phone, each into a new account. Both show the first rows as they were read, take the ISIN of the share that is not recognised, and end with the same holdings at the same cost."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, "/import")
    await page.get_by_label("Broker", exact=True).select_option(label="Another broker")
    await page.get_by_label("Account", exact=True).select_option(label="New imported account")
    await page.get_by_label("Name of the new account").fill("From the web")
    await page.get_by_label("Trade file").set_input_files(
        {"name": "web.csv", "mimeType": "text/csv", "buffer": history()}
    )
    await page.get_by_role("button", name="Read the file").click()
    await expect(page.get_by_role("heading", name="Which column is which?")).to_be_visible()
    await expect(page.get_by_label("Symbol or name")).to_have_value("3")
    await page.get_by_label("Name of the broker").fill("Example Securities")
    for label, heading in (
        ("Price of one, in rupees", "Net Rate"), ("Date", "Deal Date"), ("Trade number", "Deal No"),
    ):  # fmt: skip
        await page.get_by_label(label, exact=True).select_option(label=heading)
    await page.get_by_label("How dates are written").select_option(label="Day first, 31/12/2026")
    await page.get_by_role("button", name="Read the trades").click()
    first = page.get_by_role("table", name="First rows").get_by_role("row").nth(1)
    await expect(first).to_contain_text("NSE:RELIANCE")
    await page.get_by_label("ISIN of AVENUE SUPER").fill("INE192R01011")
    await page.get_by_role("button", name="Read the file again").click()
    await page.get_by_role("button", name="Add 3 trades").click()
    await expect(page.get_by_text("3 trades were added to the account.")).to_be_visible()
    assert site.complaints == []

    await phone.sign_in(ws.manager)
    await phone.section("Accounts")
    await phone.tap("Import trades")
    await phone.tap("Zerodha")
    await phone.tap("Another broker")
    await phone.tap("Account")
    await phone.tap("New imported account")
    await phone.enter("Name of the new account", "From the phone")
    await phone.choose_file("phone.csv", history())
    await phone.tap("Choose a file")
    await phone.tap("Read the file")
    await phone.enter("Name of the broker", "Example Securities")
    for label, heading in (
        ("Price of one, in rupees", "Net Rate"), ("Date", "Deal Date"), ("Trade number", "Deal No"),
        ("How dates are written", "Day first, 31/12/2026"),
    ):  # fmt: skip
        await phone.tap(label)
        await phone.tap(heading)
    await phone.tap("Read the trades")
    await phone.reach("Buy 10 NSE:RELIANCE")
    await phone.enter("ISIN of AVENUE SUPER", "INE192R01011")
    await phone.tap("Read the file again")
    await phone.tap("Add 3 trades")
    await phone.wait("3 trades were added to the account.")
    await p.deliver()

    await p.sign_in(ws.manager)
    accounts = {a["name"]: a for a in (await p.call("listAccounts", ws.manager))["items"]}
    assert {accounts[n]["broker"] for n in ("From the web", "From the phone")} == {"example_securities"}  # fmt: skip
    web, app = [
        await holdings(p, ws.manager, accounts[n]["account_id"])
        for n in ("From the web", "From the phone")
    ]
    assert web == app and sorted(quantity for quantity, _ in web.values()) == [2, 6]
