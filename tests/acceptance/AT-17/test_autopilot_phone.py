"""AT-17, autopilot on the phone: the person sets it up in the real phone app (``_phone.py``),
leaves, comes back to see what it did, and turns it off there.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-17")
_guided = importlib.import_module("tests.acceptance.AT-17.test_guided_start")
_autopilot = importlib.import_module("tests.acceptance.AT-17.test_autopilot")

AGREE = (
    "I approve these rules as my own review, not an independent one, and let the platform "
    "trade simulated money inside these limits by itself"
)


@pytest.mark.scenario("AT-17.18")
@pytest.mark.req("V3-01.10", "V3-09.25", "V3-08.10", "V3-04.03")
async def test_on_the_phone_a_guided_start_runs_by_itself_after_one_confirmation(
    phone: Any, platform: Any
) -> None:
    p, tests = platform, platform.apps["research"].state.newer_tests
    person, account = await _guided.newcomer(p)
    await phone.sign_in(person)
    await phone.section("Bots")
    await phone.tap("Guided start")
    await phone.tap("Test strategies for me")
    await phone.reach("Let it run by itself")
    await phone.tap(AGREE)
    await phone.tap("Turn on the autopilot")
    seen = await phone.reach("Waiting in cash")
    assert "On" in seen and "Simulated" in seen

    # One approval for each strategy, one permission and one running bot each: what was shown.
    bots = (await p.call("listBots", person, params={"account_id": account}))["items"]
    plan = await p.call("getGuidedStartPlan", person, guided_start_id=bots[0]["guided_start_id"])
    tested = {c["strategy_version_id"]: c for c in plan["candidates"] if c["backtest_id"]}
    assert plan["autopilot"]["status"] == "ON" and plan["autopilot"]["allow_practice"] is False
    assert {b["strategy_version_id"] for b in bots} == set(tested) and len(bots) == len(tested)
    assert {b["state"] for b in bots} == {"RUNNING"}
    [mandate] = (await p.call("listMandates", person, params={"account_id": account}))["items"]
    assert mandate["status"] == "APPROVED" and {b["mandate_id"] for b in bots} == {mandate["mandate_id"]}  # fmt: skip
    assert mandate["terms"]["max_capital"] == plan["limits"]["capital"]
    assert mandate["terms"]["max_loss"] == plan["limits"]["loss_limit"]

    # A day passes without the person, and one strategy passes its test on newer prices.
    away = _autopilot.Away(p, person, account, plan)
    away.bots = {b["strategy_version_id"]: b["bot_id"] for b in bots}
    # A crypto bot: one for shares would first look again when its exchange opens.
    named = next(b["strategy_version_id"] for b in bots if b["schedule"]["kind"] == "CONTINUOUS")
    tests.passing = {named}
    await away.day()
    assert await away.may_buy() == [named]

    # The way back to it leads over any of its bots. One that may not buy says that it waits.
    await phone.section("Bots")
    waiting = next(b for b in bots if b["strategy_version_id"] != named)
    seen = await phone.tap(waiting["name"])
    held = await p.call("getBot", person, bot_id=waiting["bot_id"])
    assert f"Waiting: {held['stand_by_reason']}" in seen
    await phone.tap("See the autopilot this bot belongs to")
    pilot = await away.pilot()
    assert tested[named]["title"] in pilot["plain"]
    await phone.reach(pilot["plain"])
    await phone.reach(pilot["changes"][0]["plain"])

    # Turned off there, nothing buys any more.
    await phone.tap("Turn off the autopilot")
    await phone.tap("Turn it off for good")
    seen = await phone.reach("It buys nothing more")
    assert "Off" in seen
    assert (await away.pilot())["status"] == "OFF"
    await away.day()
    assert await away.may_buy() == []
