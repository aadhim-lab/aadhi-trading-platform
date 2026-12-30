"""What holds a person up and what to do about it (ADR 0093): fixed rules over the records the
person may read, no model, and never a word of comfort about what could not be read."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from .conftest import ACCOUNT, NOW, OTHER_ACCOUNT, World, stamp

pytestmark = [pytest.mark.at("AT-11", "AT-17"), pytest.mark.req("V3-08.10", "V3-26.13")]
R = models.Role
OWNER = (R.RETAIL_TRADER, R.RESEARCHER, R.TENANT_ADMIN)
ACTIONS = {
    None, "GUIDED_START", "OPEN_GUIDED_START", "SET_LIMITS", "OPEN_RISK", "OPEN_BOT", "OPEN_ORDER",
    "OPEN_ORDERS", "OPEN_PORTFOLIO",
}  # fmt: skip


def ask(world: World, account: str | None = ACCOUNT, roles: tuple[R, ...] = OWNER) -> Any:
    return world.client.get(
        "/v1/assistant/next-steps",
        params={"account_id": account} if account else {},
        headers=world.who(roles=roles),
    )


def told(world: World, account: str | None = ACCOUNT, roles: tuple[R, ...] = OWNER) -> dict[str, Any]:  # fmt: skip
    response = ask(world, account, roles)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    models.NextStepList.model_validate(body)
    assert body["simulated"] is True and all(item["simulated"] for item in body["items"])
    assert {item["action"] for item in body["items"]} <= ACTIONS
    return body


def codes(world: World, **how: Any) -> list[str]:
    return [item["code"] for item in told(world, **how)["items"]]


def only(world: World, **how: Any) -> dict[str, Any]:
    [item] = told(world, **how)["items"]
    return item  # type: ignore[no-any-return]


def test_a_person_without_an_account_gets_two_questions_and_no_form(world: World) -> None:
    world.platform.accounts.clear()
    step = only(world, account=None)
    assert (step["code"], step["kind"], step["action"]) == ("NO_ACCOUNT", "OFFER", "GUIDED_START")
    looker = only(world, account=None, roles=(R.COMPLIANCE_OFFICER,))
    assert looker["action"] is None and "administrator" in looker["text"]


def test_without_an_account_named_the_paper_account_is_looked_at(world: World) -> None:
    body = told(world, account=None)
    assert body["account_id"] == ACCOUNT and [i["code"] for i in body["items"]] == ["GUIDED_START_OFFER"]  # fmt: skip


def test_missing_limits_come_first_and_only_those_who_may_set_them_are_told_to(world: World) -> None:  # fmt: skip
    world.platform.policy = None
    assert codes(world) == ["NO_LIMITS", "GUIDED_START_OFFER"]
    assert told(world)["items"][0]["action"] == "SET_LIMITS"
    other = told(world, roles=(R.TRADER_OPERATOR,))["items"][0]
    assert other["action"] == "OPEN_RISK" and other["text"].startswith("Ask ")


def test_a_guided_start_left_half_way_is_found_again_at_every_stage(world: World) -> None:
    plan = world.platform.plan(status="TESTING", finished_at=None)
    step = only(world)
    assert (step["code"], step["kind"]) == ("GUIDED_START_TESTING", "WAIT")
    plan["status"] = "DONE"
    step = only(world)
    assert (step["code"], step["action"], step["subject_id"]) == (
        "GUIDED_START_READY", "OPEN_GUIDED_START", plan["guided_start_id"],
    )  # fmt: skip
    # The person set up one bot of it by hand: nothing is waiting any more.
    bot = world.platform.bot(strategy_version_id=plan["strategy_version_ids"][0])
    assert codes(world) == []
    world.platform.bots.clear()
    plan["status"] = "FAILED"
    assert codes(world) == ["GUIDED_START_BROKE_OFF"]
    plan["finished_at"] = stamp(NOW - timedelta(days=3))
    assert codes(world) == ["GUIDED_START_OFFER"], "an old one is no news"
    assert bot["state"] == "RUNNING"


def test_a_tested_plan_that_was_used_or_is_old_no_longer_waits_for_a_yes(world: World) -> None:
    p = world.platform
    plan = p.plan(status="DONE")
    assert codes(world) == ["GUIDED_START_READY"]
    bot = p.bot("STOPPED", strategy_version_id=plan["strategy_version_ids"][0], state_reason="Stopped by you.")  # fmt: skip
    assert codes(world) == ["GUIDED_START_OFFER"], "they used it and ended it"
    bot["account_id"] = OTHER_ACCOUNT
    bot["state"] = "RUNNING"
    assert codes(world) == ["GUIDED_START_OFFER"], "it runs on their other account"
    p.bots.clear()
    plan["finished_at"] = stamp(NOW - timedelta(days=6))
    assert codes(world) == ["GUIDED_START_READY"]
    plan["finished_at"] = stamp(NOW - timedelta(days=60))
    assert codes(world) == ["GUIDED_START_OFFER"]


ALONE = ("one confirmation", "confirm once", "waiting for your yes", "does the rest", "by itself")


@pytest.mark.parametrize("role", [R.PORTFOLIO_MANAGER, R.TENANT_ADMIN, R.TRADER_OPERATOR, R.RISK_OFFICER])  # fmt: skip
def test_nobody_is_told_that_their_yes_is_enough_where_a_second_person_decides(
    world: World, role: models.Role
) -> None:
    p, seen = world.platform, []
    p.policy = None
    seen += told(world, roles=(role,))["items"]
    p.plan(status="DONE")
    seen += told(world, roles=(role,))["items"]
    p.accounts.clear()
    seen += told(world, account=None, roles=(role,))["items"]
    assert {"NO_LIMITS", "NO_ACCOUNT"} <= {item["code"] for item in seen}
    for item in seen:
        words = f"{item['title']} {item['text']}".lower()
        assert not any(phrase in words for phrase in ALONE), item


def test_who_trades_alone_but_may_not_set_limits_is_told_that_these_come_first(world: World) -> None:  # fmt: skip
    p, roles = world.platform, (R.RETAIL_TRADER,)
    p.policy = None
    p.plan(status="DONE")
    ready = told(world, roles=roles)["items"][1]
    assert ready["code"] == "GUIDED_START_READY" and "once the limits" in ready["text"]
    p.accounts.clear()
    assert "administrator" in only(world, account=None, roles=roles)["text"]


def test_an_autopilot_is_followed_until_its_days_are_over(world: World) -> None:
    p = world.platform
    version = new_id("strategy_version")
    plan = p.plan(
        autopilot_status="ON", autopilot_ends_at=stamp(NOW + timedelta(days=20)),
        autopilot_may_buy=False, strategy_version_ids=[version],
    )  # fmt: skip
    bot = p.bot("STOPPED", strategy_version_id=version, guided_start_id=plan["guided_start_id"])
    assert codes(world) == ["AUTOPILOT_UNFINISHED"]
    bot["state"] = "RUNNING"
    calm = only(world)
    assert (calm["code"], calm["kind"]) == ("AUTOPILOT_IN_CASH", "WAIT")
    assert "normal" in calm["title"]
    plan["autopilot_may_buy"] = True
    assert codes(world) == []
    p.mandates[0]["status"] = "EXPIRED"
    plan["autopilot_ends_at"] = stamp(NOW - timedelta(minutes=1))
    over = only(world)
    assert (over["code"], over["action"]) == ("AUTOPILOT_ENDED", "GUIDED_START")
    plan["autopilot_status"] = "OFF"
    assert codes(world) == ["AUTOPILOT_ENDED"]


@pytest.mark.parametrize(
    ("state", "mandate", "changes", "code"),
    [
        ("HALTED", "APPROVED", {"state_reason": "Prices were too old."}, "BOT_STOPPED"),
        ("ERROR", "APPROVED", {}, "BOT_STOPPED"),
        ("RUNNING", "REVOKED", {}, "PERMISSION_WITHDRAWN"),
        ("RUNNING", "EXPIRED", {}, "PERMISSION_ENDED"),
    ],
)
def test_a_bot_that_needs_a_person_is_named_with_its_reason(
    world: World, state: str, mandate: str, changes: dict[str, Any], code: str
) -> None:
    bot = world.platform.bot(state, mandate, **changes)
    step = only(world)
    assert (step["code"], step["kind"], step["subject_id"]) == (code, "ACT", bot["bot_id"])
    assert (changes.get("state_reason") or "") in step["text"]


def test_a_bot_that_was_never_started_says_what_it_waits_for(world: World) -> None:
    p = world.platform
    p.bot("RUNNING")
    p.bot("STOPPED")
    assert codes(world) == ["BOT_NOT_STARTED"]
    p.mandates[1]["status"] = "PROPOSED"
    assert only(world)["kind"] == "ACT"
    assert only(world, roles=(R.TRADER_OPERATOR,))["kind"] == "WAIT"
    p.bots[1]["state_reason"] = "Stopped by you."
    assert codes(world) == [], "one the person stopped is not stuck"


def test_a_stop_of_the_account_is_named_once_and_not_again_for_each_bot(world: World) -> None:
    p = world.platform
    p.bot("HALTED", state_reason="Trading is stopped.")
    p.halt(scope_id=OTHER_ACCOUNT)
    p.halt(status="RESUMED")
    assert codes(world) == ["BOT_STOPPED"], "a stop of another account or a lifted one is not ours"
    p.halt()
    assert codes(world) == ["TRADING_STOPPED"]
    assert "never resumes by itself" in only(world)["text"]
    p.halts[:] = []
    p.halt(scope="PLATFORM", scope_id=None)
    assert only(world)["kind"] == "WAIT"


def test_only_the_newest_order_by_hand_counts_and_only_for_a_day(world: World) -> None:
    p = world.platform
    p.bot()
    refused = p.order("RISK_REJECTED")
    step = only(world)
    assert (step["code"], step["subject_id"]) == ("ORDER_REFUSED", refused["order_id"])
    p.orders.insert(0, p.order("FILLED"))
    assert codes(world) == [], "a later order got through"
    p.orders[:] = [refused | {"created_at": stamp(NOW - timedelta(days=2))}]
    assert codes(world) == []
    p.orders[:] = [refused | {"intent": refused["intent"] | {"source": "STRATEGY"}}]
    assert codes(world) == [], "what risk refused a bot is the bot's to say"


def test_what_only_needs_waiting_says_so_and_comes_after_what_needs_a_person(world: World) -> None:
    p = world.platform
    p.bot("ERROR")
    p.order("UNKNOWN")
    p.risk_status["state"] = "REACHED"
    assert codes(world) == ["BOT_STOPPED", "LOSS_LIMIT_REACHED", "ORDER_OUTCOME_UNKNOWN"]
    assert "Do not send it again" in told(world)["items"][2]["text"]
    p.paused_until = "2026-12-30T15:15:00Z"
    paused = told(world)["items"][1]
    assert paused["code"] == "PAUSED_AFTER_LOSSES" and "30 December, 20:45 India time" in paused["text"]  # fmt: skip


def test_books_that_differ_are_named_also_on_an_imported_account(world: World) -> None:
    p = world.platform
    p.bot()
    p.portfolio["reconciliation_status"] = "EXCEPTION"
    assert codes(world) == ["BOOKS_DIFFER"]
    p.accounts[ACCOUNT]["kind"] = "IMPORTED"
    p.policy = None
    assert codes(world) == ["BOOKS_DIFFER"], "nothing trades there, so it needs no limits"


@pytest.mark.parametrize("service", ["risk", "oms", "ledger", "research"])
def test_a_service_that_does_not_answer_is_never_read_as_all_is_well(world: World, service: str) -> None:  # fmt: skip
    world.platform.down.add(service)
    body = told(world)
    assert body["complete"] is False
    # Limits that could not be read are not "no limits", and unread bots are not "no bots".
    assert "NO_LIMITS" not in {i["code"] for i in body["items"]}
    if service in ("oms", "research"):
        assert body["items"] == []
    world.platform.down.clear()
    assert told(world)["complete"] is True


def test_only_the_persons_own_records_are_read_and_nothing_is_changed(world: World) -> None:
    mine = world.who(roles=OWNER)
    answer = world.client.get(
        "/v1/assistant/next-steps", params={"account_id": ACCOUNT}, headers=mine
    )
    assert answer.status_code == 200, answer.text
    assert {r.method for r in world.platform.requests} == {"GET"}
    assert {r.headers["authorization"] for r in world.platform.requests} == {mine["Authorization"]}
    world.platform.requests.clear()
    stranger = world.client.get(
        "/v1/assistant/next-steps", params={"account_id": ACCOUNT},
        headers=world.who("stranger", accounts=(OTHER_ACCOUNT,)),
    )  # fmt: skip
    assert stranger.status_code == 403 and not world.platform.requests
    assert ask(world, OTHER_ACCOUNT).status_code == 404
    assert ask(world, "acc_../../x").status_code == 404
    service = world.who("oms", roles=(), accounts=(), actor_type="SERVICE", scopes=["service:oms"])
    assert world.client.get("/v1/assistant/next-steps", headers=service).status_code == 403
    assert world.client.get("/v1/assistant/next-steps").status_code == 401


def test_no_step_promises_a_result(world: World) -> None:
    p = world.platform
    p.policy = None
    p.bot("ERROR")
    p.plan()
    p.order("RISK_REJECTED")
    for item in told(world)["items"]:
        words = f"{item['title']} {item['text']}".lower()
        assert not any(word in words for word in ("profit", "guarantee", "earn", "will rise"))
