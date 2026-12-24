"""AT-17, bots: a program that trades by itself stays inside what people allowed.

A bot is started by a person and from then on only the server's own scheduler runs it. The
whole platform takes part: the strategy registry, the simulated market, risk, the signed
record, the simulated venue, the ledger and cost analysis.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.bots import worker

pytestmark = pytest.mark.at("AT-17")

BUY_EVERY_CANDLE = {
    "spec_version": 1, "kind": "DCA", "interval": "15m",
    "params": {"amount": "5000", "every_bars": 1, "max_buys": None, "take_profit_pct": None},
    "risk": {"stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None},
    "tunable": {},
}  # fmt: skip


def noon(platform: Any) -> None:
    """On to the next noon. The simulated market counts a day's volume from midnight UTC,
    and risk refuses an order while nothing has traded, so a bot that decides in the first
    seconds of a day is rightly refused. These tests are about something else."""
    now = platform.market_clock()
    target = now.replace(hour=12, minute=0, second=1, microsecond=0)
    platform.advance(seconds=((target - now) % timedelta(days=1)).total_seconds())


async def candle(platform: Any) -> None:
    """Fifteen minutes pass and the server's own workers do what they do."""
    platform.advance(minutes=15)
    await worker.pump(platform.apps["oms"].state.bots)
    await platform.deliver()


async def running_bot(ws: Any, **terms: Any) -> str:
    noon(ws.platform)
    version = await ws.strategy_version(BUY_EVERY_CANDLE, "DCA", "Regular buying")
    bot = await ws.bot(
        version,
        await ws.mandate(version, **terms),
        parameters={"capital": {"amount": "50000", "currency": "INR"}},
    )
    started = await ws.platform.call("controlBot", ws.manager, bot_id=bot, action="start")
    assert started["state"] == "RUNNING" and started["simulated"] is True
    return bot


@pytest.mark.scenario("AT-17.11")
@pytest.mark.req("V3-04.12", "V3-01.05", "V3-06.07", "V3-06.09", "V3-11.02")
async def test_a_bot_trades_on_the_server_and_every_order_can_be_accounted_for(
    platform: Any, organisation: Any
) -> None:
    """Started once, a bot buys on later candles while its owner's session is ended and no
    app is open. Each order names the bot, its strategy version and its mandate, was
    approved by risk and has a complete signed record. What the bot says it holds, spent
    and paid is what the ledger holds. Paused, it does nothing more."""
    ws, p = organisation, platform
    bot = await running_bot(ws)
    sessions = (await p.call("listSessions", ws.manager))["items"]
    current = next(s["session_id"] for s in sessions if s["current"])
    await p.call("revokeSession", ws.manager, session_id=current)
    assert (await p.ask("getMe", ws.manager)).status_code == 401, "nobody is signed in"
    for _ in range(3):
        await candle(p)
    await p.sign_in(ws.manager)
    who = ws.manager

    orders = (await p.call("listOrders", who, params={"account_id": ws.account}))["items"]
    assert len(orders) >= 3
    assert len({o["intent"]["client_order_id"] for o in orders}) == len(orders)
    shown = await p.call("getBot", who, bot_id=bot)
    for order in orders:
        intent = order["intent"]
        assert (intent["source"], intent["bot_id"]) == ("BOT", bot)
        assert intent["mandate_id"] == shown["mandate_id"]
        assert intent["strategy_version_id"] == shown["strategy_version_id"]
        assert (order["state"], order["mode"], order["simulated"]) == ("FILLED", "PAPER", True)
        assert order["risk_decision_id"]
        timeline = await p.call("getDecisionTimeline", who, decision_id=intent["decision_id"])
        kinds = [e["event_type"] for e in timeline["events"]]
        assert kinds[0] == "CANDIDATE_ADMITTED"
        assert kinds.index("RISK_DECIDED") < kinds.index("ORDER_STATE") < kinds.index("FILL")

    [position] = (await p.call("listPositions", who, account_id=ws.account))["items"]
    [holding] = shown["holdings"]
    assert Decimal(holding["quantity"]) == Decimal(position["quantity"])
    fills = [f for o in orders for f in o["fills"]]
    fees = sum(Decimal(f["fees"]["total"]) for f in fills)
    paid = sum(Decimal(f["quantity"]) * Decimal(f["price"]["amount"]) for f in fills)
    assert Decimal(shown["fees_paid"]["amount"]) == fees
    assert Decimal(shown["capital"]["amount"]) - Decimal(shown["cash"]["amount"]) == paid + fees
    portfolio = await p.call("getPortfolio", who, account_id=ws.account)
    assert Decimal(portfolio["fees_paid"]["amount"]) == fees

    await p.call("controlBot", who, bot_id=bot, action="pause")
    await candle(p)
    after = (await p.call("listOrders", who, params={"account_id": ws.account}))["items"]
    assert len(after) == len(orders)


@pytest.mark.scenario("AT-17.12")
@pytest.mark.req("V3-11.10", "V3-11.01", "V3-04.12", "V3-09.25")
async def test_a_halt_a_lost_service_or_a_restart_never_makes_a_bot_do_more(
    platform: Any, organisation: Any
) -> None:
    """With risk out of reach the bot orders nothing. After the order service restarts it
    goes on from its own records and repeats nothing. A halt stops it, nobody can resume
    it while the halt stands, and lifting the halt does not start it by itself. A mandate
    that is revoked ends its orders for good."""
    ws, p, who = organisation, platform, organisation.manager
    bot = await running_bot(ws)

    async def orders() -> list[dict[str, Any]]:
        found = await p.call("listOrders", who, params={"account_id": ws.account})
        return [o for o in found["items"] if o["state"] == "FILLED"]

    async def state() -> str:
        return str((await p.call("getBot", who, bot_id=bot))["state"])

    await candle(p)
    first = len(await orders())
    assert first >= 1
    p.down.add("risk")
    await candle(p)
    assert len(await orders()) == first, "an order left without a risk decision"
    p.down.discard("risk")
    await p.restart_oms()
    await candle(p)
    seen = await orders()
    assert len(seen) > first and await state() == "RUNNING"
    [position] = (await p.call("listPositions", who, account_id=ws.account))["items"]
    assert sum(Decimal(o["filled_quantity"]) for o in seen) == Decimal(position["quantity"])

    halt = await ws.halt(ws.officer)
    await candle(p)
    assert len(await orders()) == len(seen) and await state() == "HALTED"
    refused = await p.ask("controlBot", who, bot_id=bot, action="resume")
    assert refused.status_code == 409, refused.text
    await p.step_up(ws.officer)
    await p.call(
        "resumeHalt",
        ws.officer,
        halt_id=halt["halt_id"],
        json={"approval_note": "Checked.", "reconciliation_confirmed": True},
    )
    await candle(p)
    assert len(await orders()) == len(seen) and await state() == "HALTED"
    await p.call("controlBot", who, bot_id=bot, action="resume")
    await candle(p)
    resumed = len(await orders())
    assert resumed > len(seen)

    mandate = (await p.call("getBot", who, bot_id=bot))["mandate_id"]
    await p.call("revokeMandate", ws.officer, mandate_id=mandate)
    for _ in range(2):
        await candle(p)
    assert len(await orders()) == resumed and await state() != "RUNNING"
