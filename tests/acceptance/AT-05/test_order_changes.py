"""AT-05.10 and AT-05.11: asking about an order, cancelling it and replacing it.

All services run together. Prices are the data service's own; the feed is told to move them.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models

from .._platform import Caller, Platform, Workspace


async def _seen(p: Platform, who: Caller, order: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = await p.call("getOrder", who, order_id=order["order_id"])
    return found


def _live(p: Platform, ws: Workspace) -> int:
    """How many reservations risk still holds for the account."""
    [(count,)] = p.sql(
        "SELECT count(*) FROM risk.reservations WHERE account_id = %s "
        "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
        [ws.account],
    )
    return int(count)


def _working_at_venue(p: Platform, ws: Workspace) -> list[str]:
    return [
        book.order.order_id for (account, _), book in p.venue._books.items()
        if account == ws.account and book.state in {"ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED"}
    ]  # fmt: skip


async def _strangers(p: Platform, ws: Workspace) -> tuple[Caller, Caller]:
    """A colleague without the account, and a person of another organisation."""
    colleague = await p.member(ws.admin, models.Role.TRADER_OPERATOR)
    return colleague, (await Workspace.create(p)).manager


@pytest.mark.scenario("AT-05.10")
@pytest.mark.req("V3-13.09", "V3-10.02")
async def test_a_cancel_is_done_only_when_the_venue_says_so(
    platform: Platform, organisation: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    order = await ws.resting_order()
    assert (await _seen(p, who, order))["state"] == "WORKING"

    for stranger in await _strangers(p, ws):
        for operation in ("getOrder", "cancelOrder"):
            answer = await p.ask(operation, stranger, order_id=order["order_id"])
            assert answer.status_code in {403, 404}, (operation, answer.text)
    assert (await _seen(p, who, order))["state"] == "WORKING"

    # The venue does not answer. The cancel is wanted, not done: the order may still trade,
    # so nothing is given back.
    async def no_answer(order: models.Order) -> models.Order:
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(p.venue, "cancel", no_answer)
        asked = await p.call("cancelOrder", who, order_id=order["order_id"])
        assert asked["state"] == "CANCEL_PENDING"
        await p.deliver()
        assert (await _seen(p, who, order))["state"] == "CANCEL_PENDING" and _live(p, ws) == 1
        assert _working_at_venue(p, ws) == [order["order_id"]]
    # It answers again. Nobody has to ask a second time, and asking again changes nothing.
    await p.deliver()
    done = await _seen(p, who, order)
    assert (done["state"], done["filled_quantity"]) == ("CANCELED", "0")
    again = await p.call("cancelOrder", who, order_id=order["order_id"])
    assert (again["state"], again["state_sequence"]) == ("CANCELED", done["state_sequence"])
    await p.deliver()
    assert _live(p, ws) == 0 and _working_at_venue(p, ws) == []

    # The price reaches the next order before its cancel does: it was bought, and says so.
    order = await ws.resting_order()
    p.feed.move(ws.instrument, Decimal("0.9"))
    p.advance(seconds=5)
    await p.venue.advance()
    late = await p.call("cancelOrder", who, order_id=order["order_id"])
    assert late["state"] == "FILLED" and late["fills"]
    await p.deliver()
    assert (await _seen(p, who, order))["state"] == "FILLED" and _live(p, ws) == 0
    [position] = (await p.call("listPositions", who, account_id=ws.account))["items"]
    assert Decimal(position["quantity"]) == Decimal(late["filled_quantity"])


@pytest.mark.scenario("AT-05.11")
@pytest.mark.req("V3-13.10")
async def test_new_terms_are_a_new_order_that_risk_decides(
    platform: Platform, organisation: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    old = await ws.resting_order()
    size, price = Decimal(old["intent"]["quantity"]), Decimal(old["intent"]["limit_price"])
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    tick = Decimal(terms["tick_size"])

    # At the moment new terms reach the venue, the order they replace is not working there.
    submit, sent = p.venue.submit, 0

    async def alone(order: models.Order) -> models.Order:
        nonlocal sent
        replaced = order.intent.replaces_order_id
        assert replaced not in _working_at_venue(p, ws), "both work together"
        sent += replaced is not None
        return await submit(order)

    monkeypatch.setattr(p.venue, "submit", alone)

    async def replace(order: dict[str, Any], caller: Caller = who, **change: str) -> Any:
        return await p.ask("replaceOrder", caller, order_id=order["order_id"], json=change)

    # Terms risk refuses, terms that are not terms and people who may not: it stays as it was.
    for change, reason in (
        ({"quantity": str(size * 100000)}, "RISK_LIMIT"),
        ({"limit_price": str(price + tick / 10)}, "INELIGIBLE"),
    ):
        refused = await replace(old, **change)
        assert refused.status_code == 422 and reason in refused.json()["reason_codes"], refused.text
    assert (await replace(old)).status_code == 422
    for stranger in await _strangers(p, ws):
        assert (await replace(old, stranger, quantity=str(size * 2))).status_code in {403, 404}
    p.down.add("risk")
    assert (await replace(old, quantity=str(size * 2))).status_code == 503
    p.down.clear()
    kept = await _seen(p, who, old)
    assert (kept["state"], kept["intent"]) == ("WORKING", old["intent"])
    assert _working_at_venue(p, ws) == [old["order_id"]] and _live(p, ws) == 1

    # The venue does not confirm that the old order is gone, so the new one is not sent.
    async def no_answer(order: models.Order) -> models.Order:
        raise TimeoutError

    change = {"quantity": str(size * 2), "limit_price": str(price - tick)}
    with monkeypatch.context() as patch:
        patch.setattr(p.venue, "cancel", no_answer)
        assert (await replace(old, **change)).status_code == 409
    assert _working_at_venue(p, ws) == [old["order_id"]]
    assert (await _seen(p, who, old))["state"] == "WORKING"

    # Asked again with the same terms, it goes through: a new order with its own decision.
    answer = await replace(old, **change)
    assert answer.status_code == 202, answer.text
    new = answer.json()
    assert new["state"] == "WORKING" and new["order_id"] != old["order_id"]
    intent = new["intent"]
    assert (intent["quantity"], intent["limit_price"]) == (
        change["quantity"],
        change["limit_price"],
    )
    assert intent["replaces_order_id"] == old["order_id"]
    assert new["risk_decision_id"] and new["risk_decision_id"] != old["risk_decision_id"]
    assert intent["decision_id"] != old["intent"]["decision_id"]
    assert (await _seen(p, who, old))["state"] == "CANCELED"
    await p.deliver()
    assert _working_at_venue(p, ws) == [new["order_id"]] and _live(p, ws) == 1
    timeline = await p.call("getDecisionTimeline", who, decision_id=intent["decision_id"])
    kinds = [e["event_type"] for e in timeline["events"]]
    assert kinds[:3] == ["CANDIDATE_ADMITTED", "RISK_DECIDED", "DECISION_MADE"]
    assert timeline["events"][1]["payload"]["outcome"] == "APPROVED"

    assert sent == 1

    # Somebody cancels the order while its new terms are on their way: it is not wanted any
    # more, so they are not sent either.
    other, cancel = await ws.resting_order(), p.venue.cancel

    async def overtaken(order: models.Order) -> models.Order:
        monkeypatch.setattr(p.venue, "cancel", cancel)
        await p.call("cancelOrder", who, order_id=order.order_id)
        return await cancel(order)

    before = sent
    monkeypatch.setattr(p.venue, "cancel", overtaken)
    assert (await replace(other, limit_price=str(price - tick))).status_code == 409
    await p.deliver()
    assert (await _seen(p, who, other))["state"] == "CANCELED" and sent == before
    assert _working_at_venue(p, ws) == [new["order_id"]] and _live(p, ws) == 1

    # The price reaches the order before its new terms do: the fill stands, nothing is sent.
    p.feed.move(ws.instrument, Decimal("0.985"))
    p.advance(seconds=5)
    await p.venue.advance()
    assert (await replace(new, quantity=str(size * 3))).status_code == 409
    await p.deliver()
    assert (await _seen(p, who, new))["state"] == "FILLED"
    assert _working_at_venue(p, ws) == [] and _live(p, ws) == 0
    [position] = (await p.call("listPositions", who, account_id=ws.account))["items"]
    assert Decimal(position["quantity"]) == size * 2
