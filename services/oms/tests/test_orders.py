"""Orders from request to their end, against the real risk service and the real Passport."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_oms.orders import core
from aadhi_oms.orders.ports import Unavailable
from aadhi_risk import cli

from .conftest import World


@pytest.mark.req("V3-13.08", "V3-10.01")
def test_a_market_order_is_checked_recorded_filled_and_settled_with_risk(world: World) -> None:
    order = world.submit(type="MARKET", quantity="10")
    assert order["state"] == "FILLED" and order["simulated"] is True and order["mode"] == "PAPER"
    assert order["filled_quantity"] == "10" and order["remaining_quantity"] == "0"
    assert order["average_fill_price"] == {"amount": "100.050000", "currency": "INR"}
    assert order["venue"] == "PAPER" and order["risk_decision_id"]
    assert [f["simulated"] for f in order["fills"]] == [True]
    world.h.pump()
    assert world.held() == [] and world.position() == 10
    assert world.timeline(order) == [
        "CANDIDATE_ADMITTED:RECEIVED", "RISK_DECIDED:APPROVED", "DECISION_MADE:APPROVED",
        "ORDER_STATE:APPROVED", "ORDER_STATE:SUBMITTING", "FILL", "ORDER_STATE:FILLED",
    ]  # fmt: skip


def test_only_contract_routes_are_served_and_every_order_operation_is(world: World) -> None:
    from aadhi_oms.main import SERVICE
    from aadhi_sdk import conformance

    assert conformance.unexpected_routes(world.h.app, SERVICE) == set()
    served = {op.operation_id for op in conformance.implemented_operations(world.h.app, SERVICE)}
    assert served >= {"previewOrder", "submitOrder", "listOrders", "getOrder", "cancelOrder", "replaceOrder"}  # fmt: skip


def venue_orders(world: World) -> list[Any]:
    return [b for (account, _), b in world.h.venue._books.items() if account == world.account]


@pytest.mark.req("V3-10.05")
def test_the_same_request_again_is_the_same_order(world: World) -> None:
    body = world.h.request(world.account, world.instrument, type="MARKET")
    first = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=body)
    again = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=body)
    assert first.status_code == again.status_code == 202
    assert first.json()["order_id"] == again.json()["order_id"]
    assert len(venue_orders(world)) == 1 and len(again.json()["fills"]) == 1
    other = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=body | {"quantity": "11"})  # fmt: skip
    assert other.status_code == 409
    world.h.pump()
    assert world.position() == 10


@pytest.mark.req("V3-10.01")
def test_an_order_risk_refuses_goes_nowhere_and_the_refusal_is_on_record(world: World) -> None:
    order = world.submit(quantity="1000000")
    assert order["state"] == "RISK_REJECTED" and order["reason_codes"] == ["RISK_LIMIT"]
    assert order["risk_decision_id"] and order["remaining_quantity"] == "0"
    assert venue_orders(world) == [] and world.held() == []
    assert world.timeline(order) == ["CANDIDATE_ADMITTED:RECEIVED", "RISK_DECIDED:REJECTED", "DECISION_MADE:REJECTED"]  # fmt: skip


@pytest.mark.req("V3-10.01")
def test_risk_or_the_record_out_of_reach_means_no(world: World) -> None:
    world.h.to_risk.down = True
    no_risk = world.submit(type="MARKET")
    assert no_risk["state"] == "RISK_REJECTED" and no_risk["reason_codes"] == [
        "INCOMPLETE_EVIDENCE"
    ]
    world.h.to_risk.down = False
    world.h.to_passport.down = True
    no_record = world.submit(type="MARKET")
    assert no_record["state"] == "REJECTED" and no_record["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
    world.h.to_passport.down = False
    assert venue_orders(world) == [] and world.held() == []
    assert world.submit(type="MARKET")["state"] == "FILLED"


@pytest.mark.req("V3-10.02")
def test_a_limit_order_fills_in_parts_and_every_part_reaches_risk(world: World) -> None:
    world.h.depth = "4"
    order = world.submit(quantity="10")
    assert order["state"] == "PARTIALLY_FILLED" and order["filled_quantity"] == "4"
    assert order["remaining_quantity"] == "6"
    world.h.pump()
    assert world.get(order["order_id"])["filled_quantity"] == "8"
    assert world.position() == 8  # each fill is reported to risk as it is recorded
    world.h.pump()
    done = world.get(order["order_id"])
    assert done["state"] == "FILLED" and [f["quantity"] for f in done["fills"]] == ["4", "4", "2"]
    assert done["state_sequence"] == 4  # APPROVED, SUBMITTING, PARTIALLY_FILLED, FILLED
    world.h.pump()
    assert world.position() == 10 and world.held() == []
    kinds = [e.split(":")[0] for e in world.timeline(done)]
    assert kinds.count("FILL") == 3


@pytest.mark.req("V3-10.06")
def test_a_lost_answer_makes_the_order_unknown_and_it_is_never_sent_again(world: World) -> None:
    world.h.venue.fail_next_submit = "before"
    order = world.submit(type="MARKET")
    assert order["state"] == "UNKNOWN" and order["reason_codes"] == ["UNKNOWN_ORDER"]
    assert [r["status"] for r in world.held()] == ["LOCKED_UNKNOWN"]
    blocked = world.submit(type="MARKET")
    assert blocked["state"] == "RISK_REJECTED" and blocked["reason_codes"] == ["UNKNOWN_ORDER"]
    world.h.pump()  # the venue is asked; it never took the order
    settled = world.get(order["order_id"])
    assert settled["state"] == "REJECTED" and settled["fills"] == []
    assert venue_orders(world) == [] and world.held() == [] and world.position() == 0


@pytest.mark.req("V3-10.06")
def test_an_unknown_order_the_venue_did_take_is_picked_up_with_its_fill(world: World) -> None:
    world.h.venue.fail_next_submit = "after"
    order = world.submit(type="MARKET")
    assert order["state"] == "UNKNOWN" and order["fills"] == []
    world.h.pump()
    found = world.get(order["order_id"])
    assert found["state"] == "FILLED" and found["filled_quantity"] == "10"
    world.h.pump()
    assert len(venue_orders(world)) == 1 and world.position() == 10 and world.held() == []


@pytest.mark.req("V3-10.05")
def test_a_venue_report_delivered_twice_counts_once(world: World) -> None:
    order = world.submit(type="MARKET")
    seen = world.h.run(world.h.venue.query(world.account, order["intent"]["client_order_id"]))
    for _ in range(2):
        world.h.run(world.h.oms.apply(world.tenant, order["order_id"], seen))
    after = world.get(order["order_id"])
    assert len(after["fills"]) == 1 and after["state_sequence"] == order["state_sequence"]
    events = world.h.rows(world.tenant, "SELECT topic, envelope FROM outbox ORDER BY outbox_id")
    assert [e["topic"] for e in events].count("trade.fill/v1") == 1
    assert all(e["envelope"]["simulated"] is True for e in events)
    assert all(e["envelope"]["payload"]["simulated"] is True for e in events)
    states = [e["envelope"]["payload"]["state"] for e in events if e["topic"] == "order.state/v1"]
    assert states == ["CREATED", "APPROVED", "SUBMITTING", "FILLED"]


@pytest.mark.req("V3-13.09")
def test_a_cancel_ends_a_resting_order_and_gives_back_what_risk_held(world: World) -> None:
    order = world.submit(limit_price="99.00")
    assert order["state"] == "WORKING" and [r["status"] for r in world.held()] == ["WORKING"]
    canceled = world.act(order["order_id"], "cancel")
    assert canceled.status_code == 202 and canceled.json()["state"] == "CANCELED"
    assert world.act(order["order_id"], "cancel").json()["state"] == "CANCELED"
    world.h.pump()
    assert world.held() == [] and world.position() == 0
    assert world.timeline(order)[-2:] == ["ORDER_STATE:CANCEL_PENDING", "ORDER_STATE:CANCELED"]


@pytest.mark.req("V3-13.09", "V3-10.02")
def test_a_fill_that_beats_the_cancel_stands(world: World) -> None:
    order = world.submit(limit_price="99.00")
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    world.h.run(world.h.venue.advance())  # filled at the venue; the order manager has not heard
    answer = world.act(order["order_id"], "cancel").json()
    assert answer["state"] == "FILLED" and answer["filled_quantity"] == "10"
    world.h.pump()
    assert world.position() == 10 and world.held() == []


@pytest.mark.req("V3-13.10")
def test_a_replace_is_a_new_risk_checked_order_and_the_old_one_is_cancelled(world: World) -> None:
    old = world.submit(limit_price="99.00")
    answer = world.act(old["order_id"], "replace", limit_price="100.05", quantity="12")
    assert answer.status_code == 202, answer.text
    new = answer.json()
    assert new["order_id"] != old["order_id"] and new["state"] == "FILLED"
    assert new["intent"]["replaces_order_id"] == old["order_id"] and new["filled_quantity"] == "12"
    assert new["intent"]["decision_id"] != old["intent"]["decision_id"]
    assert world.get(old["order_id"])["state"] == "CANCELED"
    world.h.pump()
    assert world.position() == 12 and world.held() == []
    assert world.timeline(new)[:3] == ["CANDIDATE_ADMITTED:RECEIVED", "RISK_DECIDED:APPROVED", "DECISION_MADE:APPROVED"]  # fmt: skip


@pytest.mark.req("V3-13.10")
def test_a_replace_risk_would_refuse_leaves_the_order_as_it_was(world: World) -> None:
    old = world.submit(limit_price="99.00")
    refused = world.act(old["order_id"], "replace", quantity="1000000")
    assert refused.status_code == 422 and refused.json()["reason_codes"] == ["RISK_LIMIT"]
    assert world.get(old["order_id"])["state"] == "WORKING" and len(venue_orders(world)) == 1
    assert world.act(old["order_id"], "replace").status_code == 422


@pytest.mark.req("V3-13.10", "V3-10.02")
def test_a_replace_that_loses_to_a_fill_sends_nothing(world: World) -> None:
    old = world.submit(limit_price="99.00")
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    world.h.run(world.h.venue.advance())
    lost = world.act(old["order_id"], "replace", limit_price="98.00")
    assert lost.status_code == 409
    assert world.get(old["order_id"])["state"] == "FILLED"
    assert len(venue_orders(world)) == 1
    world.h.pump()
    assert world.position() == 10 and world.held() == []


@pytest.mark.req("V3-11.12")
def test_a_halt_refuses_new_orders_and_cancels_resting_ones(world: World) -> None:
    from aadhi_contracts import models

    resting = world.submit(limit_price="99.00")
    officer = world.h.user(world.tenant, models.Role.RISK_OFFICER, account=world.account)
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=officer | world.h.key(),
        json={"scope": "ACCOUNT", "scope_id": world.account, "reason": "test halt"},
    )  # fmt: skip
    assert halt.status_code in (200, 201), halt.text
    refused = world.submit(type="MARKET")
    assert refused["state"] == "RISK_REJECTED" and "HALTED" in refused["reason_codes"]
    # The price reaches the order before the next pass: the halt comes first.
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    world.h.pump()
    assert world.get(resting["order_id"])["state"] == "CANCELED"
    assert world.position() == 0
    world.h.pump()
    assert world.held() == []


@pytest.mark.req("V3-11.12", "V3-17.09")
def test_a_halt_seen_by_several_loops_at_once_cancels_each_order_once(world: World) -> None:
    """The halt watch, the worker's pass and a second process all find the halt while the
    venue is still busy with the first cancel. The order is cancelled once, what it reserved
    is given back once."""
    import asyncio

    from aadhi_contracts import models
    from aadhi_oms.orders import worker

    resting = world.submit(limit_price="99.00")
    officer = world.h.user(world.tenant, models.Role.RISK_OFFICER, account=world.account)
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=officer | world.h.key(),
        json={"scope": "ACCOUNT", "scope_id": world.account, "reason": "test halt"},
    )  # fmt: skip
    assert halt.status_code in (200, 201), halt.text
    cancel, asked = world.h.venue.cancel, []

    async def slow(order: models.Order) -> models.Order:
        asked.append(order.order_id)
        await asyncio.sleep(0.2)
        return await cancel(order)

    world.h.venue.cancel = slow  # type: ignore[method-assign]

    async def together() -> None:
        at_once = [worker.watch_halts(world.h.oms) for _ in range(3)]
        await asyncio.gather(*at_once, worker.pump(world.h.oms))

    world.h.run(together())
    world.h.pump()
    assert asked and set(asked) == {resting["order_id"]}
    assert world.get(resting["order_id"])["state"] == "CANCELED"
    assert world.held() == []
    done = world.h.rows(
        world.tenant,
        "SELECT kind, action, payload, last_error FROM follow_ups WHERE order_id = %s",
        resting["order_id"],
    )
    released = [f for f in done if (f["kind"], f["action"]) == ("RISK", "release")]
    ended = [f for f in done if f["payload"].get("state") == "CANCELED"]
    assert len(released) == len(ended) == 1, done
    assert all(f["last_error"] is None for f in done)


@pytest.mark.req("V3-10.02", "V3-10.06")
def test_what_the_venue_reported_is_applied_later_when_the_database_was_away(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The venue tells of a fill once. If it cannot be stored at that moment it is kept and
    stored on the next pass; the order is not left working with the fill unseen."""
    resting = world.submit(limit_price="99.00")
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    apply = world.h.oms.apply

    async def away(*_: object) -> None:
        raise ConnectionError("the database is away")

    monkeypatch.setattr(world.h.oms, "apply", away)
    world.h.pump()
    assert world.get(resting["order_id"])["state"] == "WORKING"
    monkeypatch.setattr(world.h.oms, "apply", apply)
    world.h.pump()
    done = world.get(resting["order_id"])
    assert done["state"] == "FILLED" and len(done["fills"]) == 1
    world.h.pump()
    assert world.position() == 10 and world.held() == []


@pytest.mark.req("V3-10.05")
def test_after_a_restart_resting_orders_work_on_and_a_send_in_flight_is_unknown(
    world: World,
) -> None:
    from aadhi_adapter_paper.venue import PaperVenue
    from aadhi_oms.orders import worker

    resting = world.submit(limit_price="99.00")
    in_flight = world.submit(limit_price="99.00")
    world.h.rows(world.tenant, "UPDATE orders SET state = 'SUBMITTING' WHERE order_id = %s RETURNING order_id", in_flight["order_id"])  # fmt: skip
    # A new process: the venue's memory is gone, the database is not.
    world.h.venue = world.h.oms.venue = PaperVenue(world.h._quote, clock=world.h.clock)
    world.h.run(worker.recover(world.h.oms))
    assert world.get(in_flight["order_id"])["state"] == "UNKNOWN"
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    world.h.pump()
    assert world.get(resting["order_id"])["state"] == "FILLED"
    assert world.get(in_flight["order_id"])["state"] == "REJECTED"
    world.h.pump()
    assert world.position() == 10 and world.held() == []


@pytest.mark.req("V3-13.08")
def test_a_preview_estimates_cost_and_keeps_nothing(world: World) -> None:
    body = world.h.request(world.account, world.instrument, type="MARKET", quantity="10")
    preview = world.h.client.post(
        "/v1/orders/preview", headers=world.trader, json=body
    )  # no key needed
    assert preview.status_code == 200, preview.text
    seen = preview.json()
    assert (
        seen["would_be_accepted"] is True and seen["simulated"] is True and seen["mode"] == "PAPER"
    )
    assert seen["estimated_notional"]["currency"] == "INR"
    assert seen["estimated_costs"]["fee_schedule_version"] == "paper-v1"
    big = world.h.client.post("/v1/orders/preview", headers=world.trader | world.h.key(), json=body | {"quantity": "1000000"}).json()  # fmt: skip
    assert big["would_be_accepted"] is False and big["reason_codes"] == ["RISK_LIMIT"]
    assert world.h.rows(world.tenant, "SELECT order_id FROM orders") == [] and world.held() == []


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_the_preview_of_a_contract_shows_the_most_it_can_lose(world: World) -> None:
    """Shown also when the order itself would be refused: here nothing is known of the days of
    what the future is a contract on (ADR 0076)."""
    market = world.h.market
    future = market.add(bid="309.95", ask="310.05", lot_size="500")
    market.instruments[future] = market.instruments[future].model_copy(
        update={
            "asset_class": models.AssetClass.FUTURE,
            "underlying_instrument_id": world.instrument,
            "expiry": world.h.clock() + timedelta(days=20),
        }
    )

    def preview(instrument: str, quantity: str, price: str) -> dict[str, Any]:
        body = world.h.request(world.account, instrument, type="LIMIT", limit_price=price, quantity=quantity)  # fmt: skip
        answer = world.h.client.post("/v1/orders/preview", headers=world.trader, json=body)
        assert answer.status_code == 200, answer.text
        seen: dict[str, Any] = answer.json()
        return seen

    seen = preview(future, "500", "310.00")
    assert seen["would_be_accepted"] is False and "STALE_DATA" in seen["reason_codes"]
    assert seen["contract"]["largest_loss"] == {"amount": "155000.00", "currency": "INR"}
    assert seen["contract"]["margin"] == {"amount": "18600.00", "currency": "INR"}
    assert seen["contract"]["basis"] == "ASSUMED" and seen["contract"]["simulated"] is True
    assert preview(world.instrument, "1", "100.00")["contract"] is None


@pytest.mark.req("V3-13.09")
def test_orders_are_seen_only_by_their_tenant_and_by_those_with_the_account(world: World) -> None:
    from aadhi_contracts import models
    from aadhi_sdk.ids import new_id

    order = world.submit(type="MARKET")
    stranger = world.h.user(new_id("tenant"), account=world.account)
    colleague = world.h.user(world.tenant, account=new_id("account"))
    officer = world.h.user(world.tenant, models.Role.COMPLIANCE_OFFICER)
    path = f"/v1/orders/{order['order_id']}"
    assert world.h.client.get(path, headers=stranger).status_code == 404
    assert world.h.client.get(path, headers=colleague).status_code == 404
    assert world.h.client.get(path, headers=officer).status_code == 200
    assert world.h.client.get("/v1/orders", headers=stranger).json()["items"] == []
    assert world.h.client.get("/v1/orders", headers=colleague).json()["items"] == []
    assert [o["order_id"] for o in world.h.client.get("/v1/orders", headers=world.trader).json()["items"]] == [order["order_id"]]  # fmt: skip
    body = world.h.request(world.account, world.instrument)
    assert world.h.client.post("/v1/orders", headers=colleague | world.h.key(), json=body).status_code == 403  # fmt: skip
    assert world.h.client.post("/v1/orders", headers=officer | world.h.key(), json=body).status_code == 403  # fmt: skip
    assert (
        world.h.client.post(f"{path}/cancel", headers=stranger | world.h.key()).status_code == 404
    )
    listed = world.h.client.get("/v1/orders", headers=world.trader, params={"state": "FILLED", "limit": 1}).json()  # fmt: skip
    assert len(listed["items"]) == 1 and listed["next_cursor"] is None


@pytest.mark.req("V3-10.01")
def test_an_order_never_sent_expires_and_frees_its_reservation(world: World) -> None:
    order = world.submit(limit_price="99.00")
    world.h.rows(world.tenant, "UPDATE orders SET state = 'APPROVED' WHERE order_id = %s RETURNING order_id", order["order_id"])  # fmt: skip
    world.h.clock.advance(minutes=2)
    world.h.pump()
    assert world.get(order["order_id"])["state"] == "EXPIRED"


@pytest.mark.req("V3-11.12", "V3-10.06")
def test_an_outage_of_prices_or_the_venue_never_stops_halts_or_what_risk_must_know(world: World) -> None:  # fmt: skip
    from aadhi_contracts import models

    resting = world.submit(limit_price="99.00")
    world.h.market.down = True  # the data service cannot be reached

    officer = world.h.user(world.tenant, models.Role.RISK_OFFICER, account=world.account)
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=officer | world.h.key(),
        json={"scope": "ACCOUNT", "scope_id": world.account, "reason": "outage"},
    )  # fmt: skip
    assert halt.status_code in (200, 201), halt.text
    world.h.pump()
    assert world.get(resting["order_id"])["state"] == "CANCELED"  # halted although prices are gone
    world.h.pump()
    assert world.held() == []


@pytest.mark.req("V3-10.06")
def test_risk_learns_of_an_unknown_order_at_once_even_if_the_venue_stays_silent(
    world: World,
) -> None:
    world.h.venue.fail_next_submit = "before"
    lost = world.submit(type="MARKET")
    assert lost["state"] == "UNKNOWN"
    assert [r["status"] for r in world.held()] == ["LOCKED_UNKNOWN"]  # without waiting for a pass
    real_query = world.h.venue.query

    async def silent(account_id: str, client_order_id: str) -> None:
        raise ConnectionError("the venue is not answering")

    world.h.venue.query = silent  # type: ignore[method-assign]
    world.h.pump()
    assert world.get(lost["order_id"])["state"] == "UNKNOWN"
    refused = world.submit(type="MARKET")
    assert refused["state"] == "RISK_REJECTED" and refused["reason_codes"] == ["UNKNOWN_ORDER"]
    world.h.venue.query = real_query  # type: ignore[method-assign]
    world.h.pump()
    assert world.get(lost["order_id"])["state"] == "REJECTED"
    world.h.pump()
    assert world.held() == []


@pytest.mark.req("V3-10.01", "V3-11.02")
def test_an_automated_order_names_its_bot_and_mandate_and_needs_a_valid_one(world: World) -> None:
    from datetime import timedelta

    from aadhi_contracts import models
    from aadhi_oms.orders.core import Origin
    from aadhi_sdk.ids import new_id

    strategy, bot = new_id("strategy_version"), new_id("bot")
    admin = world.h.user(world.tenant, models.Role.TENANT_ADMIN, account=world.account)
    officer = world.h.user(world.tenant, models.Role.RISK_OFFICER, account=world.account)
    terms = {
        "account_id": world.account, "strategy_version_ids": [strategy],
        "instrument_ids": [world.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": "50000", "currency": "INR"},
        "max_loss": {"amount": "5000", "currency": "INR"},
        "time_windows": ["Mon-Sun 00:00-23:59 Asia/Kolkata"],
        "expires_at": (world.h.clock() + timedelta(days=30)).isoformat(),
    }  # fmt: skip
    proposed = world.h.risk_client.post("/v1/mandates", headers=admin | world.h.key(), json=terms)
    assert proposed.status_code == 201, proposed.text
    mandate = proposed.json()["mandate_id"]

    def place(origin: Origin) -> dict[str, Any]:
        request = models.OrderRequest.model_validate(world.h.request(world.account, world.instrument, type="MARKET"))  # fmt: skip
        row, created = world.h.run(world.h.oms.create(world.tenant, request, origin=origin))
        assert created
        world.h.run(world.h.oms.process(world.tenant, row["order_id"], manual=True))
        return world.get(row["order_id"])

    origin = Origin("BOT", bot, strategy, mandate)
    early = place(origin)  # the mandate is proposed, not approved
    assert early["state"] == "RISK_REJECTED" and early["reason_codes"] == ["INELIGIBLE"]
    approved = world.h.risk_client.post(f"/v1/mandates/{mandate}/approve", headers=officer | world.h.key())  # fmt: skip
    assert approved.status_code == 200, approved.text
    order = place(origin)
    assert order["state"] == "FILLED"
    assert (order["intent"]["source"], order["intent"]["bot_id"]) == ("BOT", bot)
    assert (order["intent"]["strategy_version_id"], order["intent"]["mandate_id"]) == (
        strategy,
        mandate,
    )
    other = place(Origin("BOT", bot, new_id("strategy_version"), mandate))  # not what was mandated
    unknown = place(Origin("REBALANCE", bot, strategy, new_id("mandate")))
    assert other["state"] == unknown["state"] == "RISK_REJECTED"
    with pytest.raises(ValueError):
        Origin("MANUAL", bot, strategy, mandate)
    with pytest.raises(ValueError):
        Origin("BOT", bot, strategy, "")

    # The public order API cannot claim an origin: the fields are not part of a request.
    body = world.h.request(world.account, world.instrument, type="MARKET")
    for claim in ({"bot_id": bot}, {"mandate_id": mandate}, {"source": "BOT"}, {"strategy_version_id": strategy}):  # fmt: skip
        refused = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=body | claim)  # fmt: skip
        assert refused.status_code in (400, 422), refused.text
    plain = world.submit(type="MARKET")
    assert plain["intent"]["source"] == "MANUAL" and plain["intent"].get("bot_id") is None

    # The orders list can be narrowed to one bot, which is what the Bots screens show.
    listed = world.h.client.get(f"/v1/orders?bot_id={bot}", headers=world.trader)
    assert listed.status_code == 200, listed.text
    of_bot = {item["order_id"] for item in listed.json()["items"]}
    assert order["order_id"] in of_bot and early["order_id"] in of_bot
    assert plain["order_id"] not in of_bot
    none = world.h.client.get(f"/v1/orders?bot_id={new_id('bot')}", headers=world.trader)
    assert none.status_code == 200 and none.json()["items"] == []


@pytest.mark.req("V3-06.10", "V3-11.07")
def test_at_a_loss_limit_resting_orders_that_add_exposure_are_cancelled_and_the_way_out_stays(
    world: World,
) -> None:
    """Prices move an account to its daily loss limit while orders approved earlier rest at
    the venue. Nobody sends anything. The next pass cancels the order that would buy more
    and leaves the order that sells what is held. Nothing is halted."""
    bought = world.submit(type="MARKET")
    assert bought["state"] == "FILLED"
    world.h.pump()
    assert world.position() == 10
    more = world.submit(limit_price="99.00")
    way_out = world.submit(side="SELL", quantity="4", limit_price="101.00")
    assert {more["state"], way_out["state"]} == {"WORKING"}
    world.h.pump()
    assert world.get(more["order_id"])["state"] == "WORKING", "no limit is reached yet"

    world.h.risk.portfolio.set(world.account, "900000")
    world.h.pump()
    world.h.pump()
    assert world.get(more["order_id"])["state"] == "CANCELED"
    assert world.get(way_out["order_id"])["state"] == "WORKING"
    refused = world.submit(type="MARKET")
    assert refused["state"] == "RISK_REJECTED" and "RISK_LIMIT" in refused["reason_codes"]
    assert "HALTED" not in refused["reason_codes"]
    closing = world.submit(side="SELL", quantity="6", type="MARKET")
    assert closing["state"] == "FILLED", "getting out is still possible"


@pytest.mark.req("V3-11.07", "V3-10.02")
def test_the_fall_that_reaches_a_loss_limit_fills_what_it_went_through_first(world: World) -> None:
    """A real venue would have filled the purchase as the price went through it. The
    simulation does the same and does not take it back; the next purchase is cancelled."""
    assert world.submit(type="MARKET")["state"] == "FILLED"
    reached = world.submit(limit_price="99.00")
    below = world.submit(limit_price="98.00")
    world.h.risk.portfolio.set(world.account, "900000")
    world.h.market.set_price(world.instrument, "98.90", "98.95")
    world.h.pump()
    assert world.get(reached["order_id"])["state"] == "FILLED"
    assert world.get(below["order_id"])["state"] == "CANCELED"
    world.h.pump()
    assert world.position() == 20 and world.held() == []


@pytest.mark.req("V3-11.07", "V3-10.02")
def test_what_was_just_bought_can_be_sold_at_once_while_the_account_is_paused(world: World) -> None:
    """The account reaches its loss limit right after a purchase, before the worker has told
    risk of the fill. Risk is told before it is asked, so the sale passes, and only as much
    as was bought."""
    assert world.submit(type="MARKET")["state"] == "FILLED"
    world.h.risk.portfolio.set(world.account, "900000")
    assert world.position() == 0, "risk has not heard of it yet"
    assert world.submit(side="SELL", quantity="11", type="MARKET")["state"] == "RISK_REJECTED"
    assert world.position() == 10
    assert world.submit(type="MARKET")["state"] == "RISK_REJECTED"
    assert world.submit(side="SELL", quantity="10", type="MARKET")["state"] == "FILLED"


@pytest.mark.req("V3-11.09", "V3-10.02")
@pytest.mark.parametrize("outage", [False, True], ids=["just filled", "risk cannot be told"])
def test_the_way_out_stays_while_risk_has_not_heard_of_the_purchase(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outage: bool,
) -> None:
    """The connector is suspended before risk has heard of a fill, as after every purchase, or
    for longer because it cannot be told. Risk would take the sale of what was bought for one
    that opens a short. The sale stays, and the order that would buy more is cancelled before
    the falling price can fill it. Once risk knows of the fill, the sale still stays."""
    risk = world.h.oms.risk
    assert risk is not None
    real = risk.reservation

    async def not_told(tenant: str, reservation: str, action: str, *more: Any) -> Any:
        if action == "release":
            raise Unavailable("risk")
        return await real(tenant, reservation, action, *more)

    # The sale rests before the purchase, so nothing has told risk of the fill since.
    way_out = world.submit(side="SELL", limit_price="101.00")
    assert world.submit(type="MARKET")["state"] == "FILLED"
    more = world.submit(limit_price="99.00")
    assert {way_out["state"], more["state"]} == {"WORKING"} and world.position() == 0
    if outage:
        monkeypatch.setattr(risk, "reservation", not_told)
    monkeypatch.setenv("AADHI_DATABASE_URL", world.h.risk.database.service_dsn("risk"))
    who = ("--connector", "SIM", "--reason", "test", "--by", "test")
    assert cli.main(["permits", "suspend", *who]) == 0
    try:
        world.h.market.set_price(world.instrument, "98.90", "98.95")
        world.h.pump()
        assert world.get(more["order_id"])["state"] == "CANCELED"
        assert world.get(way_out["order_id"])["state"] == "WORKING"
        assert world.position() == (0 if outage else 10)
        monkeypatch.setattr(risk, "reservation", real)
        world.h.pump()
        world.h.pump()
        assert world.position() == 10
        assert world.get(way_out["order_id"])["state"] == "WORKING"
    finally:
        capsys.readouterr()
        with psycopg.connect(world.h.risk.database.admin_dsn) as conn:
            conn.execute("DELETE FROM risk.permits WHERE decided_by = 'test'")


@pytest.mark.req("V3-11.12")
def test_an_old_halt_is_still_enforced_behind_any_number_of_later_ones(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order manager reads every page of active halts. A stop on the workspace that is
    older than many halts made and lifted since still cancels a resting order."""
    from aadhi_contracts import models
    from aadhi_oms.orders import ports

    monkeypatch.setattr(ports, "_HALT_PAGE", 1)
    officer = world.h.user(world.tenant, models.Role.RISK_OFFICER, account=world.account)
    ok = {"approval_note": "Checked.", "reconciliation_confirmed": True}

    def halt(scope: str, scope_id: str | None) -> dict[str, object]:
        made = world.h.risk_client.post(
            "/v1/risk/halts", headers=officer | world.h.key(),
            json={"scope": scope, "scope_id": scope_id, "reason": "test halt", "cancel_open_orders": scope != "STRATEGY"},
        )  # fmt: skip
        assert made.status_code in (200, 201), made.text
        body: dict[str, object] = made.json()
        return body

    resting = world.submit(limit_price="99.00")
    from aadhi_sdk.ids import new_id

    # Two active halts that cancel nothing here, then the one that covers the order, oldest.
    old = halt("ACCOUNT", world.account)
    world.h.rows(world.tenant, "UPDATE orders SET cancel_requested = false WHERE order_id = %s RETURNING order_id", resting["order_id"])  # fmt: skip
    for _ in range(3):
        later = halt("BOT", new_id("bot"))
        lifted = world.h.risk_client.post(
            f"/v1/risk/halts/{later['halt_id']}/resume", headers=officer | world.h.key(), json=ok
        )
        assert lifted.status_code == 200, lifted.text
    for _ in range(2):
        halt("BOT", new_id("bot"))

    found = world.h.run(world.h.oms.risk.active_halts(world.tenant))
    assert len(found) == 3 and old["halt_id"] in {h.halt_id for h in found}
    world.h.pump()
    world.h.pump()
    assert world.get(resting["order_id"])["state"] == "CANCELED"


@pytest.mark.req("V3-13.10")
def test_a_replace_that_was_not_sent_can_be_asked_for_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The venue does not confirm the cancel, so the new terms are not sent. The person asks
    for the same terms again and gets an order, not the attempt that came to nothing."""
    old = world.submit(limit_price="99.00")

    async def no_answer(order: models.Order) -> models.Order:
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(world.h.venue, "cancel", no_answer)
        for _ in range(2):
            assert world.act(old["order_id"], "replace", limit_price="98.00").status_code == 409
            assert world.get(old["order_id"])["state"] == "WORKING"
    again = world.act(old["order_id"], "replace", limit_price="98.00")
    assert again.status_code == 202 and again.json()["state"] == "WORKING", again.text
    assert again.json()["intent"]["replaces_order_id"] == old["order_id"]
    assert world.get(old["order_id"])["state"] == "CANCELED" and len(venue_orders(world)) == 2


@pytest.mark.req("V3-13.10")
@pytest.mark.parametrize("when", ["before the venue is asked", "while the venue is asked"])
def test_new_terms_are_not_sent_for_an_order_somebody_cancelled_meanwhile(
    world: World, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    old = world.submit(limit_price="99.00")
    create, cancel, oms = core.Oms.create, world.h.venue.cancel, world.h.oms

    async def cancelled_first(self: core.Oms, *args: Any, **kwargs: Any) -> Any:
        await self.cancel(world.tenant, old["order_id"])
        return await create(self, *args, **kwargs)

    async def cancelled_too(order: models.Order) -> models.Order:
        monkeypatch.setattr(world.h.venue, "cancel", cancel)
        await oms.cancel(world.tenant, order.order_id)
        return await cancel(order)

    if when.startswith("before"):
        monkeypatch.setattr(core.Oms, "create", cancelled_first)
    else:
        monkeypatch.setattr(world.h.venue, "cancel", cancelled_too)
    assert world.act(old["order_id"], "replace", limit_price="98.00").status_code == 409
    world.h.pump()
    assert world.get(old["order_id"])["state"] == "CANCELED"
    assert len(venue_orders(world)) == 1, "only the cancelled order ever reached the venue"


@pytest.mark.req("V3-13.10", "V3-05.08")
def test_a_replace_cut_off_by_a_stopped_process_can_be_asked_for_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process stops with the new order stored and the old one untouched. The new one
    runs out, the old one goes on, and the same terms asked again are a new order."""
    old = world.submit(limit_price="99.00", time_in_force="GTC")  # a day order ends at midnight

    async def stops(self: core.Oms, *args: Any) -> Any:
        raise RuntimeError("the process stopped")

    with monkeypatch.context() as patch:
        patch.setattr(core.Oms, "cancel_for_replace", stops)
        assert world.act(old["order_id"], "replace", limit_price="98.00").status_code == 500
    world.h.clock.advance(minutes=2)
    world.h.pump()
    world.h.pump()
    assert world.get(old["order_id"])["state"] == "WORKING"
    again = world.act(old["order_id"], "replace", limit_price="98.00")
    assert again.status_code == 202 and again.json()["state"] == "WORKING", again.text
    assert world.get(old["order_id"])["state"] == "CANCELED"


@pytest.mark.req("V3-13.10")
@pytest.mark.parametrize("name", ["b" * 8, "b" * 36, "b" * 64])
def test_a_price_can_be_moved_back_and_forth(world: World, name: str) -> None:
    order = world.submit(limit_price="99.00", client_order_id=name)
    names = {name}
    for turn in range(8):
        answer = world.act(order["order_id"], "replace", limit_price=["98.00", "99.00"][turn % 2])
        assert answer.status_code == 202 and answer.json()["state"] == "WORKING", answer.text
        order = answer.json()
        names.add(order["intent"]["client_order_id"])
    assert len(names) == 9
