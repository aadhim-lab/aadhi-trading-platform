"""AT-02, what goes on while no page and no app is open, and what a page without a connection
does with an order. The whole platform takes part, with the real web app in a real browser."""

from __future__ import annotations

import asyncio
import re
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.bots import worker

from .._browser import expect

pytestmark = [pytest.mark.at("AT-02"), pytest.mark.req("V3-04.12")]

EVERY_CANDLE = {
    "spec_version": 1, "kind": "DCA", "interval": "15m",
    "params": {"amount": "5000", "every_bars": 1, "max_buys": None, "take_profit_pct": None},
    "risk": {"stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None},
    "tunable": {},
}  # fmt: skip


async def orders(ws: Any) -> list[dict[str, Any]]:
    found = await ws.platform.call("listOrders", ws.manager, params={"account_id": ws.account})
    return list(found["items"])


@pytest.mark.scenario("AT-02.22")
async def test_the_server_goes_on_when_every_client_is_closed(site: Any, organisation: Any) -> None:
    """A person sets a price alert, leaves an order waiting and starts a bot on the web. Then
    the browser is closed and their session ended, so nobody is there. The price falls and
    time passes. The waiting order is filled, the bot has bought and the alert is reached, all
    before the person signs in again and finds them."""
    ws, p = organisation, organisation.platform
    waiting = await ws.resting_order()
    version = await ws.strategy_version(EVERY_CANDLE, "DCA", "Regular buying")
    bot = await ws.bot(
        version, await ws.mandate(version),
        parameters={"capital": {"amount": "50000", "currency": "INR"}},
    )  # fmt: skip
    page = await site.signed_in(ws.manager, f"/markets/{ws.instrument}")
    level = Decimal(waiting["intent"]["limit_price"]).quantize(Decimal(1))
    await page.get_by_label("Price (INR)").fill(str(level))
    await page.get_by_role("button", name="Set the alert").click()
    await expect(page.get_by_text("Alert set.")).to_be_visible()
    await page.goto(f"/bots/{bot}")
    main = page.get_by_role("main")
    await main.get_by_role("button", name="Start", exact=True).click()
    await page.get_by_role("dialog").get_by_role("button", name=re.compile("Start")).click()
    await expect(main.get_by_text("Running", exact=True)).to_be_visible()

    for context in site.contexts:
        await context.close()
    for session in (await p.call("listSessions", ws.manager))["items"]:
        if not session["current"]:
            await p.call("revokeSession", ws.manager, session_id=session["session_id"])
    [own] = (await p.call("listSessions", ws.manager))["items"]
    await p.call("revokeSession", ws.manager, session_id=own["session_id"])
    assert (await p.ask("getMe", ws.manager)).status_code == 401, "nobody is signed in"

    p.feed.move(ws.instrument, Decimal("0.97"))
    p.advance(minutes=15)
    await worker.pump(p.apps["oms"].state.bots)

    def states() -> tuple[Any, ...]:
        [(filled,)] = p.sql(
            "SELECT count(*) FROM oms.orders WHERE order_id = %s AND state = 'FILLED'",
            [waiting["order_id"]],
        )
        [(bought,)] = p.sql(
            "SELECT count(*) FROM oms.orders WHERE tenant_id = %s AND order_id <> %s",
            [ws.tenant_id, waiting["order_id"]],
        )
        return filled, bought

    for _ in range(50):
        if states() == (1, 1):
            break
        await asyncio.sleep(0.2)
    assert states() == (1, 1), "the waiting order is filled and the bot has bought"

    page = await site.signed_in(ws.manager, "/portfolio")
    await page.get_by_role("link", name="Alerts, 1 not seen yet").click()
    notice = page.get_by_role("list", name="Reached prices").get_by_role("listitem")
    await expect(notice).to_contain_text("BTCINR")
    await page.goto("/trade")
    listed = page.get_by_role("table", name="Orders").locator("tbody").get_by_role("row")
    await expect(listed).to_have_count(2)
    await expect(listed.get_by_text("Filled", exact=True)).to_have_count(2)
    await p.sign_in(ws.manager)
    [alert] = (await p.call("listPriceAlerts", ws.manager))["items"]
    assert alert["status"] == "TRIGGERED"
    assert sorted(o["intent"]["source"] for o in await orders(ws)) == ["BOT", "MANUAL"]
    # The next tests share the scheduler with this bot.
    await p.call("controlBot", ws.manager, bot_id=bot, action="stop")
    assert site.complaints == []


@pytest.mark.scenario("AT-02.23")
async def test_a_page_without_a_connection_keeps_no_order_for_later(
    site: Any, organisation: Any
) -> None:
    """The connection goes while an order is being reviewed on the web. The order is shown as
    not answered and is not sent by itself when the connection returns. The page finds that
    the server has no record of it, and only a person sends it again, once."""
    ws = organisation
    page = await site.signed_in(ws.manager, f"/trade?instrument={ws.instrument}")
    ticket = page.get_by_role("main")
    await ticket.get_by_label("Order type").select_option(label="Market")
    await ticket.get_by_label("Quantity").fill("0.0005")
    await ticket.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog")
    await expect(review.get_by_text("Would be accepted")).to_be_visible()

    await page.context.set_offline(True)
    await review.get_by_role("button", name="Place simulated buy order").click()
    await expect(ticket.get_by_text("No answer came back for this order.")).to_be_visible()
    await page.context.set_offline(False)
    await asyncio.sleep(5)
    assert await orders(ws) == [], "nothing waited for the connection"
    await ticket.get_by_role("button", name="Check this order").click()
    await expect(
        ticket.get_by_text(re.compile("The order manager has no record of it"))
    ).to_be_visible()
    assert await orders(ws) == []
    await ticket.get_by_role("button", name="Send it again").click()
    await expect(page.get_by_role("dialog").get_by_text("Filled").first).to_be_visible()
    [order] = await orders(ws)
    assert order["state"] == "FILLED" and order["simulated"] is True
    assert site.complaints == []
