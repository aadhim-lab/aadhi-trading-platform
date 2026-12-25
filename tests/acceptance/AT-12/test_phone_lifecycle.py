"""AT-12, the phone app when the connection goes, when it is killed and when it is upgraded. The
pipeline runs these on an emulator with the installed app and the phone's own key store
(``_phone.py``); the connection is one that the test cuts (``Line``).
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest

pytestmark = [pytest.mark.at("AT-12"), pytest.mark.scenario("AT-12.04")]
OFFLINE = "Cannot reach the server"


async def review_an_order(phone: Any) -> None:
    await phone.section("Trade")
    await phone.tap("New order")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.tap("Limit")
    await phone.tap("Market")
    await phone.enter("Quantity", "0.0005")
    await phone.tap("Review order")
    await phone.reach("Would be accepted")


async def orders(ws: Any) -> list[dict[str, Any]]:
    return list((await ws.platform.call("listOrders", ws.manager))["items"])


@pytest.mark.req("V3-04.12", "V3-29.01")
async def test_without_a_connection_the_figures_stay_and_no_order_is_kept_for_later(
    installed_phone: Any, phone_line: Any, organisation: Any
) -> None:
    """When the connection goes, the portfolio stays on the screen beside a notice that the server cannot be reached. An order confirmed then is shown as not confirmed and is not sent by itself when the connection returns. The app finds that the server has no record of it, and only a person sends it again, once."""
    ws = organisation
    async with installed_phone.opened() as phone:
        await phone.sign_in(ws.manager)
        await phone.section("Portfolio")
        before = await phone.reach("Equity")
        await phone.section("Home")
        await phone_line.cut()
        await phone.section("Portfolio")
        await phone.reach(OFFLINE)
        seen = await phone.reach("Equity")
        kept = before[before.index("Equity") + 1]
        assert kept in seen, seen
        assert any(text.startswith("Simulated") for text in seen), seen

        await phone_line.restore()
        await phone.section("Home")
        await phone.section("Portfolio")
        assert OFFLINE not in await phone.reach("Equity"), "it works again, still signed in"

        await review_an_order(phone)
        await phone_line.cut()
        seen = await phone.tap("Place simulated buy order")
        assert "Order not confirmed" in seen, seen
        await phone_line.restore()
        await asyncio.sleep(5)
        assert await orders(ws) == [], "nothing waited for the connection"
        await phone.tap("Check this order")
        await phone.reach("The order manager has no record of it.")
        assert await orders(ws) == []
        await phone.tap("Send it again")
        [order] = await orders(ws)
        assert order["state"] == "FILLED" and order["simulated"] is True


@pytest.mark.req("V3-04.12")
async def test_an_order_whose_answer_was_lost_is_found_and_not_placed_twice(
    installed_phone: Any, phone_line: Any, organisation: Any
) -> None:
    """The server takes the order and the connection breaks before its answer arrives. The app says that the order is not confirmed; checking it shows the one order the server holds."""
    ws = organisation
    async with installed_phone.opened() as phone:
        await phone.sign_in(ws.manager)
        await review_an_order(phone)
        phone_line.lose_answers = True
        seen = await phone.tap("Place simulated buy order")
        assert "Order not confirmed" in seen, seen
        [placed] = await orders(ws)
        phone_line.lose_answers = False
        seen = await phone.tap("Check this order")
        assert "Filled" in seen, seen
        assert [o["order_id"] for o in await orders(ws)] == [placed["order_id"]]
        assert Decimal(placed["filled_quantity"]) == Decimal("0.0005")


@pytest.mark.req("V3-04.11", "V3-04.12")
async def test_a_killed_app_starts_without_a_connection_and_goes_on_when_it_returns(
    installed_phone: Any, phone_line: Any, organisation: Any
) -> None:
    """The app is killed and opened again with no connection. It says so and shows no figure, and it does not sign the person out: when the connection is back, one touch opens the workspace."""
    ws = organisation
    async with installed_phone.opened() as phone:
        await phone.sign_in(ws.manager)
    await phone_line.cut()
    async with installed_phone.opened() as phone:
        seen = await phone.wait(OFFLINE)
        assert "Password" not in seen and "Portfolio" not in seen, seen
        await phone_line.restore()
        await phone.tap("Try again")
        await phone.section("Portfolio")
        await phone.reach("Equity")


@pytest.mark.req("V3-04.11", "V3-04.13")
async def test_an_upgrade_keeps_the_person_signed_in_and_the_app_working(
    installed_phone: Any, organisation: Any
) -> None:
    """A build with a higher number is installed over the one in use. The person is still signed in, sees the order placed before and can place another."""
    ws = organisation
    async with installed_phone.opened() as phone:
        await phone.sign_in(ws.manager)
        await review_an_order(phone)
        assert "Filled" in await phone.tap("Place simulated buy order")
    await installed_phone.install(2)
    async with installed_phone.opened() as phone:
        await phone.wait("Home")
        await phone.section("Portfolio")
        await phone.reach("BTCINR")
        await review_an_order(phone)
        assert "Filled" in await phone.tap("Place simulated buy order")
    held = await orders(ws)
    assert [o["state"] for o in held] == ["FILLED", "FILLED"]
