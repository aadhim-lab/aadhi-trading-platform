"""AT-17, price gaps: a bot that trades between two exchanges stays inside what people allowed.

The whole platform takes part, with the prices of both simulated exchanges as they are served.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_data.instruments import load_seed
from aadhi_data.synthetic import SyntheticFeed
from aadhi_oms.bots import worker

pytestmark = pytest.mark.at("AT-17")

D = Decimal
GAPS = {
    "spec_version": 1, "kind": "ARBITRAGE", "interval": "1d",
    "params": {"stock_pct": "50", "trade_pct": "20", "min_net_pct": "0.1"},
    "risk": {"stop_loss_pct": "20"}, "tunable": {},
}  # fmt: skip


def next_gap(one: str, other: str, after: datetime) -> datetime:
    """A moment at which a gap wide enough for every cost has opened and goes on for a while.
    The generated prices are the same for everyone, so they can be read ahead."""
    clock = [after]
    feed = SyntheticFeed(load_seed(), clock=lambda: clock[0])

    async def wide() -> bool:
        a, b = await feed.get_quotes([one, other])
        assert a.bid and a.ask and b.bid and b.ask
        return max((b.bid - a.ask) / a.ask, (a.bid - b.ask) / b.ask) > D("0.027")

    async def find() -> datetime:
        for _ in range(7 * 24 * 60):
            clock[0] += timedelta(minutes=1)
            if await wide():
                clock[0] += timedelta(seconds=45)
                if await wide():
                    return clock[0] - timedelta(seconds=45)
        raise AssertionError("a week without a gap")

    return asyncio.run(find())


async def look(platform: Any, seconds: float = 15) -> None:
    platform.advance(seconds=seconds)
    await worker.pump(platform.apps["oms"].state.bots)
    await platform.deliver()


@pytest.mark.scenario("AT-17.26")
@pytest.mark.req("V3-22.06", "V3-09.13", "V3-09.06", "V3-06.07", "V3-11.02")
async def test_a_price_gap_bot_trades_both_sides_by_itself_and_reports_with_real_charges(
    platform: Any, organisation: Any
) -> None:
    ws, p, who = organisation, platform, organisation.manager
    pair = []
    for venue in ("SIM", "SIM2"):
        found = await p.call("listInstruments", who, params={"q": "XRPINR", "venue": venue})
        pair.append(found["items"][0]["instrument_id"])
    # A few hours into the day, so that the simulated market has a volume to measure against.
    start = p.market_clock()
    earliest = start.replace(hour=0, minute=0, second=1, microsecond=0) + timedelta(days=1, hours=6)
    gap = await asyncio.to_thread(next_gap, pair[0], pair[1], earliest)
    p.advance(seconds=(gap - timedelta(minutes=3) - p.market_clock()).total_seconds())
    await p.sign_in(who)

    version = await ws.strategy_version(GAPS, "ARBITRAGE", "Price gap")
    terms = {"instrument_ids": pair, "max_capital": {"amount": "100000", "currency": "INR"}}
    mandate = await ws.mandate(version, **terms)
    bot = await ws.bot(
        version, mandate, instrument_ids=pair,
        parameters={"capital": {"amount": "50000", "currency": "INR"}},
    )  # fmt: skip
    await p.call("controlBot", who, bot_id=bot, action="start")
    for _ in range(4):
        await look(p)
    stocked = await p.call("getBot", who, bot_id=bot)
    assert {h["instrument_id"] for h in stocked["holdings"]} == set(pair)
    first = {o["order_id"] for o in (await p.call("listOrders", who, params={"account_id": ws.account}))["items"]}  # fmt: skip

    p.advance(seconds=max((gap - p.market_clock()).total_seconds(), 0))
    for _ in range(8):
        await look(p, 8)
        shown = await p.call("getBot", who, bot_id=bot)
        if shown["price_gaps"]["trades"]:
            break
    told = shown["price_gaps"]
    assert told["trades"] >= 1, told
    assert told["simulated"] is True and "made by us" in told["statement"]

    orders = (await p.call("listOrders", who, params={"account_id": ws.account}))["items"]
    made = sorted((o for o in orders if o["order_id"] not in first), key=lambda o: o["created_at"])
    buy, sell = made[0], made[1]
    assert (buy["intent"]["side"], sell["intent"]["side"]) == ("BUY", "SELL")
    assert {buy["intent"]["instrument_id"], sell["intent"]["instrument_id"]} == set(pair)
    assert D(sell["filled_quantity"]) <= D(buy["filled_quantity"])
    for order in (buy, sell):
        assert order["simulated"] is True and order["mode"] == "PAPER"
        assert order["intent"]["mandate_id"] == mandate and order["risk_decision_id"]
        timeline = await p.call(
            "getDecisionTimeline", who, decision_id=order["intent"]["decision_id"]
        )
        kinds = [e["event_type"] for e in timeline["events"]]
        assert kinds[0] == "CANDIDATE_ADMITTED"
        assert kinds.index("RISK_DECIDED") < kinds.index("ORDER_STATE") < kinds.index("FILL")
    if D(sell["filled_quantity"]) == D(buy["filled_quantity"]) and told["trades"] == 1:
        # One percent of every sale of a coin is deducted as tax in India, and the venue does not
        # do that. The bot counts it.
        value = [D(o["filled_quantity"]) * D(o["average_fill_price"]["amount"]) for o in (buy, sell)]  # fmt: skip
        assert D(told["result_after_real_costs"]["amount"]) < value[1] - value[0] - value[1] / 100

    # The ledger holds what the bot says it holds.
    positions = (await p.call("listPositions", who, account_id=ws.account))["items"]
    held = {x["instrument_id"]: D(x["quantity"]) for x in positions if D(x["quantity"])}
    assert held == {h["instrument_id"]: D(h["quantity"]) for h in shown["holdings"]}
