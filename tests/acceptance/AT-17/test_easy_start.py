"""AT-17, the easy way in and the way out when stuck (ADR 0093): the web app in a real browser
and the phone app, against the real services."""

from __future__ import annotations

import re
from typing import Any

import pytest

from .._browser import expect

pytestmark = pytest.mark.at("AT-17")
AGREE = (
    "I approve these rules as my own review, not an independent one, and let the platform "
    "trade simulated money inside these limits by itself"
)


async def assert_running(p: Any, person: Any) -> None:
    """One account, the limits that were shown, and one running bot for each tested strategy."""
    person = await p.sign_in(person)  # the token of before does not name the new account
    [account] = (await p.call("listAccounts", person))["items"]
    assert account["kind"] == "PAPER" and account["simulated"] is True
    held = await p.call("getRiskPolicy", person, account_id=account["account_id"])
    assert held["version"] == 1 and held["created_by"] == person.user_id
    assert held["limits"]["max_leverage"] == "1"
    query = {"account_id": account["account_id"]}
    bots = (await p.call("listBots", person, params=query))["items"]
    plan = await p.call("getGuidedStartPlan", person, guided_start_id=bots[0]["guided_start_id"])
    tested = {c["strategy_version_id"] for c in plan["candidates"] if c["backtest_id"]}
    assert plan["autopilot"]["status"] == "ON"
    assert {b["strategy_version_id"] for b in bots} == tested
    assert {b["state"] for b in bots} == {"RUNNING"} and all(b["simulated"] for b in bots)


@pytest.mark.scenario("AT-17.24")
@pytest.mark.req("V3-08.10", "V3-04.03", "V3-03.13")
async def test_on_the_web_a_newcomer_starts_with_two_answers_and_one_yes(
    site: Any, platform: Any
) -> None:
    p = platform
    person = await p.workspace("INDIVIDUAL")
    page = await site.signed_in(person)
    await page.get_by_role("main").get_by_role("link", name="Start with two questions").click()
    await expect(page.get_by_text("is made for you")).to_be_visible()
    assert (await p.call("listAccounts", person))["items"] == [], "looking made an account"
    await page.get_by_role("button", name="Test strategies for me").click()

    # Tested, and nothing set or started yet.
    limits = page.get_by_role("region", name="Limits of the account")
    await expect(limits).to_be_visible(timeout=90_000)
    now = await p.sign_in(person)
    [account] = (await p.call("listAccounts", now))["items"]
    none = await p.ask("getRiskPolicy", now, account_id=account["account_id"])
    assert none.status_code == 404
    await limits.get_by_text("The limits you approve").click()
    await expect(limits.get_by_text("Largest loss in one day")).to_be_visible()

    await page.get_by_label(AGREE).check()
    await page.get_by_role("button", name="Turn on the autopilot").click()
    await expect(page.get_by_text("Permission ends")).to_be_visible()
    await expect(page.get_by_text("The setup is not finished")).to_have_count(0)
    await assert_running(p, person)

    # Home then says what it is doing, and asks for nothing.
    await page.get_by_role("link", name="Home").first.click()
    await expect(page.get_by_text("Your autopilot holds its money back")).to_be_visible()
    await expect(page.get_by_text("Needs you:")).to_have_count(0)
    assert site.complaints == []


@pytest.mark.scenario("AT-17.24")
@pytest.mark.req("V3-08.10", "V3-04.03", "V3-03.13")
async def test_on_the_phone_a_newcomer_starts_with_two_answers_and_one_yes(
    phone: Any, platform: Any
) -> None:
    person = await platform.workspace("INDIVIDUAL")
    await phone.sign_in(person)
    await phone.tap("Start with two questions")
    await phone.tap("Test strategies for me")
    await phone.reach("Let it run by itself")
    await phone.reach("The limits you approve")
    await phone.tap(AGREE)
    await phone.tap("Turn on the autopilot")
    await phone.reach("Waiting in cash")
    await assert_running(platform, person)


@pytest.mark.scenario("AT-17.25")
@pytest.mark.req("V3-03.13", "V3-04.06", "V3-13.02")
async def test_a_person_who_is_stuck_is_told_why_and_how_to_go_on(
    site: Any, organisation: Any
) -> None:
    ws, p = organisation, organisation.platform
    who = ws.manager
    refused = await p.call("submitOrder", who, json=await ws.order(quantity="100000"))
    assert refused["state"] == "RISK_REJECTED", refused

    page = await site.signed_in(who)
    await expect(page.get_by_text("Your last order was refused by the risk check")).to_be_visible()
    await page.get_by_role("link", name="See why").click()
    await page.wait_for_url(re.compile(rf"order={refused['order_id']}"))
    await expect(page.get_by_text("The order is larger than one order may be.")).to_be_visible()

    # Trading is stopped. The help on any screen says so, and who can resume it.
    halt = await p.call(
        "createHalt", ws.officer,
        json={"scope": "ACCOUNT", "scope_id": ws.account, "reason": "A look at the limits."},
    )  # fmt: skip
    await page.goto("/portfolio")
    await page.get_by_role("button", name="What to do next").click()
    told = page.get_by_role("dialog", name="What to do next")
    await expect(told.get_by_text("Trading is stopped for this account")).to_be_visible()
    await expect(told.get_by_text(re.compile("risk officer can resume it"))).to_be_visible()

    # Being told places nothing, sends nothing again and resumes nothing.
    orders = (await p.call("listOrders", who, params={"account_id": ws.account}))["items"]
    assert [o["order_id"] for o in orders if o["state"] == "RISK_REJECTED"] == [refused["order_id"]]
    halts = (await p.call("listHalts", who, params={"status": "ACTIVE"}))["items"]
    assert halt["halt_id"] in {h["halt_id"] for h in halts}
    assert site.complaints == []
