"""AT-21.10: a plain description of the trades somebody imported (ADR 0084)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from playwright.async_api import expect

pytestmark = [
    pytest.mark.at("AT-21"),
    pytest.mark.scenario("AT-21.10"),
    pytest.mark.req("V3-29.06"),
]

SHARES = {
    "RELIANCE": "INE002A01018", "TCS": "INE467B01029", "INFY": "INE009A01021",
    "SBIN": "INE062A01020",
}  # fmt: skip


class File:
    """A Zerodha tradebook written trade by trade."""

    def __init__(self) -> None:
        self.rows: list[str] = []
        self.orders = 0

    def order(self, symbol: str, side: str, at: datetime, *fills: tuple[int, str]) -> None:
        self.orders += 1
        for n, (quantity, price) in enumerate(fills):
            moment = (at + timedelta(seconds=n)).isoformat()
            self.rows.append(
                f"{symbol},{SHARES[symbol]},{at.date()},NSE,EQ,EQ,{side},false,{quantity},{price},"
                f"88{len(self.rows):06d},12{self.orders:014d},{moment}"
            )

    def bytes(self) -> bytes:
        head = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"  # fmt: skip
        return "\n".join([head, *self.rows, ""]).encode()


def history() -> File:
    """Twelve weeks of day trades. After each losing Monday somebody buys again within
    minutes, and more. Before them, shares are sold that this file never bought."""
    file = File()
    start = datetime(2026, 8, 3, 9, 30)  # noqa: DTZ001 - the file has Indian time and no zone
    file.order("SBIN", "sell", start - timedelta(days=3), (100, "810.00"))
    for week in range(12):
        lost, won = start + timedelta(weeks=week), start + timedelta(weeks=week, days=2)
        file.order("RELIANCE", "buy", lost, (10, "1400.00"))
        file.order("RELIANCE", "sell", lost + timedelta(hours=1), (4, "1380.00"), (6, "1379.50"))
        file.order("TCS", "buy", lost + timedelta(hours=1, minutes=10), (20, "3000.00"))
        file.order("TCS", "sell", lost + timedelta(hours=3), (20, "2990.00"))
        file.order("INFY", "buy", won, (10, "1500.00"))
        file.order("INFY", "sell", won + timedelta(hours=2), (10, "1512.00"))
    # Gained before charges and not after them; and one that is still held.
    file.order("SBIN", "buy", start + timedelta(weeks=12), (10, "800.00"))
    file.order("SBIN", "sell", start + timedelta(weeks=12, days=1), (10, "800.50"))
    file.order("INFY", "buy", start + timedelta(weeks=12, days=2), (1, "1500.00"))
    return file


async def test_the_checkup_agrees_with_the_books_and_the_costs(site: Any, organisation: Any) -> None:  # fmt: skip
    """The result before charges is the sum of every sale less its purchase, worked out here by hand. The charges are those cost analysis has for the same orders. The person sees the same figures on the web, with what is not counted and that it is no advice. A service is refused."""
    ws, p = organisation, organisation.platform
    who, file = ws.manager, history()
    job = await p.call(
        "createImport", who, file=file.bytes(),
        data={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
    )  # fmt: skip
    await p.call("confirmImport", who, import_id=job["import_id"])
    await p.deliver()

    found = await p.call("getTradeCheckup", who, account_id=ws.imported)
    [result] = found["results"]
    # Each week: 4 x -20 and 6 x -20.50, 20 x -10, 10 x 12. Then 10 x 0.50.
    gross = 12 * (D(-80) + D(-123) + D(-200) + D(120)) + D(5)
    assert result["basis"] == "AFTER_CHARGES", found["absences"]
    assert D(result["result_before_charges"]) == gross
    assert result["trades"] == 3 * 12 + 1, "an order in two parts is one trade"
    assert result["turned_by_charges"] >= 1
    assert found["orders"] == file.orders
    assert found["left_out"] == {
        "sales_without_purchase": 1, "open_positions": 1, "ended_contracts": 0,
        "orders_without_time": 0,
    }  # fmt: skip

    costs = await p.call("listOrderTca", who, params={"account_id": ws.imported, "limit": 500})
    assert len(costs["items"]) == file.orders
    every = sum(D(c["explicit_costs"]["total"]) for c in costs["items"])
    # Left out: the sale with no purchase (the oldest) and the purchase still held (the newest).
    apart = [costs["items"][0], costs["items"][-1]]
    used = every - sum(D(c["explicit_costs"]["total"]) for c in apart)
    assert D(result["charges"]) == used
    assert D(result["result"]) == gross - used

    again = next(c for c in result["comparisons"] if c["habit"] == "QUICK_REENTRY")
    assert D(again["after_loss"]["value"]) >= D("0.3")
    assert again["after_loss"]["cases"] >= 24 and again["after_gain"]["cases"] >= 1
    refused = await p.ask(
        "getTradeCheckup", await p.service("research", ws.tenant_id), account_id=ws.imported
    )
    assert refused.status_code == 403

    page = await site.signed_in(who, "/portfolio")
    await page.evaluate("id => localStorage.setItem('aq_account', id)", ws.imported)
    await page.reload()
    await page.get_by_role("link", name="Trade check-up").click()
    await expect(page.get_by_role("heading", name="Trade check-up")).to_be_visible()
    shown = f"{abs(D(result['result'])):,.2f}"
    await expect(page.get_by_text(shown).first).to_be_visible()
    await expect(page.get_by_text("1 order sold shares that were not bought in the file")).to_be_visible()  # fmt: skip
    await expect(page.get_by_text("It is not advice")).to_be_visible()
    if folder := os.environ.get("AADHI_SCREENSHOTS"):
        await page.screenshot(path=f"{folder}/checkup.png", full_page=True)
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path=f"{folder}/checkup-phone.png", full_page=True)
    assert site.complaints == []
