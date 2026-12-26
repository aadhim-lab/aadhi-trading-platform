"""AT-17, every client is told the same thing: a phone and a browser are two sign-ins of one
person, and the server is the only place where the state of trading lives. After a halt, a
lost connection or an order whose outcome is unknown, whichever client asks gets the same
answer, and sending again what was already sent makes no second order."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from typing import Any

import pytest
from aadhi_contracts import models

from .._browser import expect

pytestmark = [pytest.mark.at("AT-17"), pytest.mark.req("V3-25.12")]

SAME = ("order_id", "state", "state_sequence", "reason_codes", "filled_quantity", "simulated")


async def second_client(platform: Any, person: Any) -> Any:
    """The same person signed in somewhere else: another session and another token."""
    other = await platform.sign_in(copy.copy(person))
    assert other.token != person.token
    return other


async def orders(platform: Any, ws: Any, who: Any) -> dict[str, dict[str, Any]]:
    found = await platform.call("listOrders", who, params={"account_id": ws.account})
    return {o["order_id"]: {k: o[k] for k in SAME} for o in found["items"]}


async def halts(platform: Any, who: Any) -> list[tuple[str, str]]:
    found = await platform.call("listHalts", who)
    return sorted((h["halt_id"], h["status"]) for h in found["items"])


@pytest.mark.req("V3-11.12", "V3-04.12")
@pytest.mark.scenario("AT-17.13")
async def test_after_a_halt_every_client_sees_the_same_stop_and_the_same_orders(
    platform: Any, organisation: Any
) -> None:
    """The browser stops the account. The phone, which sent nothing and was told nothing,
    asks the server and gets the same halt, the same cancelled order and the same refusal."""
    ws = organisation
    browser = ws.manager
    phone = await second_client(platform, browser)
    resting = await ws.resting_order()
    halt = await ws.halt(browser)
    for _ in range(2):
        await platform.work()

    assert await halts(platform, phone) == await halts(platform, browser)
    assert (halt["halt_id"], "ACTIVE") in await halts(platform, phone)
    assert await orders(platform, ws, phone) == await orders(platform, ws, browser)
    assert (await orders(platform, ws, phone))[resting["order_id"]]["state"] == "CANCELED"
    for client in (phone, browser):
        standing = await platform.call("getRiskStatus", client, account_id=ws.account)
        assert standing["simulated"] is True
        placed = await platform.call("submitOrder", client, json=await ws.order())
        ws.own(placed["order_id"], placed["intent"]["intent_id"], placed["intent"]["decision_id"])
        assert placed["state"] == "RISK_REJECTED" and placed["reason_codes"][0] == "HALTED"


@pytest.mark.req("V3-10.05", "V3-04.12")
@pytest.mark.scenario("AT-17.14")
async def test_sending_again_after_a_lost_connection_makes_no_second_order(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client sends an order and loses its connection before the answer. It signs in
    again and sends the same order, once with the key it used and once, from the other
    client, with a new key. There is one order, and both are told about that one."""
    ws = organisation
    browser = ws.manager
    take = platform.venue.submit
    sent: list[str] = []

    async def counted(order: models.Order) -> models.Order:
        sent.append(order.order_id)
        return await take(order)

    monkeypatch.setattr(platform.venue, "submit", counted)
    request = await ws.order()
    key = {"Idempotency-Key": "acceptance-reconnect-0001"}
    first = await platform.call("submitOrder", browser, json=request, headers=key)
    ws.own(first["order_id"], first["intent"]["intent_id"], first["intent"]["decision_id"])

    browser = await platform.sign_in(browser)
    again = await platform.call("submitOrder", browser, json=request, headers=key)
    phone = await second_client(platform, browser)
    elsewhere = await platform.ask("submitOrder", phone, json=request)

    assert again["order_id"] == first["order_id"]
    if elsewhere.is_success:
        assert elsewhere.json()["order_id"] == first["order_id"]
    else:
        assert elsewhere.status_code == 409, elsewhere.text
    listed = await orders(platform, ws, phone)
    assert list(listed) == [first["order_id"]]
    [(stored,)] = platform.sql(
        "SELECT count(*) FROM oms.orders WHERE tenant_id = %s AND client_order_id = %s",
        [ws.tenant_id, request["client_order_id"]],
    )
    assert stored == 1
    assert sent == [first["order_id"]], "sent to the venue once"


@pytest.mark.req("V3-10.06")
@pytest.mark.scenario("AT-17.15")
async def test_an_unknown_order_is_unknown_to_every_client_and_is_never_sent_again(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The venue takes an order and answers nothing. Both clients are told UNKNOWN, neither
    is told it failed, sending it again gives the same UNKNOWN order and nothing new reaches
    the venue. When the venue answers, both see the one fill."""
    ws = organisation
    browser = ws.manager
    phone = await second_client(platform, browser)
    take = platform.venue.submit
    sent: list[str] = []

    async def lost(*_: Any, **__: Any) -> Any:
        raise ConnectionError("the venue does not answer")

    async def takes_and_is_gone(order: models.Order) -> models.Order:
        sent.append(order.order_id)
        await take(order)
        raise ConnectionError("the venue does not answer")

    request = await ws.order()
    with monkeypatch.context() as outage:
        for name in ("query", "cancel", "advance"):
            outage.setattr(platform.venue, name, lost)
        outage.setattr(platform.venue, "submit", takes_and_is_gone)
        order = await platform.call("submitOrder", browser, json=request)
        ws.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
        assert order["state"] == "UNKNOWN"
        for _ in range(2):
            await platform.work()
        again = await platform.ask("submitOrder", phone, json=request)
        if again.is_success:
            assert again.json()["order_id"] == order["order_id"]
            assert again.json()["state"] == "UNKNOWN"
        else:
            assert again.status_code == 409, again.text
        seen = [await orders(platform, ws, client) for client in (browser, phone)]
        assert seen[0] == seen[1]
        assert seen[0][order["order_id"]]["state"] == "UNKNOWN"
        assert sent == [order["order_id"]], "sent to the venue once"

    await platform.deliver()
    seen = [await orders(platform, ws, client) for client in (browser, phone)]
    assert seen[0] == seen[1] and seen[0][order["order_id"]]["state"] == "FILLED"
    assert sent == [order["order_id"]]


@pytest.mark.req("V3-13.01", "V3-04.10")
@pytest.mark.scenario("AT-17.21")
async def test_an_open_page_catches_up_after_its_live_connection_was_lost(
    site: Any, organisation: Any
) -> None:
    """The live connection of an open page breaks and cannot come back for a while. The order on
    the page is cancelled meanwhile, and nothing tells the page. When the connection is back,
    the server says to fetch again, and the page does so before its own timer would."""
    ws, p = organisation, organisation.platform
    resting = await ws.resting_order()
    page = await site.signed_in(ws.manager, "/")
    connected: list[Any] = []
    allowed = True
    heard: list[str] = []

    async def through(line: Any) -> None:
        if not allowed:
            await line.close()
            return
        server = line.connect_to_server()

        def pass_on(message: Any) -> None:
            heard.append(json.loads(message)["kind"])
            line.send(message)

        server.on_message(pass_on)
        connected.append(line)

    await page.route_web_socket(re.compile(r"/v1/stream"), through)
    await page.goto("/trade")
    row = page.get_by_role("table", name="Orders").locator("tbody").get_by_role("row")
    await expect(row.get_by_text("Working", exact=True)).to_be_visible()
    for _ in range(100):
        if "READY" in heard:
            break
        await asyncio.sleep(0.1)
    assert heard.count("READY") == 1

    allowed = False
    for line in connected:
        await line.close()
    heard.clear()
    await p.call("cancelOrder", ws.manager, order_id=resting["order_id"])
    await p.work()
    assert (await p.call("getOrder", ws.manager, order_id=resting["order_id"]))["state"] == "CANCELED"  # fmt: skip
    await asyncio.sleep(1)
    assert heard == [], "nothing reaches the page"

    fetched: list[float] = []
    page.on("request", lambda r: fetched.append(time.monotonic()) if "/v1/orders" in r.url else None)  # fmt: skip
    allowed = True
    for _ in range(300):
        if "READY" in heard:
            break
        await asyncio.sleep(0.1)
    back = time.monotonic()
    assert heard[0] == "READY"
    await expect(row.get_by_text("Cancelled", exact=True)).to_be_visible(timeout=3000)
    await asyncio.sleep(1.5)
    assert any(at >= back - 0.2 for at in fetched), "fetched at once, because it was told to"
    assert site.complaints == []
