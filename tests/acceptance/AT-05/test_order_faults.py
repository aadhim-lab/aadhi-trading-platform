"""AT-05: orders stay correct when requests repeat, answers are lost and events race.

Every scenario runs the real order manager, the real risk service and the real Passport on
PostgreSQL, with the simulated venue. No order leaves the process.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_oms.testing import OmsHarness, migrated_database
from aadhi_sdk import testing
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    return migrated_database()


class Desk:
    def __init__(self, harness: OmsHarness) -> None:
        self.h = harness
        self.tenant, self.account, self.instrument = harness.open()
        self.trader = harness.user(self.tenant, account=self.account)

    def submit(self, body: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
        response = self.h.client.post(
            "/v1/orders", headers=self.trader | self.h.key(),
            json=body or self.h.request(self.account, self.instrument, **fields),
        )  # fmt: skip
        assert response.status_code == 202, response.text
        order: dict[str, Any] = response.json()
        return order

    def get(self, order: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = self.h.client.get(f"/v1/orders/{order['order_id']}", headers=self.trader).json()  # fmt: skip
        return found

    def post(self, order: dict[str, Any], action: str, **body: Any) -> Any:
        return self.h.client.post(
            f"/v1/orders/{order['order_id']}/{action}", headers=self.trader | self.h.key(),
            json=body or None,
        )  # fmt: skip

    def at_venue(self) -> int:
        """How many distinct orders of this account the venue has ever taken."""
        return sum(1 for (account, _) in self.h.venue._books if account == self.account)

    def risk_view(self) -> tuple[Decimal, int]:
        """(position, live reservations) as the risk service's own tables have them."""
        with psycopg.connect(self.h.risk.database.admin_dsn) as conn:
            position = conn.execute(
                "SELECT coalesce(sum(quantity), 0) FROM risk.positions WHERE account_id = %s",
                [self.account],
            ).fetchone()
            live = conn.execute(
                "SELECT count(*) FROM risk.reservations WHERE account_id = %s "
                "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')", [self.account],
            ).fetchone()  # fmt: skip
        assert position is not None and live is not None
        return Decimal(position[0]), int(live[0])

    def settle(self) -> None:
        for _ in range(4):
            self.h.pump()


@pytest.fixture
def desk(database: testing.TestDatabase) -> Iterator[Desk]:
    harness = OmsHarness(database)
    yield Desk(harness)
    harness.to_risk.down = harness.to_passport.down = False
    harness.pump()
    harness.close()


@pytest.mark.scenario("AT-05.01")
@pytest.mark.req("V3-10.05", "V3-10.01")
def test_a_repeated_request_creates_one_order(desk: Desk) -> None:
    body = desk.h.request(desk.account, desk.instrument, type="MARKET")
    key = desk.h.key()
    answers = [desk.h.client.post("/v1/orders", headers=desk.trader | key, json=body) for _ in range(3)]  # fmt: skip
    answers.append(desk.h.client.post("/v1/orders", headers=desk.trader | desk.h.key(), json=body))
    assert {a.status_code for a in answers} == {202}
    assert len({a.json()["order_id"] for a in answers}) == 1
    desk.settle()
    assert desk.at_venue() == 1 and desk.risk_view() == (Decimal(10), 0)
    assert len(desk.h.rows(desk.tenant, "SELECT 1 AS one FROM orders")) == 1


@pytest.mark.scenario("AT-05.02")
@pytest.mark.req("V3-10.05")
def test_a_venue_event_delivered_twice_is_applied_once(desk: Desk) -> None:
    desk.h.depth = "4"
    order = desk.submit(quantity="10")
    seen = desk.h.run(desk.h.venue.query(desk.account, order["intent"]["client_order_id"]))
    for _ in range(3):
        desk.h.run(desk.h.oms.apply(desk.tenant, order["order_id"], seen))
    assert desk.get(order)["filled_quantity"] == "4" and len(desk.get(order)["fills"]) == 1
    desk.settle()
    done = desk.get(order)
    assert done["state"] == "FILLED" and len(done["fills"]) == 3
    fills = desk.h.rows(desk.tenant, "SELECT envelope FROM outbox WHERE topic = 'trade.fill/v1'")
    assert len(fills) == 3 and len({f["envelope"]["payload"]["venue_execution_id"] for f in fills}) == 3  # fmt: skip
    assert desk.risk_view() == (Decimal(10), 0)


@pytest.mark.scenario("AT-05.03")
@pytest.mark.req("V3-09.20", "V3-10.06")
def test_a_venue_timeout_is_unknown_then_reconciled_never_resent(desk: Desk) -> None:
    desk.h.venue.fail_next_submit = "before"
    order = desk.submit(type="MARKET")
    assert order["state"] == "UNKNOWN"
    assert desk.at_venue() == 0  # and nothing was sent a second time
    assert desk.risk_view()[1] == 1  # the reservation is still held
    desk.settle()
    assert desk.get(order)["state"] == "REJECTED" and desk.get(order)["reason_codes"] == ["UNKNOWN_ORDER"]  # fmt: skip
    assert desk.at_venue() == 0 and desk.risk_view() == (Decimal(0), 0)


@pytest.mark.scenario("AT-05.04")
@pytest.mark.req("V3-10.06")
def test_a_late_fill_after_a_timeout_or_a_cancel_request_is_applied(desk: Desk) -> None:
    desk.h.venue.fail_next_submit = "after"  # the venue filled it; the answer was lost
    lost = desk.submit(type="MARKET", quantity="10")
    assert lost["state"] == "UNKNOWN" and lost["fills"] == []
    desk.h.client.post(f"/v1/orders/{lost['order_id']}/cancel", headers=desk.trader | desk.h.key())
    desk.settle()
    assert desk.get(lost)["state"] == "FILLED" and desk.get(lost)["filled_quantity"] == "10"

    resting = desk.submit(limit_price="99.00", quantity="5")
    desk.h.market.set_price(desk.instrument, "98.90", "98.95")
    desk.h.run(desk.h.venue.advance())  # filled at the venue before the cancel gets there
    assert desk.post(resting, "cancel").json()["state"] == "FILLED"
    desk.settle()
    assert desk.at_venue() == 2 and desk.risk_view() == (Decimal(15), 0)


@pytest.mark.scenario("AT-05.05")
@pytest.mark.req("V3-10.02")
def test_a_cancel_racing_a_replace_or_a_fill_ends_in_one_consistent_state(desk: Desk) -> None:
    desk.h.depth = "4"
    order = desk.submit(limit_price="99.00", quantity="10")
    desk.h.market.set_price(desk.instrument, "98.90", "98.95")
    desk.h.run(desk.h.venue.advance())  # 4 filled at the venue, unseen by the order manager
    replace = desk.post(order, "replace", limit_price="98.00")
    cancel = desk.post(order, "cancel")
    assert replace.status_code == 409 and cancel.status_code == 202
    desk.settle()
    final = desk.get(order)
    assert final["state"] == "CANCELED" and final["filled_quantity"] == "4"
    orders = desk.h.rows(desk.tenant, "SELECT state, filled_quantity FROM orders ORDER BY order_id")
    assert [o["state"] for o in orders] == ["CANCELED", "REJECTED"]  # the replacement never went
    assert desk.at_venue() == 1 and desk.risk_view() == (Decimal(4), 0)


@pytest.mark.scenario("AT-05.06")
@pytest.mark.req("V3-10.02")
@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])  # fmt: skip
@given(quantity=st.integers(min_value=1, max_value=60), depth=st.integers(min_value=1, max_value=25), passes=st.integers(min_value=0, max_value=4))  # fmt: skip
def test_partial_fills_add_up_exactly(desk: Desk, quantity: int, depth: int, passes: int) -> None:
    before, _ = desk.risk_view()
    desk.h.depth = str(depth)
    order = desk.submit(quantity=str(quantity))
    for _ in range(passes):
        desk.h.pump()
    seen = desk.get(order)
    filled = sum((Decimal(f["quantity"]) for f in seen["fills"]), Decimal(0))
    assert filled == Decimal(seen["filled_quantity"]) == min(Decimal(quantity), Decimal(depth) * (passes + 1))  # fmt: skip
    assert Decimal(seen["filled_quantity"]) + Decimal(seen["remaining_quantity"]) == quantity
    value = sum((Decimal(f["quantity"]) * Decimal(f["price"]["amount"]) for f in seen["fills"]), Decimal(0))  # fmt: skip
    assert Decimal(seen["average_fill_price"]["amount"]) == (value / filled).quantize(Decimal("0.000001"))  # fmt: skip
    if seen["state"] != "FILLED":
        desk.post(order, "cancel")
    desk.settle()
    after, live = desk.risk_view()
    assert after - before == Decimal(desk.get(order)["filled_quantity"]) and live == 0


@pytest.mark.scenario("AT-05.07")
@pytest.mark.req("V3-10.05", "V3-10.06", "V3-10.01")
def test_across_these_faults_no_duplicate_order_reaches_the_venue(desk: Desk) -> None:
    from aadhi_adapter_paper.venue import PaperVenue
    from aadhi_oms.orders import worker

    submissions: list[str] = []
    real_submit = PaperVenue.submit

    async def counting(self: PaperVenue, order: Any) -> Any:
        submissions.append(order.intent.client_order_id)
        return await real_submit(self, order)

    PaperVenue.submit = counting  # type: ignore[method-assign]
    try:
        bodies = [desk.h.request(desk.account, desk.instrument, type="MARKET", quantity="2") for _ in range(4)]  # fmt: skip
        for body, fault in zip(bodies, (None, "before", "after", None), strict=True):
            desk.h.venue.fail_next_submit = fault  # type: ignore[assignment]
            for _ in range(3):  # the client retries every request
                desk.submit(body)
            desk.h.run(worker.recover(desk.h.oms))  # and the process restarts in between
            desk.settle()
    finally:
        PaperVenue.submit = real_submit  # type: ignore[method-assign]
    assert sorted(submissions) == sorted(b["client_order_id"] for b in bodies)  # each sent once
    states = {o["client_order_id"]: o["state"] for o in desk.h.rows(desk.tenant, "SELECT client_order_id, state FROM orders")}  # fmt: skip
    assert [states[b["client_order_id"]] for b in bodies] == [
        "FILLED",
        "REJECTED",
        "FILLED",
        "FILLED",
    ]
    assert desk.at_venue() == 3 and desk.risk_view() == (Decimal(6), 0)
