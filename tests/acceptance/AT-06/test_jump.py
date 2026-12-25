"""AT-06.20: the pause while a price jumps, on the daily prices the data service serves."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from itertools import pairwise
from statistics import median
from typing import Any

import pytest

from .._platform import Platform, Workspace


async def _movement(p: Platform, ws: Workspace) -> Decimal:
    """How many times its usual day the instrument moves now, worked out here from what the
    data service answers a person."""
    now = p.market_clock()
    page = await p.call(
        "getCandles", ws.manager,
        params={"instrument_id": ws.instrument, "interval": "1d", "limit": "100",
                "from": (now - timedelta(days=45)).isoformat(), "to": now.isoformat()},
    )  # fmt: skip
    days = [{k: Decimal(c[k]) for k in ("high", "low", "close")} for c in page["items"]]
    assert len(days) >= 40, "a market that never closes has a candle for every day"
    moved = [
        (max(d["high"], b["close"]) - min(d["low"], b["close"])) / b["close"]
        for b, d in pairwise(days)
    ]
    [quote] = (await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument}))["items"]  # fmt: skip
    mark = (Decimal(quote["bid"]) + Decimal(quote["ask"])) / 2
    today = abs(mark - days[-1]["close"]) / days[-1]["close"]
    return max(moved[-1], today) / median(moved[-21:-1])


@pytest.mark.scenario("AT-06.20")
@pytest.mark.req("V3-11.07")
async def test_a_jump_is_judged_on_real_daily_prices_and_ends_when_it_is_over(
    platform: Platform, organisation: Workspace
) -> None:
    """A purchase rests in a market that never closes. The price jumps to many times its
    usual day: the resting purchase is cancelled, a new one is refused with the figure, and
    what is held can be sold. When the price is back, purchases go on with nobody acting."""
    p, ws, who = platform, organisation, organisation.manager

    async def move(factor: str) -> None:
        """A move this large counts once the feed has repeated it a few times."""
        p.feed.move(ws.instrument, Decimal(factor))
        for _ in range(4):
            p.advance(seconds=5)
            await p.call("getQuotes", who, params={"instrument_ids": ws.instrument})
            await p.deliver()

    async def look(side: str = "BUY") -> dict[str, Any]:
        seen = await p.call("previewOrder", who, json=await ws.order(side=side))
        return dict(next(c for c in seen["risk_checks"] if c["check"] == "max_volatility_ratio"))

    assert (await p.call("submitOrder", who, json=await ws.order()))["state"] == "FILLED"
    with p.market_standing_still():
        usual, calm = await _movement(p, ws), await look()
    assert usual < 4 and calm["passed"] and calm["limit"] == "4"
    assert abs(Decimal(calm["observed"]) - usual) < Decimal("0.01"), (calm, usual)
    resting = await ws.resting_order()

    await move("1.6")
    with p.market_standing_still():
        wild, jump = await _movement(p, ws), await look()
        out = await look("SELL")
    assert wild > 4 and not jump["passed"] and out["passed"]
    assert abs(Decimal(jump["observed"]) - wild) < Decimal("0.01"), (jump, wild)
    order = await p.call("getOrder", who, order_id=resting["order_id"])
    assert order["state"] == "CANCELED", order
    refused = await p.call("submitOrder", who, json=await ws.order())
    assert (refused["state"], refused["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])
    sold = await p.call("submitOrder", who, json=await ws.order(side="SELL"))
    assert sold["state"] == "FILLED" and sold["simulated"] is True

    await move("1")
    assert (await look())["passed"]
    assert (await p.call("submitOrder", who, json=await ws.order()))["state"] == "FILLED"
