"""AT-06.07 and AT-06.08: the order manager sends nothing the risk service has not approved.

The real order manager, risk service and Passport run together on PostgreSQL with the
simulated venue. The risk service is a separate application with its own identity; the order
manager reaches it only over its API with its own service token.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_oms.testing import OmsHarness, migrated_database
from aadhi_risk.triggers import Day
from aadhi_sdk import testing


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    return migrated_database()


@pytest.fixture
def harness(database: testing.TestDatabase) -> Iterator[OmsHarness]:
    h = OmsHarness(database)
    yield h
    h.to_risk.down = h.to_passport.down = False
    h.pump()
    h.close()


def submit(h: OmsHarness, tenant: str, account: str, instrument: str, **fields: Any) -> dict[str, Any]:  # fmt: skip
    response = h.client.post(
        "/v1/orders", headers=h.user(tenant, account=account) | h.key(),
        json=h.request(account, instrument, **fields),
    )  # fmt: skip
    assert response.status_code == 202, response.text
    order: dict[str, Any] = response.json()
    return order


def taken_by_venue(h: OmsHarness, account: str) -> int:
    return sum(1 for (acct, _) in h.venue._books if acct == account)


@pytest.mark.scenario("AT-06.07")
@pytest.mark.req("V3-10.01", "V3-11.01")
def test_when_risk_cannot_answer_the_order_is_refused(harness: OmsHarness) -> None:
    tenant, account, instrument = harness.open()
    harness.to_risk.down = True  # the risk service cannot be reached
    unreachable = submit(harness, tenant, account, instrument, type="MARKET")
    harness.to_risk.down = False
    harness.market.down = True  # risk is up but cannot get what it needs to decide
    blind = submit(harness, tenant, account, instrument, type="MARKET")
    harness.market.down = False
    harness.to_passport.down = True  # risk decides but its decision cannot be signed
    unsigned = submit(harness, tenant, account, instrument, type="MARKET")
    harness.to_passport.down = False
    harness.risk.portfolio.values.pop(account)  # risk does not know what the account is worth
    unvalued = submit(harness, tenant, account, instrument, type="MARKET")
    for order in (unreachable, blind, unsigned, unvalued):
        assert order["state"] in ("RISK_REJECTED", "REJECTED") and order["fills"] == []
    assert taken_by_venue(harness, account) == 0


@pytest.mark.scenario("AT-06.08")
@pytest.mark.req("V3-10.01")
def test_nothing_reaches_the_venue_without_a_decision_from_the_separate_risk_service(harness: OmsHarness) -> None:  # fmt: skip
    tenant, account, instrument = harness.open(max_order_notional="5000")
    seen_by_risk: list[str] = []
    real = harness.oms.risk.reserve  # type: ignore[union-attr]

    async def watching(intent: models.OrderIntent, key: str) -> models.RiskDecision:
        decision = await real(intent, key)
        seen_by_risk.append(intent.intent_hash)
        return decision

    harness.oms.risk.reserve = watching  # type: ignore[union-attr,method-assign]
    orders = [
        submit(harness, tenant, account, instrument, type="MARKET", quantity="10"),
        submit(
            harness, tenant, account, instrument, type="MARKET", quantity="100"
        ),  # over the limit
        submit(harness, tenant, account, instrument, limit_price="99.00", quantity="10"),
    ]
    assert [o["state"] for o in orders] == ["FILLED", "RISK_REJECTED", "WORKING"]
    assert seen_by_risk == [
        o["intent"]["intent_hash"] for o in orders
    ]  # every intent was put to risk

    # Each order the venue took has an approval in the risk service's own tables, made for
    # exactly that intent, and a signed approval in the record before any order event.
    with psycopg.connect(harness.risk.database.admin_dsn, row_factory=psycopg.rows.dict_row) as conn:  # fmt: skip
        decisions = {
            row["intent_hash"]: row
            for row in conn.execute(
                "SELECT * FROM risk.risk_decisions WHERE account_id = %s", [account]
            )
        }
    at_venue = {book.order.intent.intent_hash for (acct, _), book in harness.venue._books.items() if acct == account}  # fmt: skip
    assert at_venue == {orders[0]["intent"]["intent_hash"], orders[2]["intent"]["intent_hash"]}
    for order in orders:
        decision = decisions[order["intent"]["intent_hash"]]
        assert decision["risk_decision_id"] == order["risk_decision_id"]
        assert (decision["outcome"] == "APPROVED") == (order["intent"]["intent_hash"] in at_venue)
        harness.pump()
        kinds = [kind for kind, _ in harness.timeline(tenant, order["intent"]["decision_id"])]
        if "ORDER_STATE" in kinds:
            assert kinds.index("DECISION_MADE") < kinds.index("ORDER_STATE")
            assert kinds.index("RISK_DECIDED") < kinds.index("DECISION_MADE")

    # The risk service has its own identity: it takes decisions only from the order
    # manager's service token, and the Passport takes approvals only from risk's.
    intent = orders[0]["intent"]
    as_trader = harness.risk_client.post("/internal/v1/risk/reservations", headers=harness.user(tenant, account=account) | harness.key(), json=intent)  # fmt: skip
    as_research = harness.risk_client.post("/internal/v1/risk/reservations", headers=harness.risk.service(tenant, "research") | harness.key(), json=intent)  # fmt: skip
    assert as_trader.status_code == as_research.status_code == 403
    forged = harness.passport.post(
        "/internal/v1/passport/events", headers=harness.risk.service(tenant, "oms") | harness.key(),
        json={
            "decision_id": orders[1]["intent"]["decision_id"], "event_type": "DECISION_MADE",
            "event_time": orders[1]["created_at"],
            "payload": {"decision_code": "APPROVED", "reason_codes": ["OK"]},
        },
    )  # fmt: skip
    assert forged.status_code == 403


def stored(h: OmsHarness, tenant: str, account: str, order_id: str) -> dict[str, Any]:
    response = h.client.get(f"/v1/orders/{order_id}", headers=h.user(tenant, account=account))
    assert response.status_code == 200, response.text
    seen: dict[str, Any] = response.json()
    return seen


@pytest.mark.scenario("AT-06.13")
@pytest.mark.req("V3-06.10", "V3-11.07")
def test_a_loss_limit_reached_between_orders_cancels_what_adds_exposure_and_is_told_once(
    harness: OmsHarness, database: testing.TestDatabase
) -> None:
    """Prices alone take an account to its daily loss limit while two orders approved
    earlier rest at the venue. Nobody sends an order. The order that would buy more is
    cancelled, the order that sells what is held stays, the breach is published once however
    often risk looks, nothing is halted, and getting out is still possible."""
    h = harness
    tenant, account, instrument = h.open()
    assert submit(h, tenant, account, instrument, type="MARKET")["state"] == "FILLED"
    h.pump()
    more = submit(h, tenant, account, instrument, type="LIMIT", limit_price="99.00")
    way_out = submit(h, tenant, account, instrument, side="SELL", quantity="4", type="LIMIT", limit_price="101.00")  # fmt: skip
    assert {more["state"], way_out["state"]} == {"WORKING"}

    h.risk.portfolio.set(account, "900000")
    for _ in range(4):
        h.pump()
    assert stored(h, tenant, account, more["order_id"])["state"] == "CANCELED"
    assert stored(h, tenant, account, way_out["order_id"])["state"] == "WORKING"
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        told = conn.execute(
            "SELECT envelope->'payload'->>'state', envelope->'payload'->>'limit' FROM risk.outbox "
            "WHERE tenant_id = %s AND topic = 'risk.limit/v1' ORDER BY outbox_id",
            [tenant],
        ).fetchall()
        [(halts,)] = conn.execute(
            "SELECT count(*) FROM risk.halts WHERE tenant_id = %s", [tenant]
        ).fetchall()
    assert told == [("REACHED", "MAX_DAILY_LOSS")] and halts == 0

    refused = submit(h, tenant, account, instrument, type="MARKET")
    assert refused["state"] == "RISK_REJECTED" and refused["reason_codes"] == ["RISK_LIMIT"]
    closing = submit(h, tenant, account, instrument, side="SELL", quantity="6", type="MARKET")
    assert closing["state"] == "FILLED" and closing["simulated"] is True


@pytest.mark.scenario("AT-06.19")
@pytest.mark.req("V3-11.07", "V3-09.25")
def test_losses_in_a_row_and_a_jump_stop_new_exposure_and_end_by_themselves(
    harness: OmsHarness,
) -> None:
    """Five purchases sold at a loss. The sixth is refused, while the account loses far less
    than its money limits allow. A day later it goes on with nobody acting. Then the price
    falls eight percent in a market that moves two: the resting purchase is cancelled, a new
    one is refused, and what is held can be sold."""
    h = harness
    tenant, account, instrument = h.open()
    for _ in range(5):
        assert submit(h, tenant, account, instrument, type="MARKET")["state"] == "FILLED"
        h.risk.market.set_price(instrument, "98.95", "99.05")
        assert submit(h, tenant, account, instrument, side="SELL", type="MARKET")["state"] == "FILLED"  # fmt: skip
        h.risk.market.set_price(instrument, "99.95", "100.05")
        h.pump()
    refused = submit(h, tenant, account, instrument, type="MARKET")
    assert refused["state"] == "RISK_REJECTED" and refused["reason_codes"] == ["RISK_LIMIT"]

    h.clock.advance(hours=24, minutes=1)
    assert submit(h, tenant, account, instrument, type="MARKET")["state"] == "FILLED"
    h.pump()

    day = {"high": Decimal("101"), "low": Decimal("99"), "close": Decimal("100")}
    h.risk.market.history[instrument] = [Day(**day) for _ in range(21)]
    resting = submit(h, tenant, account, instrument, type="LIMIT", limit_price="90.00")
    way_out = submit(h, tenant, account, instrument, side="SELL", quantity="4", type="LIMIT", limit_price="104.00")  # fmt: skip
    assert {resting["state"], way_out["state"]} == {"WORKING"}
    h.risk.market.set_price(instrument, "91.95", "92.05")
    for _ in range(3):
        h.pump()
    assert stored(h, tenant, account, resting["order_id"])["state"] == "CANCELED"
    assert stored(h, tenant, account, way_out["order_id"])["state"] == "WORKING"
    assert submit(h, tenant, account, instrument, type="MARKET")["state"] == "RISK_REJECTED"
    closing = submit(h, tenant, account, instrument, side="SELL", quantity="6", type="MARKET")
    assert closing["state"] == "FILLED" and closing["simulated"] is True
