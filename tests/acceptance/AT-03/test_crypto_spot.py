"""AT-03, crypto spot: a market that never closes, traded at its own precision."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-03")


@pytest.mark.scenario("AT-03.08")
@pytest.mark.req("V3-02.07")
async def test_crypto_trades_at_the_weekend_in_its_own_steps(
    platform: Any, organisation: Any
) -> None:
    """On a Saturday the simulated bitcoin market has a fresh price and fills an order one
    step above its smallest size, to the digit. A size between two steps is refused. An exchange that closes for the weekend does not trade."""
    ws, p, who = organisation, platform, organisation.manager
    today = p.market_clock()
    saturday = (today + timedelta(days=(5 - today.weekday()) % 7)).replace(hour=6, minute=30)
    if saturday <= today:
        saturday += timedelta(days=7)
    p.advance(seconds=(saturday - today).total_seconds())
    assert p.market_clock().weekday() == 5

    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    assert terms["asset_class"] == "CRYPTO_SPOT"
    step, smallest = Decimal(terms["lot_size"]), Decimal(terms["min_quantity"])
    assert step < 1, "a coin is divisible"
    quote = (await p.call("getQuotes", who, params={"instrument_ids": ws.instrument}))["items"][0]
    assert quote["stale"] is False
    wanted = smallest + step
    filled = await p.call("submitOrder", who, json=await ws.order(quantity=str(wanted)))
    assert filled["state"] == "FILLED" and Decimal(filled["filled_quantity"]) == wanted
    between = await p.ask(
        "submitOrder", who, json=await ws.order(quantity=str(smallest + step / 2))
    )
    assert not between.is_success or between.json()["state"].endswith("REJECTED"), between.text

    found = await p.call("listInstruments", who, params={"q": "SIMBANK", "venue": "SIM"})
    share = found["items"][0]["instrument_id"]
    closed = await p.ask("submitOrder", who, json=await ws.order(instrument_id=share, quantity="1"))
    assert not closed.is_success or closed.json()["state"].endswith("REJECTED"), closed.text
    await p.deliver()
    [position] = (await p.call("listPositions", who, account_id=ws.account))["items"]
    assert position["instrument_id"] == ws.instrument, "nothing but the coins was bought"
