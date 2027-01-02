"""AT-17.27: the track record of the bots, over the whole platform.

One person has a real exchange's prices for their own use. Only the exchange itself is stood
in (``_exchange``). The days pass on the server with nobody signed in.
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.bots import track

pytestmark = [pytest.mark.at("AT-17"), pytest.mark.scenario("AT-17.27")]
_guided = importlib.import_module("tests.acceptance.AT-17.test_guided_start")
_autopilot = importlib.import_module("tests.acceptance.AT-17.test_autopilot")
D = Decimal


@pytest.mark.req("V3-08.09", "V3-14.03")
async def test_every_started_bot_has_a_record_next_to_holding_that_only_its_owner_sees(
    platform: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = platform
    newcomer = _guided.newcomer

    async def allowed(platform: Any) -> tuple[Any, str]:
        person, account = await newcomer(platform)
        return await platform.step_up(await platform.own_use_prices(person)), account

    monkeypatch.setattr(_guided, "newcomer", allowed)
    away = await _autopilot.Away.start(p)
    runtime = p.apps["oms"].state.bots

    async def measured() -> dict[str, Any]:
        await track.measure(runtime)
        record = await p.call("getBotTrackRecord", away.person, params={"account_id": away.account})
        return {item["bot_id"]: item for item in record["items"]}

    def kept() -> list[tuple[Any, ...]]:
        return p.sql("SELECT bot_id, day, value, holding_value FROM oms.bot_marks WHERE bot_id = ANY(%s) ORDER BY day, bot_id", [list(away.bots.values())])  # fmt: skip

    first = await measured()
    assert set(first) == set(away.bots.values()), "every bot that was started"
    before = kept()
    await away.day()
    # Every coin loses half of its price. Holding lost that, and the record says so.
    # A price that jumps is believed only after it was seen several times.
    coins = sorted({i for c in away.plan["candidates"] for i in c["instrument_ids"]})
    p.exchange.jump = D("0.5")
    for _ in range(4):
        p.advance(seconds=5)
        await p.call("getQuotes", away.person, params={"instrument_ids": ",".join(coins)})  # fmt: skip
    after = await measured()
    assert kept()[: len(before)] == before, "a day that is over stands"
    for bot_id, item in after.items():
        bot = await p.call("getBot", away.person, bot_id=bot_id)
        assert D(item["holding_result_pct"]) < -40, item
        if not bot["holdings"]:
            assert D(item["result"]["amount"]) == D(bot["cash"]["amount"]) - D(bot["capital"]["amount"])  # fmt: skip
        assert item["days_measured"] == 2 and item["verdict"] == "TOO_EARLY", item
        assert item["real_prices"] is True and item["simulated"] is True
        assert "CoinDCX" in item["sharing_notice"]

    # Stopped, a bot does not leave the list.
    gone = next(iter(away.bots.values()))
    await p.call("controlBot", away.person, bot_id=gone, action="stop")
    assert set(await measured()) == set(after)

    other, _ = await newcomer(p)
    hidden = await p.call("getBotTrackRecord", other, params={"account_id": away.account})
    assert hidden["available"] is False and hidden["items"] == [] and hidden["never_started"] == 0
