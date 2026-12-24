"""Live updates (ADR 0027), over a real WebSocket, the real service and PostgreSQL."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_control.stream import Hub, hints_of
from aadhi_sdk.ids import new_id
from starlette.websockets import WebSocketDisconnect

from .conftest import Person, World, key
from .test_alerts import acknowledge, deliver, halt, listed, order, price_alert

pytestmark = [
    pytest.mark.req("V3-04.10"), pytest.mark.req("V3-05.02"), pytest.mark.at("AT-09"),
]  # fmt: skip


@pytest.fixture
def hub(world: World) -> Hub:
    found = world.client.app.state.stream  # type: ignore[attr-defined]
    assert isinstance(found, Hub)
    found.gather_seconds = 0.01
    return found


def ticket(world: World, person: Person) -> str:
    response = world.client.post("/v1/stream/tickets", headers=person.auth)
    assert response.status_code == 201, response.text
    return models.StreamTicket.model_validate(response.json()).ticket


def connect(world: World, value: str, **headers: str) -> Any:
    return world.client.websocket_connect(f"/v1/stream?ticket={value}", headers=headers)


def next_message(socket: Any) -> models.StreamMessage:
    return models.StreamMessage.model_validate(socket.receive_json())


def ready(socket: Any) -> None:
    assert next_message(socket).kind == "READY"


def hears(socket: Any) -> tuple[str, str | None]:
    message = next_message(socket)
    assert message.kind == "CHANGED" and message.topic is not None and message.simulated is True
    return message.topic.value, message.account_id


def closed_with(socket: Any) -> int:
    with pytest.raises(WebSocketDisconnect) as caught:
        socket.receive_json()
    return caught.value.code


def open_account(world: World, person: Person) -> str:
    response = world.client.post(
        "/v1/accounts", headers=person.auth | key(),
        json={"name": new_id("account"), "kind": "PAPER", "base_currency": "USD",
              "starting_cash": {"amount": "1000", "currency": "USD"}},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    return str(response.json()["account_id"])


def test_a_change_reaches_the_open_app_as_a_hint_without_data(world: World, hub: Hub) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account, order_id = open_account(world, person), new_id("order")
    with connect(world, ticket(world, person)) as socket:
        ready(socket)
        assert deliver(world, "oms", person.tenant_id, order(person, account, order_id, "UNKNOWN", 3)).status_code == 200  # fmt: skip
        raw = socket.receive_json()
        assert set(raw) == {"kind", "topic", "account_id", "at", "simulated"}
        assert (raw["topic"], raw["account_id"]) == ("orders", account)
        assert hears(socket) == ("alerts", account)
        [alert] = listed(world, person)["items"]
        acknowledge(world, person, alert["alert_id"])
        assert hears(socket) == ("alerts", account)
        deliver(world, "risk", person.tenant_id, halt(person, new_id("halt"), "ACTIVE"))
        assert {hears(socket), hears(socket)} == {("risk", None), ("alerts", None)}


def test_every_kind_of_result_names_its_topic_and_account() -> None:
    account = new_id("account")
    expected = {models.Fill: "fills", models.Bot: "bots", models.PostingGroup: "portfolio"}
    for payload, topic in expected.items():
        [found] = hints_of(payload.model_construct(account_id=account))
        assert (found.topic.value, found.account_id, found.user_id) == (topic, account, None)


def test_a_person_hears_only_of_their_own_accounts(world: World, hub: Hub) -> None:
    admin = world.new_workspace()
    manager, trader = world.invite(admin, ["PORTFOLIO_MANAGER"]), world.invite(admin, ["TRADER_OPERATOR"])  # fmt: skip
    outsider = world.new_workspace("INDIVIDUAL")
    account = open_account(world, manager)
    with (
        connect(world, ticket(world, admin)) as overseer,
        connect(world, ticket(world, manager)) as owner,
        connect(world, ticket(world, trader)) as colleague,
        connect(world, ticket(world, outsider)) as other,
    ):
        for socket in (overseer, owner, colleague, other):
            ready(socket)
        deliver(world, "oms", admin.tenant_id, order(admin, account, new_id("order"), "ACKNOWLEDGED", 2))  # fmt: skip
        assert hears(overseer) == hears(owner) == ("orders", account)
        # What comes next is for the whole workspace. The colleague hears that first, so the
        # hint before it never reached them. The other workspace hears its own first.
        deliver(world, "risk", admin.tenant_id, halt(admin, new_id("halt"), "ACTIVE"))
        assert hears(colleague) in {("risk", None), ("alerts", None)}
        deliver(world, "oms", outsider.tenant_id, order(outsider, open_account(world, outsider), new_id("order"), "ACKNOWLEDGED", 2))  # fmt: skip
        assert hears(other)[0] == "orders"


def test_a_new_account_is_heard_without_connecting_again(world: World, hub: Hub) -> None:
    person = world.new_workspace()
    manager = world.invite(person, ["PORTFOLIO_MANAGER"])
    with connect(world, ticket(world, manager)) as socket:
        ready(socket)
        account = open_account(world, manager)
        deliver(world, "oms", manager.tenant_id, order(manager, account, new_id("order"), "ACKNOWLEDGED", 2))  # fmt: skip
        assert hears(socket) == ("orders", account)


@pytest.mark.req("V3-05.02")
def test_a_ticket_works_once_and_only_while_it_is_fresh(world: World, hub: Hub) -> None:
    person = world.new_workspace("INDIVIDUAL")
    value = ticket(world, person)
    with connect(world, value) as socket:
        ready(socket)
    late = ticket(world, person)
    world.admin_sql("UPDATE stream_tickets SET expires_at = now() - interval '1 second'")
    kind, tenant, record, secret = ticket(world, person).split(".")
    foreign = world.new_workspace("INDIVIDUAL").tenant_id
    for bad in (value, late, "", "nonsense", f"{kind}.{tenant}.{record}.{secret[::-1]}", f"{kind}.{foreign}.{record}.{secret}"):  # fmt: skip
        with connect(world, bad) as socket:
            assert closed_with(socket) == 4401, bad
    assert world.client.post("/v1/stream/tickets").status_code == 401


def test_signing_out_ends_the_connection_at_once(world: World, hub: Hub) -> None:
    person = world.new_workspace("INDIVIDUAL")
    unused = ticket(world, person)
    with connect(world, ticket(world, person)) as socket:
        ready(socket)
        world.client.post("/v1/auth/sign-out", json={"refresh_token": person.tokens.refresh_token})
        assert closed_with(socket) == 4401
    with connect(world, unused) as socket:  # taken before, used after
        assert closed_with(socket) == 4401


def test_a_disabled_person_is_cut_off_at_the_next_heartbeat(world: World, hub: Hub) -> None:
    hub.heartbeat_seconds = 0.05
    person = world.new_workspace("INDIVIDUAL")
    with connect(world, ticket(world, person)) as socket:
        ready(socket)
        assert next_message(socket).kind == "HEARTBEAT"
        world.admin_sql("UPDATE users SET status = 'DISABLED' WHERE user_id = %s", [person.user_id])
        with pytest.raises(WebSocketDisconnect) as caught:
            for _ in range(200):
                assert next_message(socket).kind == "HEARTBEAT"
        assert caught.value.code == 4401


def test_another_website_cannot_open_the_connection(world: World, hub: Hub) -> None:
    person = world.new_workspace("INDIVIDUAL")
    for origin in ("https://evil.example", "http://testserver", "null"):
        with (
            pytest.raises(WebSocketDisconnect),
            connect(world, ticket(world, person), origin=origin),
        ):
            pass
    with connect(world, ticket(world, person), origin="https://testserver") as socket:
        ready(socket)


def test_connections_are_limited_and_take_no_messages(world: World, hub: Hub) -> None:
    hub.per_person = 1
    person = world.new_workspace("INDIVIDUAL")
    with connect(world, ticket(world, person)) as first:
        ready(first)
        with connect(world, ticket(world, person)) as second:
            assert closed_with(second) == 4429
        first.send_text("hello")
        assert closed_with(first) == 1003
    with connect(world, ticket(world, person)) as again:
        ready(again)


def test_after_an_interruption_everyone_is_told_to_fetch_again(world: World, hub: Hub) -> None:
    person = world.new_workspace("INDIVIDUAL")
    account = open_account(world, person)
    with connect(world, ticket(world, person)) as socket:
        ready(socket)
        cut = world.admin_sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE application_name = 'control-stream' AND datname = current_database()"
        )
        assert cut
        ready(socket)
        deliver(world, "oms", person.tenant_id, order(person, account, new_id("order"), "ACKNOWLEDGED", 2))  # fmt: skip
        assert hears(socket) == ("orders", account)


def test_a_price_alert_is_heard_by_its_owner_only(world: World, hub: Hub) -> None:
    admin = world.new_workspace()
    trader = world.invite(admin, ["TRADER_OPERATOR"])
    with connect(world, ticket(world, admin)) as overseer, connect(world, ticket(world, trader)) as owner:  # fmt: skip
        ready(overseer)
        ready(owner)
        for status in ("EXPIRED", "TRIGGERED"):
            deliver(world, "data", trader.tenant_id, price_alert(trader, new_id("price_alert"), status))  # fmt: skip
            assert hears(owner) == ("alerts", None)
        # The administrator's next message is the one after it, about the whole workspace.
        deliver(world, "risk", admin.tenant_id, halt(admin, new_id("halt"), "ACTIVE"))
        assert hears(overseer) == ("risk", None)
