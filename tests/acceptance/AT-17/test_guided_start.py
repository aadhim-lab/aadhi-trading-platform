"""AT-17, guided start: a newcomer gives an amount and a loss they accept, and what then
trades by itself is bound by the same approval, mandate, risk check and halt as any bot.

The whole platform takes part: the research service plans and tests, the person approves,
risk holds the mandate, the order manager runs the bot on the simulated venue.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.bots import worker
from aadhi_risk.testing import limits

pytestmark = pytest.mark.at("AT-17")


async def newcomer(platform: Any) -> tuple[Any, str]:
    """One person in a workspace of their own, with a funded paper account and limits."""
    person = await platform.workspace("INDIVIDUAL")
    paper = await platform.call(
        "createAccount", person,
        json={"name": "Practice", "kind": "PAPER", "base_currency": "INR",
              "starting_cash": {"amount": "100000.00", "currency": "INR"}},
    )  # fmt: skip
    await platform.sign_in(person)
    await platform.deliver()
    await platform.step_up(person)
    await platform.call(
        "updateRiskPolicy", person, account_id=paper["account_id"], json=limits(),
        headers={"If-Match": '"0"'},
    )  # fmt: skip
    return person, str(paper["account_id"])


async def finished(platform: Any, person: Any, plan: dict[str, Any]) -> dict[str, Any]:
    for _ in range(1200):
        plan = await platform.call("getGuidedStartPlan", person, guided_start_id=plan["guided_start_id"])  # fmt: skip
        if plan["status"] != "TESTING":
            break
        await asyncio.sleep(0.05)
    return plan


@pytest.mark.scenario("AT-17.16")
@pytest.mark.req("V3-08.10", "V3-25.01", "V3-08.07", "V3-11.10")
async def test_a_guided_start_suggests_only_what_passed_and_its_bot_is_bound_like_any_other(
    platform: Any,
) -> None:
    """Two inputs give limits in money and every candidate tested with its result. Nothing
    is named unless it passed. The bot the person then sets up cannot start before their own
    approval, carries the limits of the plan, decides by itself on the server, and is
    stopped by a halt."""
    p = platform
    person, account = await newcomer(p)
    accepted = await p.call(
        "planGuidedStart", person,
        json={"amount": {"amount": "20000", "currency": "INR"}, "max_loss_pct": "10"},
    )  # fmt: skip
    assert accepted["limits"]["possible_loss"] == {"amount": "2000.00", "currency": "INR"}
    assert accepted["limits"]["loss_limit"] == {"amount": "1000.00", "currency": "INR"}
    assert accepted["limits"]["bot_capital"] == {"amount": "19047.61", "currency": "INR"}
    plan = await finished(p, person, accepted)
    assert plan["status"] == "DONE" and plan["simulated"] is True, plan
    assert plan["candidates_tried"] == 4 and len(plan["candidates"]) == 4
    assert {c["symbol"] for c in plan["candidates"]} == {"BTCINR, ETHINR, SOLINR, XRPINR", "SIMINDEXETF"}  # fmt: skip

    # Every candidate is reported, and the one named, if any, passed every check.
    for item in plan["candidates"]:
        assert item["status"] == "TESTED" and item["simulated"] is True, item
        assert item["suitable"] is all(check["passed"] for check in item["checks"])
        test = await p.call("getBacktest", person, backtest_id=item["backtest_id"])
        assert test["request"]["mode"] == "WALK_FORWARD"
        assert test["request"]["initial_capital"] == {"amount": "20000", "currency": "INR"}
        assert item["verdict"] == test["assessment"]["verdict"]
    by_id = {item["candidate_id"]: item for item in plan["candidates"]}
    if plan["outcome"] == "SUGGESTED":
        chosen = by_id[plan["suggested_candidate_id"]]
        assert chosen["suitable"] is True
        assert (
            "81 strategies were tried, 77 of them before this list was made"
            in chosen["checks"][1]["plain"]
        )
        assert chosen["verdict"] == "PASSES_RESEARCH_GATE"
        assert Decimal(chosen["worst_fall_pct"]) <= 10
    else:
        assert plan["outcome"] == "NONE_SUITABLE" and plan["suggested_candidate_id"] is None
        assert plan["plain_reason"].startswith("No strategy passed.")
        chosen = by_id[plan["practice_candidate_id"]]
        assert chosen["suitable"] is False

    # The plan approved nothing: the bot exists, and does not start.
    version = chosen["strategy_version_id"]
    held = await p.call("getStrategyVersion", person, strategy_version_id=version)
    assert held["version"].get("review") is None
    assert held["version"]["spec"]["risk"]["stop_loss_pct"] == plan["limits"]["stop_loss_pct"]
    mandate = await p.call(
        "createMandate", person,
        json={"account_id": account, "strategy_version_ids": [version],
              "instrument_ids": chosen["instrument_ids"], "mode": "PAPER",
              "max_capital": plan["limits"]["capital"], "max_loss": plan["limits"]["loss_limit"],
              "expires_at": (p.market_clock() + timedelta(days=plan["limits"]["permission_days"])).isoformat()},
    )  # fmt: skip
    await p.call("approveMandate", person, mandate_id=mandate["mandate_id"])
    bot = await p.call(
        "createBot", person,
        json={"name": "Practice: guided", "account_id": account, "strategy_version_id": version,
              "mandate_id": mandate["mandate_id"], "instrument_ids": chosen["instrument_ids"],
              "schedule": {"kind": "CONTINUOUS"}, "parameters": {"capital": plan["limits"]["bot_capital"]}},
    )  # fmt: skip
    refused = await p.ask("controlBot", person, bot_id=bot["bot_id"], action="start")
    assert refused.status_code in {409, 422}, refused.text
    assert (await p.call("getBot", person, bot_id=bot["bot_id"]))["state"] == "STOPPED"

    # The person's own approval, named by the hash they were shown, and never an independent one.
    approved = await p.call(
        "decideStrategyVersion", person, strategy_version_id=version,
        json={"spec_hash": chosen["spec_hash"], "decision": "APPROVE"},
    )  # fmt: skip
    review = next(v for v in approved["versions"] if v["strategy_version_id"] == version)["review"]
    assert review["status"] == "APPROVED" and review["independent"] is False
    started = await p.call("controlBot", person, bot_id=bot["bot_id"], action="start")
    assert started["state"] == "RUNNING" and started["simulated"] is True
    assert started["capital"] == plan["limits"]["bot_capital"]

    # Days pass with nobody there. The bot decides on each closed candle and stays inside its money.
    for _ in range(3):
        p.advance(days=1)
        await worker.pump(p.apps["oms"].state.bots)
        await p.deliver()
    shown = await p.call("getBot", person, bot_id=bot["bot_id"])
    assert shown["state"] == "RUNNING", shown
    assert shown["recent_activity"], "it looked at the market by itself"
    assert all(entry["simulated"] is True for entry in shown["recent_activity"])
    assert Decimal(shown["cash"]["amount"]) >= 0
    orders = (await p.call("listOrders", person, params={"account_id": account}))["items"]
    for order in orders:
        assert (order["intent"]["source"], order["intent"]["bot_id"]) == ("BOT", bot["bot_id"])
        assert order["intent"]["mandate_id"] == mandate["mandate_id"]
        assert order["mode"] == "PAPER" and order["simulated"] is True

    # The emergency stop wins over everything the guided start set up.
    await p.call("createHalt", person, json={"scope": "ACCOUNT", "scope_id": account, "reason": "Acceptance test"})  # fmt: skip
    await p.deliver()
    p.advance(days=1)
    await worker.pump(p.apps["oms"].state.bots)
    assert (await p.call("getBot", person, bot_id=bot["bot_id"]))["state"] == "HALTED"
    after = (await p.call("listOrders", person, params={"account_id": account}))["items"]
    assert len(after) == len(orders)


def buy_everything_at_once(budget: str) -> dict[str, Any]:
    """Rules that put the whole budget into the first candle, as a template does on its signal."""
    return {
        "spec_version": 1, "kind": "DCA", "interval": "15m",
        "params": {"amount": budget, "every_bars": 1, "max_buys": 1, "take_profit_pct": None},
        "risk": {"stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None},
        "tunable": {},
    }  # fmt: skip


@pytest.mark.scenario("AT-17.16")
@pytest.mark.req("V3-08.10", "V3-11.10")
@pytest.mark.parametrize("budget, whole", [("bot_capital", True), ("capital", False)])
async def test_the_bots_budget_from_the_plan_lets_its_first_full_buy_pass_the_risk_check(
    platform: Any, budget: str, whole: bool
) -> None:
    """Risk counts a market order at the worst price it allows. A bot that buys with the
    budget the plan gives fits inside a permission for the amount and spends all of it. One
    given the whole amount as its budget has its purchase made smaller until it fits, and
    says so (record 0083)."""
    p = platform
    person, account = await newcomer(p)
    accepted = await p.call(
        "planGuidedStart", person,
        json={"amount": {"amount": "20000", "currency": "INR"}, "max_loss_pct": "10", "market": "CRYPTO_SPOT"},
    )  # fmt: skip
    plan = await finished(p, person, accepted)
    limits_, instrument = plan["limits"], plan["candidates"][0]["instrument_id"]
    money = limits_[budget]
    made = await p.call(
        "createStrategy", person,
        json={"name": "Whole budget at once", "kind": "DCA", "spec": buy_everything_at_once(money["amount"])},
    )  # fmt: skip
    version = await p.call(
        "createStrategyVersion", person, strategy_id=made["strategy_id"],
        json={"spec": buy_everything_at_once(money["amount"])},
    )  # fmt: skip
    await p.call(
        "decideStrategyVersion", person, strategy_version_id=version["strategy_version_id"],
        json={"spec_hash": version["spec_hash"], "decision": "APPROVE"},
    )  # fmt: skip
    mandate = await p.call(
        "createMandate", person,
        json={"account_id": account, "strategy_version_ids": [version["strategy_version_id"]],
              "instrument_ids": [instrument], "mode": "PAPER",
              "max_capital": limits_["capital"], "max_loss": limits_["loss_limit"],
              "expires_at": (p.market_clock() + timedelta(days=limits_["permission_days"])).isoformat()},
    )  # fmt: skip
    await p.call("approveMandate", person, mandate_id=mandate["mandate_id"])
    now = p.market_clock()
    target = now.replace(hour=12, minute=0, second=1, microsecond=0)
    p.advance(seconds=((target - now) % timedelta(days=1)).total_seconds())
    bot = await p.call(
        "createBot", person,
        json={"name": "Whole budget", "account_id": account, "strategy_version_id": version["strategy_version_id"],
              "mandate_id": mandate["mandate_id"], "instrument_ids": [instrument],
              "schedule": {"kind": "CONTINUOUS"}, "parameters": {"capital": money}},
    )  # fmt: skip
    await p.call("controlBot", person, bot_id=bot["bot_id"], action="start")
    for _ in range(2):
        p.advance(minutes=15)
        await worker.pump(p.apps["oms"].state.bots)
        await p.deliver()
    [order] = (await p.call("listOrders", person, params={"account_id": account}))["items"]
    assert order["state"] == "FILLED" and order["simulated"] is True, order
    assert order["intent"]["mandate_id"] == mandate["mandate_id"]
    paid = sum(Decimal(f["quantity"]) * Decimal(f["price"]["amount"]) for f in order["fills"])
    worst, capital = paid * Decimal("1.05"), Decimal(limits_["capital"]["amount"])
    shown = await p.call("getBot", person, bot_id=bot["bot_id"])
    assert (
        any("made smaller to stay inside" in r["summary"] for r in shown["recent_activity"])
        is not whole
    )
    assert worst <= capital and paid > Decimal(money["amount"]) * Decimal(
        "0.98" if whole else "0.93"
    )
