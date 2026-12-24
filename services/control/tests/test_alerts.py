"""Alerts inside the product (ADR 0026), through the real service and database."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk import tokens
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .conftest import Person, World, key

pytestmark = [pytest.mark.req("V3-06.13"), pytest.mark.req("V3-17.12"), pytest.mark.at("AT-10")]
INTAKE = "/internal/v1/alerts/events"


def service(world: World, name: str, tenant_id: str) -> dict[str, str]:
    token, _ = world.client.app.state.control.access_token(  # type: ignore[attr-defined]
        subject=tokens.service_subject(name), tenant_id=tenant_id, token_id="svc.test", roles=[],
        account_ids=[], scopes=[tokens.service_scope(name)], actor_type="SERVICE", mfa=False,
        mode_ceiling=models.ExecutionMode.PAPER,
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"} | key()


def deliver(world: World, sender: str, tenant_id: str, *events: models.EventEnvelope) -> Any:
    return world.client.post(
        INTAKE,
        headers=service(world, sender, tenant_id),
        json={"events": [e.to_wire() for e in events]},
    )


def refused(person: Person, account_id: str, *codes: str, outcome: str = "REJECTED") -> models.EventEnvelope:  # fmt: skip
    decision = models.RiskDecision.model_validate(
        {
            "risk_decision_id": new_id("risk_decision"), "account_id": account_id,
            "intent_id": new_id("intent"), "intent_hash": secrets.token_hex(32),
            "outcome": outcome, "reason_codes": list(codes), "checks": [], "policy_version": 1,
            "kill_epoch": 0, "decided_at": datetime.now(UTC), "mode": "PAPER", "simulated": True,
        }
    )  # fmt: skip
    return new_event("risk.decision/v1", decision, producer="risk", correlation_id="t", sequence=0,
                     tenant_id=person.tenant_id)  # fmt: skip


def order(person: Person, account_id: str, order_id: str, state: str, sequence: int) -> models.EventEnvelope:  # fmt: skip
    now = datetime.now(UTC)
    value = models.Order.model_validate(
        {
            "order_id": order_id, "account_id": account_id, "state": state,
            "filled_quantity": "0", "remaining_quantity": "1", "venue": "PAPER",
            "created_at": now, "updated_at": now, "state_sequence": sequence, "mode": "PAPER",
            "simulated": True,
            "intent": {
                "intent_id": new_id("intent"), "tenant_id": person.tenant_id,
                "account_id": account_id, "instrument_id": new_id("instrument"), "side": "BUY",
                "type": "MARKET", "quantity": "1", "time_in_force": "DAY",
                "client_order_id": secrets.token_hex(8), "source": "MANUAL", "mode": "PAPER",
                "decision_time": now, "expires_at": now, "intent_hash": secrets.token_hex(32),
            },
        }
    )  # fmt: skip
    return new_event("order.state/v1", value, producer="oms", correlation_id="t",
                     sequence=sequence, tenant_id=person.tenant_id)  # fmt: skip


def halt(person: Person, halt_id: str, status: str, scope: str = "TENANT", scope_id: str | None = None) -> models.EventEnvelope:  # fmt: skip
    value = models.Halt.model_validate(
        {
            "halt_id": halt_id, "tenant_id": person.tenant_id, "scope": scope, "scope_id": scope_id,
            "status": status, "reason": "Prices look wrong", "kill_epoch": 4,
            "created_by": person.user_id, "created_at": datetime.now(UTC),
            "open_orders_at_halt": 0, "cancel_requests_sent": 0,
        }
    )  # fmt: skip
    return new_event("risk.halt/v1", value, producer="risk", correlation_id="t",
                     sequence=0 if status == "ACTIVE" else 1, tenant_id=person.tenant_id)  # fmt: skip


def price_alert(person: Person, alert_id: str, status: str = "TRIGGERED", sequence: int = 0, **fields: Any) -> models.EventEnvelope:  # fmt: skip
    now = datetime.now(UTC)
    value = models.PriceAlert.model_validate(
        {
            "price_alert_id": alert_id, "user_id": person.user_id, "symbol": "SIMBANK",
            "instrument_id": new_id("instrument"), "venue": "SIM", "condition": "ABOVE",
            "price": "120.00", "currency": "INR", "status": status, "created_at": now,
            "triggered_at": now if status == "TRIGGERED" else None,
            "triggered_price": "120.35" if status == "TRIGGERED" else None,
            "data_source": "SYNTHETIC", "simulated": True,
        } | fields
    )  # fmt: skip
    return new_event(f"market.alert.{status.lower()}/v1", value, producer="data",
                     correlation_id="t", sequence=sequence, tenant_id=person.tenant_id)  # fmt: skip


def listed(world: World, person: Person, **query: str) -> dict[str, Any]:
    response = world.client.get("/v1/alerts", headers=person.auth, params=query)
    assert response.status_code == 200, response.text
    models.AlertPage.model_validate(response.json())
    return dict(response.json())


def acknowledge(world: World, person: Person, alert_id: str) -> Any:
    return world.client.post(f"/v1/alerts/{alert_id}/acknowledge", headers=person.auth | key())


def test_an_unknown_order_alerts_until_its_outcome_is_known(world: World) -> None:
    person, account, order_id = world.new_workspace("INDIVIDUAL"), new_id("account"), new_id("order")  # fmt: skip
    unknown = order(person, account, order_id, "UNKNOWN", 3)
    assert deliver(world, "oms", person.tenant_id, unknown).json() == {
        "received": 1, "raised": 1, "resolved": 0, "ignored": 0,
    }  # fmt: skip
    [alert] = listed(world, person)["items"]
    assert (alert["kind"], alert["severity"], alert["status"]) == ("UNKNOWN_ORDER", "CRITICAL", "OPEN")  # fmt: skip
    assert alert["subject_id"] == order_id and alert["account_id"] == account
    assert alert["simulated"] is True

    # Seeing it does not end it: only the order's own outcome does.
    seen = acknowledge(world, person, alert["alert_id"])
    assert seen.status_code == 200 and seen.json()["status"] == "OPEN"
    assert seen.json()["acknowledged_by"] == person.user_id
    page = listed(world, person)
    assert page["open_count"] == 1 and page["unacknowledged_count"] == 0

    done = deliver(world, "oms", person.tenant_id, order(person, account, order_id, "FILLED", 4))
    assert done.json()["resolved"] == 1
    # The first event delivered again, late, does not bring the alert back.
    assert deliver(world, "oms", person.tenant_id, unknown).json()["ignored"] == 1
    page = listed(world, person)
    assert page["open_count"] == 0 and page["items"][0]["status"] == "RESOLVED"

    # A new unknown state of the same order is a new alert.
    again = order(person, account, order_id, "UNKNOWN", 5)
    assert deliver(world, "oms", person.tenant_id, again).json()["raised"] == 1
    assert len(listed(world, person)["items"]) == 2


def test_ordinary_order_states_raise_nothing(world: World) -> None:
    person, account, order_id = world.new_workspace("INDIVIDUAL"), new_id("account"), new_id("order")  # fmt: skip
    states = ["CREATED", "APPROVED", "SUBMITTING", "WORKING", "FILLED"]
    events = [order(person, account, order_id, state, n) for n, state in enumerate(states)]
    assert deliver(world, "oms", person.tenant_id, *events).json()["ignored"] == len(states)
    assert listed(world, person)["items"] == []


def test_a_halt_alerts_until_it_is_lifted(world: World) -> None:
    person, halt_id = world.new_workspace("INDIVIDUAL"), new_id("halt")
    started = halt(person, halt_id, "ACTIVE")
    deliver(world, "risk", person.tenant_id, started)
    assert deliver(world, "risk", person.tenant_id, started).json()["ignored"] == 1
    [alert] = listed(world, person, status="OPEN")["items"]
    assert alert["kind"] == "HALT" and "Prices look wrong" in alert["detail"]
    assert alert["account_id"] is None
    deliver(world, "risk", person.tenant_id, halt(person, halt_id, "RESUMED"))
    assert listed(world, person, status="OPEN")["items"] == []
    assert len(listed(world, person, status="RESOLVED")["items"]) == 1


def test_repeated_refusals_are_counted_on_one_alert(world: World) -> None:
    person, account = world.new_workspace("INDIVIDUAL"), new_id("account")
    first = refused(person, account, "RISK_LIMIT")
    second = refused(person, account, "RISK_LIMIT")
    deliver(world, "risk", person.tenant_id, first, second)
    deliver(world, "risk", person.tenant_id, second)  # delivered twice, counted once
    deliver(world, "risk", person.tenant_id, refused(person, account, "STALE_DATA", "RISK_LIMIT"))
    stale, limit = listed(world, person)["items"]
    assert (limit["kind"], limit["occurrences"]) == ("RISK_REJECTED", 2)
    assert limit["severity"] == "WARNING" and "a risk limit would be exceeded" in limit["detail"]
    assert (stale["kind"], stale["reason_codes"]) == ("STALE_DATA", ["RISK_LIMIT", "STALE_DATA"])

    closed = acknowledge(world, person, limit["alert_id"])
    assert closed.json()["status"] == "RESOLVED", "a refusal has no later end of its own"
    repeat = acknowledge(world, person, limit["alert_id"])
    assert repeat.json() == closed.json()
    deliver(world, "risk", person.tenant_id, refused(person, account, "RISK_LIMIT"))
    assert listed(world, person)["items"][0]["occurrences"] == 1, "after closing, a new alert"


def test_approvals_and_refusals_with_their_own_alert_raise_nothing(world: World) -> None:
    person, account = world.new_workspace("INDIVIDUAL"), new_id("account")
    events = [
        refused(person, account, "OK", outcome="APPROVED"),
        refused(person, account, "HALTED"),
        refused(person, account, "UNKNOWN_ORDER", "HALTED"),
    ]
    assert deliver(world, "risk", person.tenant_id, *events).json()["ignored"] == 3
    assert listed(world, person)["items"] == []


def test_only_the_owning_service_delivers_and_only_for_its_token_tenant(world: World) -> None:
    person, other = world.new_workspace("INDIVIDUAL"), world.new_workspace("INDIVIDUAL")
    event = refused(person, new_id("account"), "RISK_LIMIT")
    assert deliver(world, "oms", person.tenant_id, event).status_code == 403
    assert deliver(world, "risk", other.tenant_id, event).status_code == 403
    body = {"events": [event.to_wire()]}
    assert world.client.post(INTAKE, headers=person.auth | key(), json=body).status_code == 403
    proxied = service(world, "risk", person.tenant_id) | {"X-Forwarded-For": "203.0.113.9"}
    assert world.client.post(INTAKE, headers=proxied, json=body).status_code == 404
    foreign = event.to_wire() | {"event_type": "trade.fill/v1", "producer": "oms"}
    wrong = world.client.post(
        INTAKE, headers=service(world, "oms", person.tenant_id), json={"events": [foreign]}
    )
    assert wrong.status_code == 422
    assert listed(world, person)["items"] == [] and listed(world, other)["items"] == []


def test_people_see_and_acknowledge_only_what_concerns_them(world: World) -> None:
    admin = world.new_workspace()
    trader, stranger = world.invite(admin, ["TRADER_OPERATOR"]), world.new_workspace()
    mine, theirs = (
        world.client.post(
            "/v1/accounts",
            headers=admin.auth | key(),
            json={"name": name, "kind": "PAPER", "base_currency": "INR"},
        ).json()["account_id"]
        for name in ("Mine", "Theirs")
    )
    world.step_up(admin)
    assigned = world.client.put(
        f"/v1/members/{trader.user_id}/accounts",
        headers=admin.auth | key(),
        json={"account_ids": [mine]},
    )
    assert assigned.status_code == 200, assigned.text
    world.sign_in(trader)
    deliver(
        world, "risk", admin.tenant_id,
        refused(admin, mine, "RISK_LIMIT"), refused(admin, theirs, "RISK_LIMIT"),
        halt(admin, new_id("halt"), "ACTIVE"),
    )  # fmt: skip
    everything = listed(world, admin)
    assert everything["open_count"] == 3
    seen = listed(world, trader)
    assert {a["account_id"] for a in seen["items"]} == {mine, None} and seen["open_count"] == 2
    assert listed(world, trader, account_id=theirs)["items"] == []
    assert listed(world, stranger)["items"] == []
    hidden = next(a for a in everything["items"] if a["account_id"] == theirs)["alert_id"]
    assert acknowledge(world, trader, hidden).status_code == 404
    assert acknowledge(world, stranger, hidden).status_code == 404

    visible = next(a for a in seen["items"] if a["account_id"] == mine)["alert_id"]
    assert acknowledge(world, trader, visible).status_code == 200
    trail = world.client.get(
        "/v1/audit/events", headers=admin.auth, params={"action": "alert.acknowledged"}
    ).json()["items"]
    assert [(r["actor_id"], r["resource_id"]) for r in trail] == [(trader.user_id, visible)]


def test_the_list_pages_newest_first(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    events = [refused(person, new_id("account"), "RISK_LIMIT") for _ in range(5)]
    deliver(world, "risk", person.tenant_id, *events)
    found: list[str] = []
    cursor: str | None = None
    while True:
        page = listed(world, person, limit="2", **({"cursor": cursor} if cursor else {}))
        found += [a["alert_id"] for a in page["items"]]
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    assert len(found) == 5 and found == sorted(found, reverse=True)


def notices(world: World, person: Person, **query: str) -> dict[str, Any]:
    response = world.client.get("/v1/price-notices", headers=person.auth, params=query)
    assert response.status_code == 200, response.text
    models.PriceNoticePage.model_validate(response.json())
    return dict(response.json())


def see(world: World, person: Person, notice_id: str) -> Any:
    url = f"/v1/price-notices/{notice_id}/acknowledge"
    return world.client.post(url, headers=person.auth | key())


@pytest.mark.req("V3-01.01")
def test_a_reached_price_is_shown_to_its_owner_and_to_nobody_else(world: World) -> None:
    admin = world.new_workspace()
    trader = world.invite(admin, ["TRADER_OPERATOR"])
    watched = new_id("price_alert")
    event = price_alert(trader, watched, note="Sell half")
    assert deliver(world, "data", admin.tenant_id, event).json()["raised"] == 1
    assert deliver(world, "data", admin.tenant_id, event).json()["ignored"] == 1, "sent twice"

    mine = notices(world, trader)
    [notice] = mine["items"]
    assert (notice["price_alert_id"], notice["status"], notice["simulated"]) == (watched, "OPEN", True)  # fmt: skip
    assert notice["title"] == "SIMBANK is above 120.00 INR"
    assert notice["detail"] == "The price was 120.35 INR, a generated price. Your note: Sell half"
    assert mine["unacknowledged_count"] == 1

    # The administrator oversees every account, but this is not about an account.
    theirs = notices(world, admin)
    assert theirs["items"] == [] and theirs["unacknowledged_count"] == 0
    assert see(world, admin, notice["notice_id"]).status_code == 404
    # A client that knows only the workspace's alerts sees nothing new in them.
    for person in (admin, trader):
        alerts = listed(world, person)
        assert alerts["items"] == [] and alerts["unacknowledged_count"] == 0

    # Armed again and reached again before anyone looked: one notice, with the newest price.
    again = price_alert(trader, watched, sequence=1, triggered_price="121.10")
    deliver(world, "data", admin.tenant_id, again)
    [notice] = notices(world, trader)["items"]
    assert notice["occurrences"] == 2 and "121.10" in notice["detail"]
    closed = see(world, trader, notice["notice_id"])
    assert closed.status_code == 200 and closed.json()["status"] == "RESOLVED"
    assert see(world, trader, notice["notice_id"]).json() == closed.json(), "seen twice"
    assert notices(world, trader)["unacknowledged_count"] == 0

    # Reached once more after it was seen: a new notice.
    deliver(world, "data", admin.tenant_id, price_alert(trader, watched, sequence=2))
    assert len(notices(world, trader)["items"]) == 2
    assert len(notices(world, trader, status="OPEN")["items"]) == 1
    assert notices(world, trader, status="RESOLVED")["items"] == [closed.json()]
    first = notices(world, trader, limit="1")
    second = notices(world, trader, limit="1", cursor=first["next_cursor"])
    assert second["items"] == [closed.json()] and second.get("next_cursor") is None


@pytest.mark.req("V3-14.05")
def test_a_reached_exchange_price_keeps_the_line_that_it_is_not_for_sharing(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    line = "Contains figures derived from CoinDCX prices. Not for sharing."
    event = price_alert(
        person, new_id("price_alert"), venue="COINDCX", triggered_price="8512345.67",
        data_source="EXCHANGE_PUBLIC_INTERNAL", simulated=False, sharing_notice=line, note="Look",
    )  # fmt: skip
    deliver(world, "data", person.tenant_id, event)
    [notice] = notices(world, person)["items"]
    assert notice["detail"] == (
        f"The price was 8512345.67 INR, a real market price. {line} Your note: Look"
    )


def test_an_expired_price_alert_raises_nothing_and_only_the_data_service_reports_prices(
    world: World,
) -> None:
    person = world.new_workspace("INDIVIDUAL")
    expired = price_alert(person, new_id("price_alert"), "EXPIRED")
    assert deliver(world, "data", person.tenant_id, expired).json()["ignored"] == 1
    assert notices(world, person)["items"] == []
    reached = price_alert(person, new_id("price_alert"))
    assert deliver(world, "risk", person.tenant_id, reached).status_code == 403
