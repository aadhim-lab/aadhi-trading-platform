"""AT-17, a bot in options: from its first purchase to the end of a contract it still held.

The whole platform takes part. Everything is simulated, at the platform's own prices.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.bots import worker
from aadhi_risk import monitor

from .._contracts import Desk

D = Decimal
CAPITAL, START = D(100000), D(500000)
ALWAYS = {"left": {"price": "close"}, "op": "GT", "right": {"value": "0"}}
CALLS = {
    "spec_version": 1, "kind": "TREND_FOLLOWING", "interval": "15m",
    "params": {"entry": ALWAYS, "allocation_pct": "12"},
    "contracts": {"kind": "CALL", "min_days": 5, "close_days": 2},
}  # fmt: skip


@pytest.mark.at("AT-17", "AT-03")
@pytest.mark.scenario("AT-17.22")
@pytest.mark.req("V3-02.03", "V3-02.04", "V3-04.12", "V3-06.09")
async def test_a_bot_in_options_ends_with_one_result_everywhere(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    desk = await Desk(ws).open()
    version = await ws.strategy_version(CALLS, "TREND_FOLLOWING", "Calls")
    mandate = await ws.mandate(
        version, account_id=desk.account, instrument_ids=[desk.under],
        max_capital={"amount": "100000", "currency": "INR"},
        max_loss={"amount": "50000", "currency": "INR"},
        expires_at=(p.market_clock() + timedelta(days=80)).isoformat(),
    )  # fmt: skip
    bot = await ws.bot(
        version, mandate, account_id=desk.account, instrument_ids=[desk.under],
        parameters={"capital": {"amount": str(CAPITAL), "currency": "INR"}},
    )  # fmt: skip
    await p.call("controlBot", desk.who, bot_id=bot, action="start")

    async def pass_by(**time: float) -> None:
        p.advance(**time)
        await worker.pump(p.apps["oms"].state.bots)
        await p.deliver()

    async def orders() -> list[dict[str, Any]]:
        found = await p.call("listOrders", desk.who, params={"account_id": desk.account})
        return sorted(found["items"], key=lambda o: str(o["order_id"]))

    async def end_of(contract: str) -> datetime:
        terms = await p.call("getInstrument", desk.who, instrument_id=contract)
        assert terms["asset_class"] == "OPTION" and terms["option_type"] == "CALL"
        return datetime.fromisoformat(terms["expiry"])

    async def until_bought(times: int) -> list[dict[str, Any]]:
        for _ in range(12):
            await pass_by(minutes=15)
            found = await orders()
            if sum(o["intent"]["side"] == "BUY" and bool(o["fills"]) for o in found) >= times:
                return found
        raise AssertionError(p.sql("SELECT summary FROM oms.bot_runs WHERE bot_id = %s ORDER BY run_id", [bot]))  # fmt: skip

    def units(found: list[dict[str, Any]], side: str, contract: str) -> tuple[Decimal, Decimal]:
        """How many units of a contract were traded on a side, and for how much."""
        fills = [
            f for o in found for f in o["fills"]
            if (o["intent"]["side"], o["intent"]["instrument_id"]) == (side, contract)
        ]  # fmt: skip
        return (
            sum((D(f["quantity"]) for f in fills), D(0)),
            sum((D(f["quantity"]) * D(f["price"]["amount"]) for f in fills), D(0)),
        )

    first = (await until_bought(1))[0]["intent"]["instrument_id"]
    # On the morning after its last day for this contract, the bot sells and buys the next.
    morning = (await end_of(first) - timedelta(days=1)).replace(hour=5, minute=0, second=0)
    p.advance(seconds=(morning - p.market_clock()).total_seconds())
    await p.sign_in(desk.who)
    await until_bought(2)
    await pass_by(minutes=15)
    await p.call("controlBot", desk.who, bot_id=bot, action="pause")

    found = await orders()
    assert all(o["simulated"] is True and o["intent"]["bot_id"] == bot for o in found)
    second = found[-1]["intent"]["instrument_id"]
    assert first != second
    sides = [o["intent"]["side"] for o in found]
    assert sides == ["BUY", *["SELL"] * (len(found) - 2), "BUY"] and len(found) > 2
    bought, paid = units(found, "BUY", first)
    sold, received = units(found, "SELL", first)
    kept, paid_next = units(found, "BUY", second)
    assert bought == sold > 0 and kept > 0, "the next is bought only when nothing is left"
    assert await desk.held() == {second: kept}

    told = await p.call("getBot", desk.who, bot_id=bot)
    assert "still holds" in told["state_reason"]
    p.advance(seconds=(await end_of(second) - p.market_clock()).total_seconds() + 60)
    await p.sign_in(desk.who)
    await monitor.check_all(p.apps["risk"].state.risk)
    await pass_by(minutes=2)

    assert await desk.held() == {} == desk.seen_by_risk()
    said = await p.call("listFinalSettlements", desk.who, params={"instrument_ids": second})
    [final] = said["items"]
    before_costs = received - paid + kept * D(final["price"]) - paid_next
    [(counted,)] = p.sql("SELECT realized_pnl FROM risk.mandates WHERE mandate_id = %s", [mandate])
    assert abs(counted - before_costs) < D("0.000001"), "the permission"

    shown = await p.call("getBot", desk.who, bot_id=bot)
    assert shown["holdings"] == [] and shown["simulated"] is True
    assert "still holds" not in (shown["state_reason"] or "")
    fees = D(shown["fees_paid"]["amount"])
    assert fees > 0
    made = D(shown["cash"]["amount"]) - CAPITAL
    assert abs(made - (before_costs - fees)) <= D("0.02"), "the bot's own book"
    books = await desk.books()
    [cash] = books["cash"]
    assert abs(D(cash["amount"]) - START - made) <= D("0.02"), "the ledger"
    assert abs(D(books["fees_paid"]["amount"]) - fees) <= D("0.02")
