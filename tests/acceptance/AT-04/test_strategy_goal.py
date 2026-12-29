"""AT-04, the first step of a strategy: what it is for, before how it trades.

The whole platform takes part. The goal is stated in plain words and in a form, checked by
the research service, frozen and approved with the rules, and then held to by the backtest
and by the order manager when a bot is made.
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-04")

WORDS = (
    "Trade Indian shares. My budget is 1,00,000 rupees and I can lose at most 5%. "
    "Buy when the 10-day average crosses above the 30-day average, "
    "sell when it crosses back below. Stop loss 4%."
)


def inr(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "INR"}


GOAL = {"market": "SHARES", "objective": "FOLLOW_RISES", "capital": inr("100000"), "max_loss": inr("5000")}  # fmt: skip


@pytest.mark.scenario("AT-04.07")
@pytest.mark.req("V3-08.01", "V3-01.03")
async def test_a_goal_in_plain_words_becomes_part_of_the_approved_rules_and_binds_them(
    platform: Any, organisation: Any
) -> None:
    """One text gives the rules and the goal. The read-back names both. The frozen version
    carries the goal under its hash. A coin is refused by the backtest and by the bot; more
    money, or a permission to lose more, is refused by the bot; inside the goal both work."""
    p, ws, who = platform, organisation, organisation.manager
    read = await p.call("previewStrategy", who, json={"natural_language": WORDS})
    assert read["valid"] is True and read["not_understood"] == [], read
    assert read["goal"] == GOAL == read["spec"]["goal"] and read["cautions"] == []
    assert "up to 100000 INR and be allowed to lose up to 5000 INR" in read["summary"]
    saved = await p.call("listStrategies", who)
    assert all(s["name"] != "In my words" for s in saved["items"]), "a check saves nothing"

    version = await ws.strategy_version(read["spec"], read["kind"], "In my words")
    held = await p.call("getStrategyVersion", ws.officer, strategy_version_id=version)
    assert held["version"]["spec_hash"] == read["spec_hash"]
    assert held["version"]["spec"]["goal"] == GOAL and held["summary"] == read["summary"]

    coin = ws.instrument  # the workspace's usual instrument is a coin priced in rupees
    found = await p.call("listInstruments", who, params={"q": "SIMBANK", "limit": 5})
    share = found["items"][0]["instrument_id"]
    test = {
        "strategy_version_id": version, "from": "2025-01-02T00:00:00Z", "to": "2025-06-20T00:00:00Z",
        "mode": "SINGLE", "initial_capital": inr("100000"), "cost_model_version": "sim-conservative-v1",
    }  # fmt: skip
    refused = await p.ask("createBacktest", who, json={**test, "instrument_ids": [coin]})  # fmt: skip
    assert refused.status_code == 422 and "not in the market this strategy is written for" in refused.text  # fmt: skip
    queued = await p.call("createBacktest", who, json={**test, "instrument_ids": [share]})
    assert queued["spec_hash"] == read["spec_hash"] and queued["simulated"] is True

    async def bot(mandate: str, capital: str, instrument: str) -> Any:
        return await p.ask("createBot", who, json={
            "name": "Held to its goal", "account_id": ws.account, "strategy_version_id": version,
            "mandate_id": mandate, "instrument_ids": [instrument], "schedule": {"kind": "CONTINUOUS"},
            "parameters": {"capital": inr(capital)},
        })  # fmt: skip

    wide = await ws.mandate(version, instrument_ids=[share], max_loss=inr("5001"))
    fits = await ws.mandate(version, instrument_ids=[share], max_loss=inr("5000"))
    for answer, reason in (
        (await bot(fits, "100000", coin), "not in the market"),
        (await bot(fits, "100001", share), "at most 100000 INR"),
        (await bot(wide, "100000", share), "may lose at most 5000 INR"),
    ):
        assert answer.status_code == 422 and reason in answer.text, answer.text
    made = await bot(fits, "100000", share)
    assert made.status_code == 201 and made.json()["state"] == "STOPPED", made.text


@pytest.mark.scenario("AT-04.07")
@pytest.mark.req("V3-08.01", "V3-01.03")
async def test_a_goal_in_a_form_is_set_against_visual_rules_and_plain_words(
    platform: Any, organisation: Any
) -> None:
    """A client draws the form from what the service lists. Rules that can lose more than the
    largest loss are pointed out before they are saved, rules that need more than the money
    are refused, and a text that contradicts the form is sent back, not guessed at."""
    p, who = platform, organisation.manager
    offered = await p.call("listStrategyTemplates", who)
    assert {m["market"] for m in offered["markets"]} == {"SHARES", "CRYPTO"}
    kinds = {o["objective"]: o["kinds"] for o in offered["objectives"]}
    assert "TREND_FOLLOWING" in kinds["FOLLOW_RISES"] and kinds["BUY_REGULARLY"] == ["DCA"]
    template = {t["kind"]: t["spec"] for t in reversed(offered["items"])}  # the first of each

    async def check(**body: Any) -> dict[str, Any]:
        return await p.call("previewStrategy", who, json=body)  # type: ignore[no-any-return]

    trend = {**template["TREND_FOLLOWING"], "risk": {"stop_loss_pct": "8"}}
    warned = await check(spec=trend, goal=GOAL)
    assert warned["valid"] is True and warned["spec"]["goal"] == GOAL
    (caution,) = warned["cautions"]
    assert "about 8000.00 INR is lost before costs" in caution
    assert (await check(spec=trend, goal={**GOAL, "max_loss": inr("8000")}))["cautions"] == []

    grid = await check(spec=template["GRID"], goal={**GOAL, "objective": "TRADE_A_RANGE", "capital": inr("50000")})  # fmt: skip
    assert grid["valid"] is False and grid["issues"][0]["path"] == "goal.capital"

    differs = await check(natural_language=WORDS, goal={"market": "CRYPTO"})
    assert differs["valid"] is False and differs["spec"] is None
    assert [i["path"] for i in differs["issues"]] == ["goal.market"]
    partly = await check(natural_language="Buy 5000 every week", goal={"market": "SHARES"})
    assert partly["valid"] is True and "goal" not in partly["spec"], "half a goal binds nothing"
    assert (partly["goal"]["market"], partly["goal"]["objective"]) == ("SHARES", "BUY_REGULARLY")
