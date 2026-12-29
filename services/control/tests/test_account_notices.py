"""A loss limit that was reached, on the bell (ADR 0026), through the real service and database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .conftest import Person, World, key
from .test_alerts import deliver, listed

pytestmark = [pytest.mark.req("V3-06.10"), pytest.mark.req("V3-06.13")]


def breach(person: Person, account_id: str, breach_id: str, state: str = "REACHED", limit: str = "MAX_DAILY_LOSS", **fields: Any) -> models.EventEnvelope:  # fmt: skip
    now = datetime.now(UTC)
    cleared = state == "CLEARED"
    value = models.LimitBreach.model_validate(
        {
            "breach_id": breach_id, "tenant_id": person.tenant_id, "account_id": account_id,
            "limit": limit, "state": state, "sequence": 2 if cleared else 1,
            "limit_value": "5000", "observed": "5200.50",
            "currency": "INR" if limit == "MAX_DAILY_LOSS" else None, "reached_at": now,
            "cleared_at": now if cleared else None,
            "cleared_reason": "NEW_DAY" if cleared else None, "policy_version": 1,
            "simulated": True,
        } | fields
    )  # fmt: skip
    return new_event("risk.limit/v1", value, producer="risk", correlation_id="t",
                     sequence=value.sequence, tenant_id=person.tenant_id)  # fmt: skip


def open_account(world: World, person: Person) -> str:
    body = {"name": "Main", "kind": "PAPER", "base_currency": "INR"}
    made = world.client.post("/v1/accounts", headers=person.auth | key(), json=body)
    assert made.status_code == 201, made.text
    return str(made.json()["account_id"])


def notices(world: World, person: Person, **query: str) -> dict[str, Any]:
    response = world.client.get("/v1/account-notices", headers=person.auth, params=query)
    assert response.status_code == 200, response.text
    models.AccountNoticePage.model_validate(response.json())
    return dict(response.json())


def see(world: World, person: Person, notice_id: str) -> Any:
    url = f"/v1/account-notices/{notice_id}/acknowledge"
    return world.client.post(url, headers=person.auth | key())


@pytest.mark.req("V3-17.12")
def test_a_reached_loss_limit_shows_until_it_ends(world: World) -> None:
    admin = world.new_workspace()
    account = open_account(world, admin)
    lost = new_id("limit_breach")
    reached = breach(admin, account, lost)
    assert deliver(world, "risk", admin.tenant_id, reached).json()["raised"] == 1
    assert deliver(world, "risk", admin.tenant_id, reached).json()["ignored"] == 1, "sent twice"

    page = notices(world, admin)
    [notice] = page["items"]
    assert (notice["kind"], notice["status"], notice["simulated"]) == ("MAX_DAILY_LOSS", "OPEN", True)  # fmt: skip
    assert notice["detail"].startswith("The loss today was 5200.50 INR and the limit is 5000 INR.")
    assert page["unacknowledged_count"] == 1
    assert listed(world, admin)["items"] == [], "clients that know only alerts see nothing new"

    # Seen by somebody, but the account is still over its limit.
    seen = see(world, admin, notice["notice_id"]).json()
    assert seen["status"] == "OPEN" and seen["acknowledged_by"] == admin.user_id
    assert see(world, admin, notice["notice_id"]).json() == seen, "seen twice"
    assert notices(world, admin)["unacknowledged_count"] == 0

    ended = breach(admin, account, lost, "CLEARED")
    assert deliver(world, "risk", admin.tenant_id, ended).json()["resolved"] == 1
    # An old event that arrives late opens nothing again.
    assert deliver(world, "risk", admin.tenant_id, breach(admin, account, lost)).json()["ignored"] == 1  # fmt: skip
    [closed] = notices(world, admin, status="RESOLVED")["items"]
    assert "a new trading day began" in closed["detail"] and closed["acknowledged_at"]
    assert notices(world, admin, status="OPEN")["items"] == []


def test_an_end_that_arrives_first_leaves_nothing_open(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account = open_account(world, person)
    lost = new_id("limit_breach")
    for state in ("CLEARED", "REACHED"):
        deliver(world, "risk", person.tenant_id, breach(person, account, lost, state))
    [notice] = notices(world, person)["items"]
    assert notice["status"] == "RESOLVED" and notices(world, person)["unacknowledged_count"] == 0


def test_a_drawdown_is_a_percentage(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account = open_account(world, person)
    fell = breach(person, account, new_id("limit_breach"), limit="MAX_DRAWDOWN_PCT", limit_value="10", observed="10.4")  # fmt: skip
    deliver(world, "risk", person.tenant_id, fell)
    assert "was 10.4% and the limit is 10%." in notices(world, person)["items"][0]["detail"]


@pytest.mark.req("V3-11.07")
def test_losses_in_a_row_are_a_count_and_say_how_long_the_pause_is(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account = open_account(world, person)
    lost = new_id("limit_breach")
    run = {"limit": "MAX_LOSING_STREAK", "limit_value": "5", "observed": "5"}
    deliver(world, "risk", person.tenant_id, breach(person, account, lost, **run))
    [notice] = notices(world, person)["items"]
    assert notice["title"] == "An account paused after losing trades in a row"
    assert "The last 5 closed trades lost money and the limit is 5." in notice["detail"]
    assert "24 hours after the last loss" in notice["detail"]


@pytest.mark.req("V3-02.03")
def test_margin_that_is_not_covered_says_what_is_missing_and_that_nothing_is_closed(
    world: World,
) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account = open_account(world, person)
    short = new_id("limit_breach")
    terms = {
        "limit": "MARGIN_SHORT",
        "limit_value": "18600",
        "observed": "-1200.5",
        "currency": "INR",
    }
    deliver(world, "risk", person.tenant_id, breach(person, account, short, **terms))
    [notice] = notices(world, person)["items"]
    assert notice["title"] == "An account no longer covers its margin"
    assert "need 18600 INR and -1200.5 INR is free" in notice["detail"]
    assert "Nothing is closed for you" in notice["detail"]


@pytest.mark.req("V3-01.01")
def test_only_people_who_may_see_the_account_see_its_notice(world: World) -> None:
    admin = world.new_workspace()
    trader = world.invite(admin, ["TRADER_OPERATOR"])
    stranger = world.new_workspace()
    account = open_account(world, admin)
    event = breach(admin, account, new_id("limit_breach"))
    for sender in ("oms", "data"):
        assert deliver(world, sender, admin.tenant_id, event).status_code == 403
    deliver(world, "risk", admin.tenant_id, event)
    [notice] = notices(world, admin)["items"]
    for person in (trader, stranger):
        assert notices(world, person)["items"] == []
        assert notices(world, person)["unacknowledged_count"] == 0
        assert see(world, person, notice["notice_id"]).status_code == 404
