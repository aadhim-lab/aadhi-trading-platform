"""AT-17, abuse and failure: the order manager stops in the middle of its work."""

from __future__ import annotations

import asyncio
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models


@pytest.mark.at("AT-17")
@pytest.mark.req("V3-10.01", "V3-10.06")
@pytest.mark.scenario("AT-17.08")
@pytest.mark.parametrize("moment", ["before the venue has it", "after the venue has it"])
async def test_after_a_crash_the_state_is_back_and_nothing_is_sent_twice(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """One order rests at the venue. The order manager dies while sending a second, just
    before or just after the venue has it, and starts again with only its database. The
    person's app sends the second order again. The venue has received no order twice; the
    second one ends as filled or refused, as the venue knows it; the resting one still
    fills; and the ledger, although it hears of every fill twice, holds exactly the
    quantity the venue traded and risk holds nothing back."""
    ws = organisation
    received: Counter[str] = Counter()
    take = platform.venue.submit

    async def dies(order: models.Order) -> models.Order:
        if moment == "after the venue has it":
            received[order.order_id] += 1
            await take(order)
        raise asyncio.CancelledError  # the process is gone: nothing after this runs

    async def works(order: models.Order) -> models.Order:
        received[order.order_id] += 1
        return await take(order)

    monkeypatch.setattr(platform.venue, "submit", works)
    resting = await ws.resting_order()
    request = await ws.order()
    monkeypatch.setattr(platform.venue, "submit", dies)
    with pytest.raises(asyncio.CancelledError):  # a process that is gone answers nothing
        await platform.ask("submitOrder", ws.manager, json=request)
    [(state,)] = platform.sql(
        "SELECT state FROM oms.orders WHERE tenant_id = %s AND client_order_id = %s",
        [ws.tenant_id, request["client_order_id"]],
    )
    assert state == "SUBMITTING", "stored before the venue was asked"

    monkeypatch.setattr(platform.venue, "submit", works)
    await platform.restart_oms()
    again = await platform.call("submitOrder", ws.manager, json=request)
    assert again["state"] == "UNKNOWN", "not known yet, and not sent again"

    await platform.deliver()
    settled = await platform.call("getOrder", ws.manager, order_id=again["order_id"])
    expected = "FILLED" if moment == "after the venue has it" else "REJECTED"
    assert settled["state"] == expected
    platform.feed.move(ws.instrument, Decimal("0.95"))
    platform.advance(seconds=5)
    await platform.deliver()
    finished = await platform.call("getOrder", ws.manager, order_id=resting["order_id"])
    assert finished["state"] == "FILLED"
    assert all(times == 1 for times in received.values()), received

    # Every fill event is delivered a second time, as after a crash of the relay.
    fills = [
        body for _, body in platform.deliveries["ledger"]
        if body["events"][0]["event_type"] == "trade.fill/v1"
        and body["events"][0]["tenant_id"] == ws.tenant_id
    ]  # fmt: skip
    assert fills
    sender = await platform.service("oms", ws.tenant_id)
    for body in fills:
        repeated = await platform.call("applyLedgerEvents", sender, json=body)
        assert repeated["applied"] == 0 and repeated["duplicates"] == len(body["events"])
    bought = sum(Decimal(o["filled_quantity"]) for o in (settled, finished))
    positions = await platform.call("listPositions", ws.manager, account_id=ws.account)
    [position] = positions["items"]
    assert Decimal(position["quantity"]) == bought
    held = platform.sql(
        "SELECT count(*) FROM risk.reservations WHERE tenant_id = %s "
        "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
        [ws.tenant_id],
    )
    assert held == [(0,)]
