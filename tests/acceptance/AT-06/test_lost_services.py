"""AT-06.17: with any one of the things a decision needs gone, nothing new is taken on and
what is resting in the market can still be cancelled."""

from __future__ import annotations

import pytest

from .._platform import Platform, Workspace


@pytest.mark.scenario("AT-06.17")
@pytest.mark.req("V3-05.09")
@pytest.mark.parametrize("lost", ["risk", "data", "ledger", "passport", "prices"])
async def test_a_lost_service_stops_new_orders_and_never_a_cancel(
    platform: Platform, organisation: Workspace, lost: str
) -> None:
    """Risk, the market data service, the account's value, the signed record or the prices
    themselves are lost while an order rests. A new order is refused, the resting one is
    cancelled, and once the service is back what risk held is given back and trading goes
    on."""
    p, ws, who = platform, organisation, organisation.manager
    resting = await ws.resting_order()
    await p.deliver()
    order = await ws.order()
    taken = len(p.venue._books)
    if lost == "prices":
        p.feed.silent.add(ws.instrument)
        p.advance(minutes=5)
    else:
        p.down.add(lost)

    refused = await p.call("submitOrder", who, json=order)
    assert refused["state"] in {"RISK_REJECTED", "REJECTED"} and refused["fills"] == []
    # Old prices are known to be old. Of a service that does not answer nothing is known.
    why = "STALE_DATA" if lost == "prices" else "INCOMPLETE_EVIDENCE"
    assert refused["reason_codes"] == [why], refused
    cancelled = await p.call("cancelOrder", who, order_id=resting["order_id"])
    assert cancelled["state"] == "CANCELED"
    assert len(p.venue._books) == taken

    p.down.clear()
    p.feed.silent.clear()
    for _ in range(3):
        await p.deliver()
    [(held,)] = p.sql(
        "SELECT count(*) FROM risk.reservations WHERE account_id = %s "
        "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
        [ws.account],
    )
    assert held == 0
    assert (await p.call("submitOrder", who, json=await ws.order()))["state"] == "FILLED"
