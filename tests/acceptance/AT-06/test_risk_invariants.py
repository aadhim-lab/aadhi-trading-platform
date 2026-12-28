"""AT-06, risk invariants: what the risk service must refuse, proven against the service.

The real risk application on a real PostgreSQL, called the way the order manager calls it.
Prices and the account's value are set by the test, because they are the inputs here and
not the thing being proven. AT-06.07 and AT-06.08 need the order manager and are proven
with it. A pass for the group still needs the independent risk reviewer.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk import engine
from aadhi_risk.limits import Limits
from aadhi_risk.testing import RiskHarness, limits, make_intent, migrated_database
from aadhi_risk.triggers import Day, Streak
from aadhi_sdk import testing
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import event, given, settings
from hypothesis import strategies as st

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
@pytest.mark.req("V3-11.11", "V3-06.10", "V3-10.01")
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
@pytest.mark.req("V3-11.04", "V3-06.10", "V3-11.01")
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


def facts(case: random.Random) -> engine.Inputs:
    """One set of facts risk may be asked about: some pass, some break one rule or many."""

    def money(top: int) -> Decimal:
        return Decimal(case.randrange(top * 100)) / 100

    now = datetime(2026, 12, 23, 6, tzinfo=UTC) + timedelta(minutes=case.randrange(3000))

    def name(prefix: str) -> str:
        return f"{prefix}_{case.randrange(10**25):026d}"

    account, ids = name("acc"), [name("ins") for _ in range(4)]
    order = make_intent(
        tenant_id=name("ten"), account_id=account, instrument_id=ids[0], now=now,
        intent_id=name("int"), decision_id=name("dec"),
        client_order_id=f"client-{case.randrange(10**9)}", side=case.choice(["BUY", "SELL"]),
        type=case.choice(["LIMIT", "MARKET"]), quantity=str(case.randrange(1, 900)),
        limit_price=format(Decimal(case.randrange(1880, 2120)) * Decimal("0.05"), "f"),
    )  # fmt: skip
    permits = [
        engine.PermitFacts("CONNECTOR", "SIM", case.random() < 0.1, None),
        engine.PermitFacts("CONNECTOR", "PAPER", False, now + timedelta(hours=case.randrange(-1, 9))),
        engine.PermitFacts("LEGAL_RULE", "EQUITY:GENERATED", False, None),
    ]  # fmt: skip
    halts = [
        engine.HaltFacts(f"halt-{n}", "ACCOUNT", account if case.random() < 0.1 else "x", n)
        for n in range(3)
    ]  # fmt: skip
    swings = [Decimal(case.randrange(1, 400)) / 100 for _ in range(case.randrange(25))]
    return engine.Inputs(
        intent=order, now=now,
        limits=Limits(
            currency="INR", max_order_notional=money(100000), max_position_notional=money(200000),
            max_gross_exposure=money(500000), max_concentration_pct=Decimal(case.randrange(5, 100)),
            max_daily_loss=Decimal(20000), max_drawdown_pct=Decimal(20), max_leverage=Decimal(1),
            max_orders_per_minute=60, max_quote_age_ms=5000, price_collar_pct=Decimal(5),
            max_losing_streak=3, max_volatility_ratio=Decimal(4),
        ),
        instrument=engine.InstrumentFacts(
            instrument_id=ids[0], active=True, quote_currency="INR", tick_size=Decimal("0.05"),
            lot_size=Decimal(1), min_quantity=Decimal(1), min_notional=None, multiplier=Decimal(1),
            asset_class=models.AssetClass.EQUITY, prices=models.PriceKind.GENERATED, venue="SIM",
        ),
        quote=engine.QuoteFacts(
            bid=Decimal("99.95"), ask=Decimal("100.05"), last=Decimal(100), stale=False,
            as_of=now - timedelta(seconds=case.randrange(7)),
        ),
        account=engine.AccountFacts("INR", money(1000000), money(1000000), Decimal(1000000)),
        exposures={i: engine.Exposure(money(90000), money(9000), money(9000)) for i in ids},
        halts=halts, permits=permits, held=Decimal(case.randrange(900)),
        orders_last_minute=case.randrange(62), open_reconciliation_cases=case.randrange(2),
        streak=Streak(case.randrange(5), now - timedelta(hours=case.randrange(1, 30))),
        days=[Day(100 + swing, 100 - swing, Decimal(100)) for swing in swings],
    )  # fmt: skip


@pytest.mark.scenario("AT-06.02")
@pytest.mark.req("V3-06.10", "V3-11.01")
@given(seed=st.integers(0, 2**32), order=st.randoms(use_true_random=False))
@settings(max_examples=300, deadline=None)
def test_the_same_facts_always_give_the_same_decision(seed: int, order: random.Random) -> None:
    """The facts are built twice, and the second time everything that comes as a list or a
    table is in another order, as a database may return it. The decision, its reasons, what
    it reserves and every single check are the same."""
    first, again = facts(random.Random(seed)), facts(random.Random(seed))
    halts, permits, exposures = list(again.halts), list(again.permits), list(again.exposures.items())  # fmt: skip
    for items in (halts, permits, exposures):
        order.shuffle(items)
    again = replace(again, halts=halts, permits=permits, exposures=dict(exposures))
    verdict = engine.evaluate(first)
    assert engine.evaluate(again) == verdict == engine.evaluate(first)
    assert verdict.approved == all(check.passed for check in verdict.checks)
    event(f"approved: {verdict.approved}")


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
