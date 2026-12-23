"""AT-10, operations: many orders at once while the venue, the network and the order
manager fail."""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models

WORKSPACES = 5
ORDERS = 12


@pytest.mark.at("AT-10")
@pytest.mark.req("V3-10.05", "V3-10.06")
@pytest.mark.scenario("AT-10.05")
async def test_load_and_failures_never_make_a_second_order(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sixty orders from five organisations arrive together, and every client sends each of
    them three times. The venue loses requests before it takes them and answers after it
    did, risk disappears while orders are arriving, and the order manager is restarted after. Each order is
    taken by the venue at most once, and what the ledger books is what the venue filled."""
    chance = random.Random(20261223)
    organisations = [organisation]
    while len(organisations) < WORKSPACES:
        organisations.append(await (await type(organisation).create(platform)).open_accounts())
    taken: Counter[str] = Counter()
    faults: Counter[str] = Counter()
    take = platform.venue.submit

    async def unreliable(order: models.Order) -> models.Order:
        fault = chance.choice(["none", "none", "lost before", "lost after", "slow"])
        faults[fault] += 1
        if fault == "lost before":
            raise ConnectionError("the request did not arrive")
        if fault == "slow":
            await asyncio.sleep(0.02)
        answer = await take(order)
        taken[order.order_id] += 1
        if fault == "lost after":
            raise ConnectionError("the answer did not arrive")
        return answer

    monkeypatch.setattr(platform.venue, "submit", unreliable)

    # Two clients of each organisation send only once risk is gone, and it stays gone until one
    # of them has an answer. On a slow machine every order could otherwise be past risk by then.
    risk_is_gone, sent_without_risk = asyncio.Event(), asyncio.Event()

    async def client(ws: Any, number: int) -> set[str]:
        """One order, sent three times under one key, as an app does that got no answer."""
        body = await ws.order()
        key = {"Idempotency-Key": f"load-{ws.tenant_id[-12:]}-{number:04d}"}
        made = set()
        late = number >= ORDERS - 2
        if late:
            await risk_is_gone.wait()
        for pause in (0, 0, 0.05):
            await asyncio.sleep(pause)
            answer = await platform.ask("submitOrder", ws.manager, json=body, headers=key)
            assert answer.status_code in {200, 201, 202, 409, 503}, answer.text
            if answer.is_success:
                made.add(answer.json()["order_id"])
            if late:
                sent_without_risk.set()
        return made

    async def trouble() -> None:
        while faults.total() < 15:
            await asyncio.sleep(0.005)
        platform.down.add("risk")
        risk_is_gone.set()
        await asyncio.sleep(0.4)
        await sent_without_risk.wait()
        platform.down.clear()

    results = await asyncio.gather(
        *(client(ws, n) for n in range(ORDERS) for ws in organisations), trouble()
    )
    made = [ids for ids in results if ids]
    assert all(len(ids) == 1 for ids in made), "one request became two orders"
    assert len(set().union(*made)) == len(made), "two requests share an order"

    await platform.restart_oms()
    for _ in range(4):
        await platform.deliver()

    assert faults["lost before"] and faults["lost after"] and faults["slow"], faults
    assert max(taken.values()) == 1, taken
    states: Counter[str] = Counter()
    for ws in organisations:
        orders = (await platform.call("listOrders", ws.manager, params={"limit": "100"}))["items"]
        states.update(order["state"] for order in orders)
        assert len(orders) <= ORDERS
        for order in orders:
            if Decimal(order["filled_quantity"]):
                assert taken[order["order_id"]] == 1, order
        filled = sum((Decimal(o["filled_quantity"]) for o in orders), Decimal(0))
        positions = await platform.call("listPositions", ws.manager, account_id=ws.account)
        assert sum((Decimal(p["quantity"]) for p in positions["items"]), Decimal(0)) == filled
    assert states["FILLED"] == len(taken) > 10, "every order the venue took is known as filled"
    assert states.total() > faults.total(), "some were refused because risk was gone"
