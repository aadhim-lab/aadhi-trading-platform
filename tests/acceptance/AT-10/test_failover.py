"""AT-10, operations: the order manager is cut off in the middle of its work and another one
takes over."""

from __future__ import annotations

import asyncio
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from aadhi_adapter_paper.venue import PaperVenue
from aadhi_contracts import models
from aadhi_oms.orders import worker
from aadhi_sdk.errors import ApiError

pytestmark = [pytest.mark.at("AT-10"), pytest.mark.req("V3-16.04", "V3-17.10")]
LEAD = 8.0
"""Orders are sent only with three seconds of it left, so this leaves five for the six orders."""


class _Exchange(PaperVenue):
    """A venue that is a place of its own: it keeps its orders whoever leads."""

    def forget(self) -> None:
        pass


class _From:
    """The venue as one order manager reaches it."""

    def __init__(self, venue: PaperVenue, submit: Any) -> None:
        self._venue, self.submit = venue, submit

    def __getattr__(self, name: str) -> Any:
        return getattr(self._venue, name)


def _serve(platform: Any, oms: Any) -> None:
    """Requests and the background work go to this order manager now."""
    platform.oms = platform.apps["oms"].state.oms = oms


async def _below_the_market(ws: Any) -> str:
    """A price at which an order to buy waits."""
    terms = await ws.platform.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    quotes = await ws.platform.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument})  # fmt: skip
    tick = Decimal(terms["tick_size"])
    price = Decimal(quotes["items"][0]["bid"]) * Decimal("0.99")
    return format(price // tick * tick, "f")


async def _lead(oms: Any) -> int:
    epoch = await oms.leader.hold()
    assert epoch is not None and not oms.leader.active
    assert await worker.lead(oms, None) == epoch and oms.leader.active
    return int(epoch)


@pytest.mark.scenario("AT-10.03")
@pytest.mark.parametrize("venue_lives", ["apart from the order manager", "inside it"])
async def test_a_failover_loses_no_order_and_makes_no_second_one(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch, venue_lives: str
) -> None:
    """The first order manager is cut off while orders are on their way to the venue and
    another rests there. A second one takes over, the clients repeat what got no answer, and
    then the first one wakes up and tries to finish. Each order exists once, the venue took it
    at most once, and what the platform books is what the venue filled."""
    ws = organisation
    platform.sql("UPDATE oms.execution_leader SET held_until = now()")
    quotes, calendars = platform.venue._quotes, platform.venue._calendar_of

    def venue() -> PaperVenue:
        kind = _Exchange if venue_lives == "apart from the order manager" else PaperVenue
        return kind(quotes, calendar_of=calendars, clock=platform.market_clock)

    shared = venue()
    second_venue = shared if isinstance(shared, _Exchange) else venue()
    first = platform.another_oms(shared, lead_seconds=LEAD)
    second = platform.another_oms(second_venue, lead_seconds=LEAD)
    taken: Counter[str] = Counter()
    cut, back = asyncio.Event(), asyncio.Event()
    asleep: list[str] = []

    def counted(target: PaperVenue) -> None:
        take = target.submit

        async def submit(order: models.Order) -> models.Order:
            taken[order.order_id] += 1
            return await take(order)

        monkeypatch.setattr(target, "submit", submit)

    counted(shared)
    if second_venue is not shared:
        counted(second_venue)

    async def submit_from_first(order: models.Order) -> models.Order:
        """Once cut off, every other order never reaches the venue. The rest do, and only
        the answer is lost."""
        if not cut.is_set():
            return await shared.submit(order)
        asleep.append(order.order_id)
        arrives = len(asleep) % 2 == 1
        answer = await shared.submit(order) if arrives else None
        await back.wait()
        if answer is None:
            raise ConnectionError("the network was gone")
        return answer

    first.venue = _From(shared, submit_from_first)

    _serve(platform, first)
    epoch = await _lead(first)
    done = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert done["state"] == "FILLED"
    low = {**await ws.order(), "type": "LIMIT", "limit_price": await _below_the_market(ws)}
    resting = await platform.call("submitOrder", ws.manager, json=low)
    assert resting["state"] in ("ACKNOWLEDGED", "WORKING")

    # A standby takes no order and keeps nothing of it.
    assert await second.leader.hold() is None
    _serve(platform, second)
    refused = await platform.ask("submitOrder", ws.manager, json=await ws.order())
    assert refused.status_code == 503, refused.text
    _serve(platform, first)

    # The first one is cut off with six orders under way. Their clients get no answer. It has
    # just renewed its lead, as a running one does every two seconds, however slow this machine.
    bodies = [await ws.order() for _ in range(6)]
    assert await first.leader.hold() == epoch
    cut.set()

    async def send(body: dict[str, Any]) -> Any:
        try:
            return await platform.ask("submitOrder", ws.manager, json=body)
        except ApiError as error:
            return error

    lost = [asyncio.create_task(send(body)) for body in bodies]
    async with asyncio.timeout(20):
        while len(asleep) < len(bodies):
            await asyncio.sleep(0.02)

    # It renews nothing any more. The second one gets the lead when it has run out, not before.
    async with asyncio.timeout(LEAD + 10):
        while await second.leader.hold() is None:
            await asyncio.sleep(0.2)
    _serve(platform, second)
    early = await platform.ask("submitOrder", ws.manager, json=await ws.order())
    assert early.status_code == 503, "it has not yet made sure of what it took over"
    assert await _lead(second) > epoch

    again = await asyncio.gather(
        *(platform.call("submitOrder", ws.manager, json=body) for body in bodies)
    )

    # The first one comes back, still believing that it leads, and goes on where it stopped.
    assert first.leader.active
    before = dict(taken)
    back.set()
    settled = {order["order_id"]: order["state"] for order in again}
    for answer in await asyncio.gather(*lost):
        # It says that it does not know, or what the second one has settled. Never its own view.
        if getattr(answer, "status_code", 503) != 503:
            told = answer.json()
            assert told["state"] == settled[told["order_id"]]
    await worker.pump(first)
    with pytest.raises(ApiError):
        await first.cancel(ws.tenant_id, resting["order_id"])
    assert await first.leader.hold() is None and not first.leader.active
    assert dict(taken) == before, "it sent something after it lost the lead"

    fresh = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert fresh["state"] == "FILLED"
    for _ in range(3):
        await second.leader.hold()
        await platform.deliver()
    listed = await platform.call("listOrders", ws.manager, params={"limit": "100"})
    orders = {order["order_id"]: order for order in listed["items"]}
    assert len(orders) == 1 + 1 + len(bodies) + 1, "an order was lost or made twice"
    assert {order["order_id"] for order in again} <= set(orders)
    assert max(taken.values()) == 1, taken
    assert orders[resting["order_id"]]["state"] == resting["state"]
    states = Counter(orders[order["order_id"]]["state"] for order in again)
    if second_venue is shared:
        # What the venue had taken is found there; what never arrived ends, unsent.
        assert states == {"FILLED": 3, "REJECTED": 3}
    else:
        # The venue was in the process that is gone, and its fills were never told to anyone.
        assert states == {"REJECTED": 6}

    # The resting order still works at its venue and can be ended by the second one.
    ended = await platform.call("cancelOrder", ws.manager, order_id=resting["order_id"])
    assert ended["state"] == "CANCELED"
    await platform.deliver()
    filled = sum((Decimal(o["filled_quantity"]) for o in orders.values()), Decimal(0))
    positions = await platform.call("listPositions", ws.manager, account_id=ws.account)
    assert sum((Decimal(p["quantity"]) for p in positions["items"]), Decimal(0)) == filled > 0
    held = platform.sql("SELECT count(*) FROM risk.reservations WHERE account_id = %s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')", [ws.account])  # fmt: skip
    assert held[0][0] == 0, "money is still held for an order that has ended"
