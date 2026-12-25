"""AT-06, risk invariants: what the risk service must refuse, proven against the service.

The real risk application on a real PostgreSQL, called the way the order manager calls it.
Prices and the account's value are set by the test, because they are the inputs here and
not the thing being proven. AT-06.07 and AT-06.08 need the order manager and are proven
with it. A pass for the group still needs the independent risk reviewer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk.testing import RiskHarness, limits, migrated_database
from aadhi_sdk import testing
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

R = models.Role
RESERVE = "/internal/v1/risk/reservations"


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    return migrated_database()


class Desk:
    """One account with a policy, and the order manager's way in."""

    def __init__(self, harness: RiskHarness, **policy: Any) -> None:
        self.h = harness
        self.tenant, self.account = new_id("tenant"), new_id("account")
        self.instrument = harness.market.add()
        harness.portfolio.set(self.account, "1000000")
        self.oms = harness.service(self.tenant)
        self.officer = harness.user(self.tenant, R.RISK_OFFICER)
        self.trader = harness.user(self.tenant, R.TRADER_OPERATOR, account_ids=[self.account])
        self.policy = limits(**policy)

    def order(self, **fields: Any) -> dict[str, Any]:
        base = {"tenant_id": self.tenant, "account_id": self.account, "instrument_id": self.instrument}  # fmt: skip
        return self.h.intent(**(base | fields)).to_wire()

    def policy_request(self) -> dict[str, Any]:
        return {
            "url": f"/v1/risk/policies/{self.account}",
            "headers": self.officer | self.h.key() | {"If-Match": '"0"'},
            "json": self.policy,
        }


class Session:
    def __init__(self, desk: Desk, client: TestClient) -> None:
        self.desk, self.client = desk, client
        assert client.put(**desk.policy_request()).status_code == 200

    def decide(self, **fields: Any) -> dict[str, Any]:
        response = self.client.post(RESERVE, headers=self.desk.oms | self.desk.h.key(), json=self.desk.order(**fields))  # fmt: skip
        assert response.status_code == 200, response.text
        decision: dict[str, Any] = response.json()
        return decision

    def failed(self, **fields: Any) -> set[str]:
        decision = self.decide(**fields)
        assert decision["outcome"] == "REJECTED" and decision["reservation"] is None
        assert decision["simulated"] is True
        return {check["check"] for check in decision["checks"] if not check["passed"]}

    def fill(self, decision: dict[str, Any], quantity: str, price: str) -> None:
        url = f"{RESERVE}/{decision['reservation']['reservation_id']}"
        headers = self.desk.oms | self.desk.h.key()
        confirmed = self.client.post(f"{url}/confirm", headers=headers, json={"intent_hash": decision["intent_hash"]})  # fmt: skip
        assert confirmed.status_code == 200, confirmed.text
        filled = self.client.post(f"{url}/release", headers=headers, json={
            "reason": "FILLED", "fill_quantity": quantity, "fill_price": price,
            "venue_execution_id": new_id("fill")})  # fmt: skip
        assert filled.status_code == 200, filled.text


@pytest.fixture
def session(database: testing.TestDatabase, request: pytest.FixtureRequest) -> Iterator[Session]:
    policy: dict[str, Any] = getattr(request, "param", {})
    harness = RiskHarness(database)
    with TestClient(harness.app, raise_server_exceptions=False) as client:
        yield Session(Desk(harness, **policy), client)


@pytest.mark.scenario("AT-06.01")
@pytest.mark.req("V3-11.11", "V3-06.10")
async def test_concurrent_reservations_never_overspend(database: testing.TestDatabase) -> None:
    """Sixty orders of 5,000 arrive at once against a position limit of 100,000: exactly
    twenty are approved, and what is reserved never passes the limit."""
    harness = RiskHarness(database)
    desk = Desk(harness, max_order_notional="5000", max_position_notional="100000")
    transport = httpx.ASGITransport(app=harness.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://risk") as client:
            assert (await client.put(**desk.policy_request())).status_code == 200
            orders = [desk.order(quantity="50", limit_price="100.00") for _ in range(60)]
            answers = await asyncio.gather(
                *(client.post(RESERVE, headers=desk.oms | harness.key(), json=o) for o in orders)
            )
    finally:
        await harness.db.close()
    assert [a.status_code for a in answers] == [200] * 60
    decisions = [a.json() for a in answers]
    approved = [d for d in decisions if d["outcome"] == "APPROVED"]
    rejected = [d for d in decisions if d["outcome"] == "REJECTED"]
    assert len(approved) == 20 and len(rejected) == 40
    assert all(d["reason_codes"] == ["RISK_LIMIT"] for d in rejected)
    with psycopg.connect(database.admin_dsn) as conn:
        reserved, count = conn.execute(
            "SELECT sum(remaining_notional), count(*) FROM risk.reservations WHERE account_id = %s",
            [desk.account],
        ).fetchone() or (None, 0)
        recorded = conn.execute(
            "SELECT count(*) FROM risk.risk_decisions WHERE account_id = %s", [desk.account]
        ).fetchone()
    assert reserved == Decimal("100000") and count == 20
    assert recorded == (60,)


@pytest.mark.scenario("AT-06.02")
@pytest.mark.req("V3-11.04", "V3-06.10")
@pytest.mark.parametrize(
    "session",
    [{"max_order_notional": "10000", "max_position_notional": "15000", "max_gross_exposure": "20000"}],
    indirect=True,
)  # fmt: skip
def test_hard_limits_deny_what_exceeds_them(session: Session) -> None:
    """Order size, position and gross exposure each refuse the order that would pass them,
    counting what is held and what is still pending."""
    assert session.failed(quantity="101") == {"max_order_notional"}
    held = session.decide(quantity="100")
    assert held["outcome"] == "APPROVED"
    session.fill(held, "100", "100.00")
    assert session.decide(quantity="40")["outcome"] == "APPROVED"  # pending: 14,000 in all
    assert session.failed(quantity="20") == {"max_position_notional"}
    second = session.desk.h.market.add("OTHER")
    assert session.decide(instrument_id=second, quantity="50")["outcome"] == "APPROVED"
    assert session.failed(instrument_id=second, quantity="20") == {"max_gross_exposure"}
    # Exactly at the limit is allowed; one lot more is not.
    assert session.decide(instrument_id=second, quantity="10")["outcome"] == "APPROVED"
    assert session.failed(instrument_id=second, quantity="1") == {"max_gross_exposure"}


@pytest.mark.scenario("AT-06.03")
@pytest.mark.req("V3-11.04")
@pytest.mark.parametrize("session", [{"max_leverage": "0.5", "max_concentration_pct": "100"}], indirect=True)  # fmt: skip
def test_the_leverage_limit_denies_what_exceeds_it(session: Session) -> None:
    """With equity of 100,000 and leverage capped at 0.5, exposure stops at 50,000."""
    session.desk.h.portfolio.set(session.desk.account, "100000")
    assert session.decide(quantity="500")["outcome"] == "APPROVED"  # exactly 0.5
    assert session.failed(quantity="1") == {"max_leverage"}
    # Equity falls: what was allowed is now over the cap, and nothing more is added.
    session.desk.h.portfolio.set(session.desk.account, "99990")
    assert "max_leverage" in session.failed(quantity="1")
    session.desk.h.portfolio.set(session.desk.account, "0")
    assert "max_leverage" in session.failed(quantity="1")


@pytest.mark.scenario("AT-06.04")
@pytest.mark.req("V3-11.03")
def test_a_price_off_the_tick_or_a_quantity_off_the_lot_is_denied(session: Session) -> None:
    """Tick 0.05 and lot 25: 100.02 is not a price and 30 is not a quantity."""
    lots = session.desk.h.market.add("LOTS", lot_size="25", min_quantity="25", tick_size="0.05")
    assert session.failed(instrument_id=lots, quantity="25", limit_price="100.02") == {"tick_size"}
    assert session.failed(instrument_id=lots, quantity="30") == {"lot_size"}
    assert session.failed(instrument_id=lots, quantity="0.5") == {"lot_size", "min_quantity"}
    assert session.failed(instrument_id=lots, type="STOP_LIMIT", quantity="25",
                          limit_price="100.00", stop_price="99.99") == {"tick_size"}  # fmt: skip
    assert session.decide(instrument_id=lots, quantity="50", limit_price="100.05")["outcome"] == "APPROVED"  # fmt: skip
    # Fractional lots where the instrument allows them, exact to the last digit.
    coin = session.desk.h.market.add("COIN", lot_size="0.0001", min_quantity="0.0001", tick_size="0.01")  # fmt: skip
    assert session.failed(instrument_id=coin, quantity="0.00015") == {"lot_size"}
    exact = session.decide(instrument_id=coin, quantity="0.0003", limit_price="100.01")
    assert exact["reservation"]["reserved_notional"]["amount"] == "0.04"  # 0.030003 rounded up


@pytest.mark.scenario("AT-06.05")
@pytest.mark.req("V3-11.07", "V3-06.10")
@pytest.mark.parametrize("session", [{"max_daily_loss": "10000", "max_drawdown_pct": "5"}], indirect=True)  # fmt: skip
def test_loss_limits_deny_new_exposure_once_reached(session: Session) -> None:
    """A day's loss of 10,000 or a 5% fall from the peak stops new exposure. Reducing a
    position stays possible."""
    bought = session.decide(quantity="100")
    session.fill(bought, "100", "100.00")
    session.desk.h.portfolio.set(session.desk.account, "990001")
    assert session.decide(quantity="1")["outcome"] == "APPROVED"
    session.desk.h.portfolio.set(session.desk.account, "990000")
    assert session.failed(quantity="1") == {"max_daily_loss"}
    # The sell is priced above the buy the account still has open, so the two cannot meet.
    assert session.decide(side="SELL", quantity="50", limit_price="100.05")["outcome"] == "APPROVED"  # fmt: skip
    # The next day starts from the last equity seen, and the fall from the peak still counts.
    session.desk.h.clock.advance(days=1)
    session.desk.h.portfolio.set(session.desk.account, "985000")
    assert session.decide(quantity="1")["outcome"] == "APPROVED"
    session.desk.h.portfolio.set(session.desk.account, "950000")
    assert "max_drawdown_pct" in session.failed(quantity="1")


@pytest.mark.scenario("AT-06.06")
@pytest.mark.req("V3-11.03", "V3-11.10", "V3-13.11", "V3-06.10")
def test_the_kill_switch_denies_new_exposure_at_once_and_still_allows_cancels(session: Session) -> None:  # fmt: skip
    """After a halt nothing new is approved, an approval from before it is refused at the
    recheck, and a resting order can still be cancelled."""
    desk, client = session.desk, session.client
    resting = session.decide()
    waiting = session.decide()
    url = f"{RESERVE}/{resting['reservation']['reservation_id']}"
    assert client.post(f"{url}/confirm", headers=desk.oms | desk.h.key(), json={"intent_hash": resting["intent_hash"]}).status_code == 200  # fmt: skip

    halted = client.post("/v1/risk/halts", headers=desk.trader | desk.h.key(),
                         json={"scope": "ACCOUNT", "scope_id": desk.account, "reason": "stop"})  # fmt: skip
    assert halted.status_code == 201 and halted.json()["status"] == "ACTIVE"

    for fields in ({}, {"side": "SELL", "limit_price": "100.05"}, {"type": "MARKET"}):
        assert session.failed(**fields) == {"kill_switch"}
    late = client.post(f"{RESERVE}/{waiting['reservation']['reservation_id']}/confirm",
                       headers=desk.oms | desk.h.key(), json={"intent_hash": waiting["intent_hash"]})  # fmt: skip
    assert late.status_code == 423
    cancel = client.post(f"{url}/release", headers=desk.oms | desk.h.key(), json={"reason": "CANCELED"})  # fmt: skip
    assert cancel.status_code == 200 and cancel.json()["status"] == "RELEASED"
    # The halt survives a restart of the service: it is in the database, not in memory.
    restarted = RiskHarness(desk.h.database)
    with TestClient(restarted.app, raise_server_exceptions=False) as again:
        token = restarted.service(desk.tenant)
        restarted.market.instruments, restarted.market.prices = desk.h.market.instruments, desk.h.market.prices  # fmt: skip
        restarted.portfolio.values = desk.h.portfolio.values
        answer = again.post(RESERVE, headers=token | restarted.key(), json=desk.order())
    assert answer.json()["reason_codes"] == ["HALTED"]
