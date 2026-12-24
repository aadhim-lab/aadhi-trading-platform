"""Books that do not reconcile stop new exposure in the account, and nothing else."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .conftest import World, failed

URL = "/internal/v1/risk/events"
pytestmark = pytest.mark.req("V3-12.02")


@pytest.fixture(autouse=True)
def _policy(world: World) -> None:
    assert world.set_policy().status_code in (200, 201)


def case(world: World, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "case_id": new_id("reconciliation_case"),
        "account_id": world.account,
        "kind": "POSITION_MISMATCH",
        "status": "OPEN",
        "source_event_id": None,
        "detail": "The venue reports a position the books do not hold.",
        "opened_at": world.h.clock().isoformat(),
    }
    return base | fields


def envelope(world: World, payload: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """As the ledger sends it. The closing event is the same case on its own topic; it also
    carries fields a later contract adds, which risk must not trip over."""
    event = new_event(
        "reconcile.exception/v1", models.ReconciliationCase.model_validate(payload),
        producer="ledger", correlation_id="reconcile", sequence=0, tenant_id=world.tenant,
        event_time=world.h.clock(), simulated=True,
    )  # fmt: skip
    wire: dict[str, Any] = event.to_wire()
    if payload["status"] == "RESOLVED":
        wire["event_type"] = "reconcile.resolved/v1"
        wire["payload"] |= {"resolved_at": wire["payload"]["opened_at"], "external_activity_id": None}  # fmt: skip
    return wire | changes


def deliver(world: World, *events: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    sender = headers or world.h.service(world.tenant, "ledger")
    return world.client.post(URL, headers=sender | world.key(), json={"events": list(events)})


def told(world: World, *payloads: dict[str, Any]) -> dict[str, Any]:
    response = deliver(world, *(envelope(world, p) for p in payloads))
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


def hold(world: World, quantity: str = "10") -> None:
    """A filled purchase: the account now holds a position."""
    bought = world.reserve(quantity=quantity)
    assert bought["outcome"] == "APPROVED", (bought["reason_codes"], failed(bought))
    rid = bought["reservation"]["reservation_id"]
    assert world.step(rid, "confirm", intent_hash=bought["intent_hash"]).status_code == 200
    filled = world.step(rid, "release", reason="FILLED", fill_quantity=quantity,
                        fill_price="100.00", venue_execution_id=new_id("fill"))  # fmt: skip
    assert filled.status_code == 200, filled.text


def test_an_open_case_refuses_new_exposure_and_still_lets_the_account_get_out(
    world: World,
) -> None:
    hold(world)
    opened = case(world)
    assert told(world, opened) == {"received": 1, "applied": 1, "duplicates": 0, "parked": 0}

    more = world.reserve(quantity="1")
    assert more["outcome"] == "REJECTED" and failed(more) == {"books_reconciled"}
    assert more["reason_codes"] == ["INCOMPLETE_EVIDENCE"] and more["reservation"] is None
    out = world.reserve(side="SELL", quantity="10")
    assert out["outcome"] == "APPROVED", out["checks"]
    # The emergency stop does not wait for the books either.
    assert world.halt().status_code == 201


def test_only_that_account_is_held_back(world: World) -> None:
    other = new_id("account")
    world.set_policy(account=other)
    world.h.portfolio.set(other, "1000000")
    told(world, case(world))
    assert world.reserve()["outcome"] == "REJECTED"
    assert failed(world.reserve(account_id=other)) == set()


def test_only_the_ledgers_word_lifts_it_and_every_case_must_be_resolved(world: World) -> None:
    first, second = case(world), case(world, kind="CASH_MISMATCH")
    assert told(world, first, second)["applied"] == 2
    assert told(world, first | {"status": "RESOLVED"})["applied"] == 1
    assert "books_reconciled" in failed(world.reserve()), "one case is still open"
    assert told(world, second | {"status": "RESOLVED"})["applied"] == 1
    assert world.reserve()["outcome"] == "APPROVED"


def test_a_case_delivered_again_or_out_of_order_changes_nothing(world: World) -> None:
    opened = case(world)
    assert told(world, opened)["applied"] == 1
    assert told(world, opened) == {"received": 1, "applied": 0, "duplicates": 1, "parked": 0}
    assert told(world, opened | {"status": "RESOLVED"})["applied"] == 1
    # The first announcement arriving late must not close the account again.
    assert told(world, opened)["duplicates"] == 1
    assert world.reserve()["outcome"] == "APPROVED"
    # A case that is resolved before its opening arrives never blocks.
    late = case(world)
    assert told(world, late | {"status": "RESOLVED"})["applied"] == 1
    assert told(world, late)["duplicates"] == 1
    assert world.reserve(client_order_id="after")["outcome"] == "APPROVED"
    # A case is never moved to another account.
    stuck = case(world)
    told(world, stuck)
    assert told(world, stuck | {"status": "RESOLVED", "account_id": new_id("account")})["duplicates"] == 1  # fmt: skip
    assert "books_reconciled" in failed(world.reserve(client_order_id="still"))


def test_resting_orders_that_would_add_exposure_are_named_for_cancelling(world: World) -> None:
    hold(world)
    resting = [
        world.reserve(quantity="1", limit_price="99.00"),
        world.reserve(side="SELL", quantity="5", limit_price="100.05"),
    ]
    for decision in resting:
        assert decision["outcome"] == "APPROVED", failed(decision)
        rid = decision["reservation"]["reservation_id"]
        assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code == 200

    def named() -> list[dict[str, Any]]:
        answer = world.client.post("/internal/v1/risk/limit-checks", headers=world.oms | world.key())  # fmt: skip
        assert answer.status_code == 200, answer.text
        items: list[dict[str, Any]] = answer.json()["items"]
        return items

    assert named() == []
    opened = case(world)
    told(world, opened)
    # The account's value is not needed to say this: the ledger may be the one in doubt.
    world.h.portfolio.down = True
    assert named() == [
        {"account_id": world.account, "limits": [], "intent_ids": [resting[0]["intent_id"]]}
    ]
    world.h.portfolio.down = False
    told(world, opened | {"status": "RESOLVED"})
    assert named() == []


def test_only_the_ledger_delivers_cases_and_only_for_its_own_tenant(world: World) -> None:
    event = envelope(world, case(world))
    ingress = world.h.service(world.tenant, "ingress")
    for sender in (world.trader, world.officer, world.oms, ingress):
        assert deliver(world, event, headers=sender).status_code == 403
    assert world.client.post(URL, headers=world.key(), json={"events": [event]}).status_code == 401
    other = new_id("tenant")
    assert deliver(world, event, headers=world.h.service(other, "ledger")).status_code == 403
    assert deliver(world, event | {"tenant_id": other}).status_code == 403
    assert deliver(world, event | {"producer": "ingress"}).status_code == 403
    assert deliver(world, event | {"payload": {"case_id": "x"}}).status_code == 422
    # A block is not lifted, or raised, by an event whose topic and status disagree.
    assert deliver(world, event | {"event_type": "reconcile.resolved/v1"}).status_code == 422
    closed = envelope(world, case(world, status="RESOLVED"))
    assert deliver(world, closed | {"event_type": "reconcile.exception/v1"}).status_code == 422
    # The ledger does not deliver imported trades, and services are not mixed in one delivery.
    assert deliver(world, event | {"event_type": "import.trade/v1"}).status_code == 403
    assert deliver(world, event, event | {"event_type": "import.trade/v1"}).status_code == 422
    assert world.reserve()["outcome"] == "APPROVED", "nothing above was taken"
    assert deliver(world, event).status_code == 200
    assert world.reserve(client_order_id="b")["outcome"] == "REJECTED"
