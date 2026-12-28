"""AT-17.19: a guided start that runs by itself on a real exchange's prices.

One person has the exchange's prices for their own use. The whole platform and the real
CoinDCX adapter take part; only the exchange itself is stood in (``_exchange``).
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

import pytest
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.at("AT-17"), pytest.mark.scenario("AT-17.19")]
_guided = importlib.import_module("tests.acceptance.AT-17.test_guided_start")
_autopilot = importlib.import_module("tests.acceptance.AT-17.test_autopilot")
LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


@pytest.mark.req("V3-01.10", "V3-07.01", "V3-14.03")
async def test_a_guided_start_runs_by_itself_on_real_prices_and_nobody_else_sees_them(
    platform: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan tests on the exchange's prices and says so. The daily check repeats it there
    with nobody signed in, and only the named bot may buy. Without the permission the same
    question gives generated prices."""
    p, tests = platform, platform.apps["research"].state.newer_tests
    coins = {
        p.exchange.instrument(c).instrument_id for c in ("BTCINR", "ETHINR", "SOLINR", "XRPINR")
    }
    newcomer = _guided.newcomer

    async def allowed(platform: Any) -> tuple[Any, str]:
        person, account = await newcomer(platform)
        return await platform.step_up(await platform.own_use_prices(person)), account

    monkeypatch.setattr(_guided, "newcomer", allowed)
    away = await _autopilot.Away.start(p)
    plan = away.plan
    assert {i for c in plan["candidates"] for i in c["instrument_ids"]} == coins
    assert {c["status"] for c in plan["candidates"]} == {"TESTED"}
    assert {c["data_source"] for c in plan["candidates"]} == {"EXCHANGE_PUBLIC_INTERNAL"}
    assert plan["sharing_notice"] == LINE and plan["simulated"] is True
    curve = await p.call(
        "getBacktestEquityCurve", away.person, backtest_id=plan["candidates"][0]["backtest_id"]
    )
    assert curve["sharing_notice"] == LINE

    await away.day()
    pilot = await away.pilot()
    assert pilot["checks_made"] == 1 and len(pilot["results"]) == 2, pilot
    assert await away.may_buy() == []
    named = next(iter(away.bots))
    tests.passing = {named}
    for _ in range(3):
        await away.day()
        assert await away.may_buy() == [named]
    for bot_id in away.bots.values():
        bot = await p.call("getBot", away.person, bot_id=bot_id)
        assert bot["state"] == "RUNNING" and bot.get("last_error") is None, bot

    other, _ = await newcomer(p)
    for coin in coins:
        hidden = await p.ask("getInstrument", other, instrument_id=coin)
        assert hidden.status_code == 404
    theirs = await p.call(
        "planGuidedStart", other,
        json={"amount": {"amount": "20000", "currency": "INR"}, "max_loss_pct": "10", "market": "CRYPTO_SPOT"},
    )  # fmt: skip
    assert not coins & {c["instrument_id"] for c in theirs["candidates"]}
    assert theirs.get("sharing_notice") is None
    await _guided.finished(p, other, theirs)


@pytest.mark.req("V3-11.07", "V3-14.03")
async def test_a_jump_of_a_real_price_pauses_buying_and_an_exchange_that_is_down_stops_it(
    platform: Any,
) -> None:
    """Orders on real prices trade on the simulated venue only. When the price jumps far past
    its usual day a purchase is refused and a sale is not. When the exchange does not answer
    nothing new is taken on."""
    p, exchange = platform, platform.exchange
    coin = exchange.instrument("BTCINR").instrument_id
    person, account = await _guided.newcomer(p)
    await p.step_up(await p.own_use_prices(person))

    async def order(side: str, quantity: str) -> dict[str, Any]:
        return dict(
            await p.call(
                "submitOrder", person,
                json={"account_id": account, "instrument_id": coin, "side": side, "type": "MARKET",
                      "quantity": quantity, "time_in_force": "DAY",
                      "client_order_id": new_id("order")},
            )
        )  # fmt: skip

    async def move(jump: str) -> None:
        exchange.jump = Decimal(jump)
        for _ in range(4):
            p.advance(seconds=5)
            await p.call("getQuotes", person, params={"instrument_ids": coin})

    bought = await order("BUY", "0.0004")
    assert bought["state"] == "FILLED" and bought["simulated"] is True, bought
    assert bought["sharing_notice"] == LINE
    daily = [r for r in exchange.asked if r.url.params.get("interval") == "1d"]
    assert daily, "risk read the exchange's own daily candles"

    await move("2")
    refused = await order("BUY", "0.0001")
    assert (refused["state"], refused["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"]), refused
    seen = await p.call(
        "previewOrder", person,
        json={"account_id": account, "instrument_id": coin, "side": "BUY", "type": "MARKET",
              "quantity": "0.0001", "time_in_force": "DAY", "client_order_id": new_id("order")},
    )  # fmt: skip
    assert [c["check"] for c in seen["risk_checks"] if not c["passed"]] == ["max_volatility_ratio"]
    assert (await order("SELL", "0.0001"))["state"] == "FILLED"
    await move("1")
    assert (await order("BUY", "0.0001"))["state"] == "FILLED"

    exchange.down = True
    p.advance(minutes=6)
    blind = await order("BUY", "0.0001")
    assert blind["state"] == "RISK_REJECTED" and blind["fills"] == [], blind
    exchange.down = False
