"""AT-17, autopilot: a person confirms once and leaves. The platform tests the strategies of
their guided start again every day and lets only one that passes buy, or none.

The whole platform takes part. The daily tests are real runs on the generated prices; where
a strategy has to pass, only the verdict of its repeat is stood in (``NewerTests``).
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any

import pytest
from aadhi_oms.bots import worker as bots
from aadhi_research.guided import worker as checker

pytestmark = pytest.mark.at("AT-17")
_guided = importlib.import_module("tests.acceptance.AT-17.test_guided_start")


class Away:
    """One person's autopilot, set up with one confirmation and then left alone."""

    def __init__(self, platform: Any, person: Any, account: str, plan: dict[str, Any]) -> None:
        self.p, self.person, self.account, self.plan = platform, person, account, plan
        self.bots: dict[str, str] = {}
        self.mandate = ""

    @classmethod
    async def start(cls, p: Any) -> Away:
        """The steps the client takes after the person's one confirmation."""
        person, account = await _guided.newcomer(p)
        accepted = await p.call(
            "planGuidedStart", person,
            json={"amount": {"amount": "20000", "currency": "INR"}, "max_loss_pct": "10",
                  "market": "CRYPTO_SPOT"},
        )  # fmt: skip
        plan = await _guided.finished(p, person, accepted)
        assert plan["outcome"] == "NONE_SUITABLE", "generated prices hold no pattern"
        away = cls(p, person, account, plan)
        limits = plan["limits"]
        for item in plan["candidates"]:
            await p.call(
                "decideStrategyVersion", person, strategy_version_id=item["strategy_version_id"],
                json={"spec_hash": item["spec_hash"], "decision": "APPROVE"},
            )  # fmt: skip
        mandate = await p.call(
            "createMandate", person,
            json={"account_id": account, "mode": "PAPER",
                  "strategy_version_ids": [c["strategy_version_id"] for c in plan["candidates"]],
                  "instrument_ids": sorted({i for c in plan["candidates"] for i in c["instrument_ids"]}),
                  "max_capital": limits["capital"], "max_loss": limits["loss_limit"],
                  "expires_at": (p.market_clock() + timedelta(days=limits["permission_days"])).isoformat()},
        )  # fmt: skip
        away.mandate = mandate["mandate_id"]
        await p.call("approveMandate", person, mandate_id=away.mandate)
        await p.call("turnOnGuidedAutopilot", person, guided_start_id=plan["guided_start_id"], json={"allow_practice": False})  # fmt: skip
        for item in plan["candidates"]:
            bot = await p.call(
                "createBot", person,
                json={"name": item["title"], "account_id": account, "mandate_id": away.mandate,
                      "strategy_version_id": item["strategy_version_id"],
                      "instrument_ids": item["instrument_ids"], "schedule": {"kind": "CONTINUOUS"},
                      "guided_start_id": plan["guided_start_id"],
                      "parameters": {"capital": limits["bot_capital"]}},
            )  # fmt: skip
            await p.call("controlBot", person, bot_id=bot["bot_id"], action="start")
            away.bots[item["strategy_version_id"]] = bot["bot_id"]
        return away

    async def day(self) -> None:
        """A day passes on the server with nobody signed in."""
        self.p.advance(days=1)
        await checker.pump(self.p.apps["research"].state.autopilot)
        await bots.pump(self.p.apps["oms"].state.bots)
        await self.p.deliver()

    async def pilot(self) -> dict[str, Any]:
        plan = await self.p.call("getGuidedStartPlan", self.person, guided_start_id=self.plan["guided_start_id"])  # fmt: skip
        return dict(plan["autopilot"])

    async def may_buy(self) -> list[str]:
        """The strategy versions whose bots may buy now."""
        found = []
        for version, bot_id in self.bots.items():
            bot = await self.p.call("getBot", self.person, bot_id=bot_id)
            assert bot["state"] == "RUNNING" and bot["simulated"] is True, bot
            if bot["stand_by_reason"] is None:
                found.append(version)
        return found

    async def orders(self) -> list[dict[str, Any]]:
        page = await self.p.call("listOrders", self.person, params={"account_id": self.account})
        return list(page["items"])


@pytest.mark.scenario("AT-17.17")
@pytest.mark.req("V3-01.10", "V3-09.25", "V3-08.10")
async def test_an_autopilot_waits_names_and_stops_by_itself_inside_the_persons_bounds(
    platform: Any,
) -> None:
    p, tests = platform, platform.apps["research"].state.newer_tests
    away = await Away.start(p)

    # Nothing passes: the real tests are made again and the money stays in cash.
    await away.day()
    pilot = await away.pilot()
    assert len(away.bots) == 2 and tests.made == 2 and pilot["checks_made"] == 1, pilot
    assert all(r["suitable"] is False and r["result_hash"] for r in pilot["results"]), pilot
    assert await away.may_buy() == [] and await away.orders() == []

    # One strategy passes on newer prices: its bot, and no other, may buy.
    first, second, *_ = away.bots
    tests.passing = {second}
    await away.day()
    assert await away.may_buy() == [second]
    assert "not a forecast of profit" in (await away.pilot())["plain"]

    # It no longer passes and another does: the choice moves without anybody there, once
    # the first holds nothing.
    tests.passing = {first}
    await away.day()
    assert set(await away.may_buy()) <= {first}
    assert "no longer passes" in (await away.pilot())["changes"][0]["plain"]

    # The checks stop. The choice lapses by itself and nobody buys on an old one.
    tests.down = True
    for _ in range(3):
        await away.day()
    assert await away.may_buy() == []
    tests.down = False
    await away.day()
    assert set(await away.may_buy()) <= {first}

    # Whatever was ordered was bound by the one mandate and simulated.
    for order in await away.orders():
        assert order["intent"]["mandate_id"] == away.mandate and order["simulated"] is True
        assert order["intent"]["bot_id"] in away.bots.values()

    # The person's emergency stop wins, and the person is told that the bots stopped.
    await p.call("createHalt", away.person, json={"scope": "ACCOUNT", "scope_id": away.account, "reason": "Acceptance test"})  # fmt: skip
    await p.deliver()
    before = len(await away.orders())
    await away.day()
    for bot_id in away.bots.values():
        assert (await p.call("getBot", away.person, bot_id=bot_id))["state"] == "HALTED"
    assert len(await away.orders()) == before
    told = (await p.call("listAccountNotices", away.person))["items"]
    assert [n["kind"] for n in told].count("BOT_STOPPED") == len(away.bots)
    # The daily test goes on, but naming a strategy starts no bot again.
    await away.day()
    for bot_id in away.bots.values():
        assert (await p.call("getBot", away.person, bot_id=bot_id))["state"] == "HALTED"


@pytest.mark.scenario("AT-17.17")
@pytest.mark.req("V3-01.10", "V3-09.25")
async def test_turning_the_autopilot_off_ends_all_buying(platform: Any) -> None:
    p, tests = platform, platform.apps["research"].state.newer_tests
    away = await Away.start(p)
    tests.passing = {next(iter(away.bots))}
    await away.day()
    assert await away.may_buy() == [next(iter(away.bots))]
    await p.call("turnOffGuidedAutopilot", away.person, guided_start_id=away.plan["guided_start_id"])  # fmt: skip
    for _ in range(2):
        await away.day()
        assert await away.may_buy() == []
    assert (await away.pilot())["status"] == "OFF"
