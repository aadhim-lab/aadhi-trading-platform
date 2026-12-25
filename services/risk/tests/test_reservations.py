"""Decisions and reservations over the API, against a real database."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models, operations
from aadhi_risk.context import Settings
from aadhi_risk.main import SERVICE
from aadhi_risk.testing import limits
from aadhi_sdk import conformance
from aadhi_sdk.ids import new_id

from .conftest import World, failed

R = models.Role


def test_service_reports_health_and_serves_exactly_its_contract(world: World) -> None:
    assert world.client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert world.client.get("/readyz").status_code == 200
    assert world.client.get("/version").json()["live_trading_enabled"] is False
    assert conformance.unexpected_routes(world.h.app, SERVICE) == set()
    conformance.assert_implements(world.h.app, SERVICE)
    assert len(conformance.implemented_operations(world.h.app, SERVICE)) == len(operations.owned_by(SERVICE))  # fmt: skip


@pytest.mark.req("V3-11.11", "V3-10.01")
def test_an_approval_holds_exposure_until_the_order_is_done(world: World) -> None:
    world.set_policy()
    decision = world.reserve(quantity="10", limit_price="100.00")
    assert decision["outcome"] == "APPROVED" and decision["reason_codes"] == ["OK"]
    assert decision["simulated"] is True and decision["policy_version"] == 1
    held = decision["reservation"]
    assert held["status"] == "HELD" and held["reserved_notional"] == {"amount": "1000.00", "currency": "INR"}  # fmt: skip
    rid = held["reservation_id"]

    confirmed = world.step(rid, "confirm", intent_hash=decision["intent_hash"])
    assert confirmed.status_code == 200 and confirmed.json()["confirmed"] is True
    assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).json()["confirmed"] is True  # fmt: skip

    part = world.step(rid, "release", reason="PARTIALLY_FILLED", fill_quantity="4",
                      fill_price="99.50", venue_execution_id="exec-1")  # fmt: skip
    assert part.status_code == 200, part.text
    assert part.json()["confirmed"] is True
    assert part.json()["remaining_quantity"] == "6" and part.json()["remaining_notional"]["amount"] == "600.00"  # fmt: skip
    # The same fill reported again changes nothing.
    again = world.step(rid, "release", reason="PARTIALLY_FILLED", fill_quantity="4",
                       fill_price="99.50", venue_execution_id="exec-1")  # fmt: skip
    assert again.json() == part.json()

    done = world.step(rid, "release", reason="FILLED", fill_quantity="6", fill_price="100.00",
                      venue_execution_id="exec-2", release_notional={"amount": "600.00", "currency": "INR"})  # fmt: skip
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "CONSUMED" and done.json()["remaining_notional"]["amount"] == "0"  # fmt: skip
    quantity, cost = world.sql("SELECT quantity, average_cost FROM positions WHERE account_id = %s", [world.account])[0]  # fmt: skip
    assert quantity == Decimal("10") and cost == Decimal("99.8")


@pytest.mark.req("V3-11.01", "V3-13.12")
def test_every_decision_is_stored_and_published_approved_or_not(world: World) -> None:
    world.set_policy()
    approved = world.reserve()
    rejected = world.reserve(quantity="5000")
    assert rejected["outcome"] == "REJECTED" and rejected["reservation"] is None
    assert rejected["reason_codes"] == ["RISK_LIMIT"] and "max_order_notional" in failed(rejected)
    topics = world.sql("SELECT topic, envelope FROM outbox WHERE tenant_id = %s ORDER BY outbox_id", [world.tenant])  # fmt: skip
    assert [t for t, _ in topics] == ["risk.decision/v1", "risk.decision/v1"]
    assert [e["sequence"] for _, e in topics] == [1, 2]
    assert topics[1][1]["payload"]["risk_decision_id"] == rejected["risk_decision_id"]

    page = world.client.get("/v1/risk/events", headers=world.officer, params={"limit": 1}).json()
    assert [d["risk_decision_id"] for d in page["items"]] == [rejected["risk_decision_id"]]
    rest = world.client.get("/v1/risk/events", headers=world.officer, params={"cursor": page["next_cursor"]}).json()  # fmt: skip
    assert [d["risk_decision_id"] for d in rest["items"]] == [approved["risk_decision_id"]]
    only = world.client.get("/v1/risk/events", headers=world.trader, params={"outcome": "REJECTED"}).json()  # fmt: skip
    assert len(only["items"]) == 1
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    assert world.client.get("/v1/risk/events", headers=stranger).json()["items"] == []


@pytest.mark.req("V3-10.05", "V3-11.03")
def test_the_same_intent_is_decided_once(world: World) -> None:
    world.set_policy()
    intent = world.intent()
    key = world.key()
    first = world.client.post("/internal/v1/risk/reservations", headers=world.oms | key, json=intent.to_wire())  # fmt: skip
    replay = world.client.post("/internal/v1/risk/reservations", headers=world.oms | key, json=intent.to_wire())  # fmt: skip
    assert replay.status_code == 200 and replay.json() == first.json()
    # A new key for the same intent still gets the first decision, not a second reservation.
    assert world.reserve(intent)["risk_decision_id"] == first.json()["risk_decision_id"]
    assert world.sql("SELECT count(*) FROM reservations WHERE tenant_id = %s", [world.tenant])[0][0] == 1  # fmt: skip
    # The same client order ID on a different intent is a duplicate order.
    duplicate = world.reserve(client_order_id=intent.client_order_id)
    assert duplicate["outcome"] == "REJECTED" and "duplicate_order" in failed(duplicate)
    # An intent whose terms changed after it was decided is refused outright.
    changed = intent.model_copy(update={"intent_hash": "f" * 64})
    conflict = world.client.post("/internal/v1/risk/reservations", headers=world.oms | world.key(), json=changed.to_wire())  # fmt: skip
    assert conflict.status_code == 409


@pytest.mark.req("V3-11.01", "V3-11.09")
def test_risk_fails_closed_when_it_cannot_see_prices_the_account_or_a_policy(world: World) -> None:
    no_policy = world.reserve()
    assert no_policy["outcome"] == "REJECTED" and "risk_policy" in failed(no_policy)
    assert no_policy["policy_version"] == 0
    world.set_policy()
    world.h.market.down = True
    blind = world.reserve()
    assert blind["outcome"] == "REJECTED" and "instrument_active" in failed(blind)
    assert blind["reason_codes"] == ["INCOMPLETE_EVIDENCE"], "nobody found it ineligible"
    world.h.market.down = False
    unlisted = world.reserve(instrument_id=new_id("instrument"))
    assert unlisted["reason_codes"] == ["INELIGIBLE"], "data answered: there is no such instrument"
    world.h.portfolio.down = True
    unknown_worth = world.reserve()
    assert unknown_worth["outcome"] == "REJECTED" and "account_state" in failed(unknown_worth)
    world.h.portfolio.down = False
    world.h.market.stale.add(world.instrument)
    stale = world.reserve()
    assert stale["reason_codes"] == ["STALE_DATA"]
    world.h.market.stale.clear()
    world.h.market.disputed.add(world.instrument)
    disputed = world.reserve()
    assert disputed["reason_codes"] == ["STALE_DATA"] and "feeds_agree" in failed(disputed)
    world.h.market.disputed.clear()
    assert world.reserve()["outcome"] == "APPROVED"
    assert world.sql("SELECT count(*) FROM reservations WHERE tenant_id = %s", [world.tenant])[0][0] == 1  # fmt: skip


@pytest.mark.req("V3-11.01")
def test_only_the_order_manager_gets_a_decision_and_only_for_its_own_tenant(world: World) -> None:
    world.set_policy()
    body = world.intent().to_wire()
    url = "/internal/v1/risk/reservations"
    assert world.client.post(url, headers=world.key(), json=body).status_code == 401
    for headers in (world.trader, world.officer, world.h.service(world.tenant, "research")):
        assert world.client.post(url, headers=headers | world.key(), json=body).status_code == 403
    elsewhere = world.h.service(new_id("tenant"))
    assert world.client.post(url, headers=elsewhere | world.key(), json=body).status_code == 403
    assert (
        world.client.post(url, headers=world.oms, json=body).status_code == 400
    )  # no idempotency key
    held = world.reserve()["reservation"]["reservation_id"]
    for action, payload in (("confirm", {"intent_hash": "0" * 64}), ("unknown", {"evidence_ref": "x"}), ("release", {"reason": "CANCELED"})):  # fmt: skip
        other = world.client.post(f"{url}/{held}/{action}", headers=elsewhere | world.key(), json=payload)  # fmt: skip
        assert other.status_code == 404, action
        assert world.client.post(f"{url}/{held}/{action}", headers=world.trader | world.key(), json=payload).status_code == 403  # fmt: skip


@pytest.mark.req("V3-10.01")
def test_an_approval_that_is_not_confirmed_in_time_expires_and_holds_nothing(world: World) -> None:
    world.set_policy(max_position_notional="100000", max_order_notional="100000")
    first = world.reserve(quantity="900")  # 90,000 of the 100,000 position limit
    assert world.reserve(quantity="200")["outcome"] == "REJECTED"
    world.h.clock.advance(seconds=31)
    late = world.step(first["reservation"]["reservation_id"], "confirm", intent_hash=first["intent_hash"])  # fmt: skip
    assert late.status_code == 409 and late.json()["reason_codes"] == ["EXPIRED"]
    assert world.sql("SELECT status, remaining_notional FROM reservations WHERE reservation_id = %s",
                     [first["reservation"]["reservation_id"]])[0] == ("EXPIRED", Decimal(0))  # fmt: skip
    assert world.reserve(quantity="200")["outcome"] == "APPROVED"
    # An expired approval that is never confirmed is cleared by the next decision too.
    world.h.clock.advance(seconds=31)
    assert world.reserve(quantity="900")["outcome"] == "APPROVED"


@pytest.mark.req("V3-10.01")
def test_confirm_refuses_another_intent_and_a_settled_reservation(world: World) -> None:
    world.set_policy()
    decision = world.reserve()
    rid = decision["reservation"]["reservation_id"]
    assert world.step(rid, "confirm", intent_hash="a" * 64).status_code == 409
    assert world.step(rid, "release", reason="REJECTED").json()["status"] == "RELEASED"
    assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code == 409
    assert world.step(new_id("reservation"), "confirm", intent_hash="a" * 64).status_code == 404


@pytest.mark.req("V3-10.06", "V3-11.09")
def test_an_unknown_order_keeps_its_reservation_and_blocks_new_exposure(world: World) -> None:
    world.set_policy()
    decision = world.reserve()
    rid = decision["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=decision["intent_hash"])
    locked = world.step(rid, "unknown", evidence_ref="ord_timeout")
    assert locked.status_code == 200 and locked.json()["status"] == "LOCKED_UNKNOWN"
    assert locked.json()["remaining_notional"]["amount"] == "1000.00"
    blocked = world.reserve()
    assert blocked["reason_codes"] == ["UNKNOWN_ORDER"]
    # Without evidence nothing releases it.
    assert world.step(rid, "release", reason="CANCELED").status_code == 409
    assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code == 409
    # Reconciliation finds the order at the venue: it works on, and the account is free again.
    found = world.step(rid, "confirm", intent_hash=decision["intent_hash"], evidence_ref="venue-order-7")  # fmt: skip
    assert found.json()["confirmed"] is True
    assert world.reserve()["outcome"] == "APPROVED"
    # Or it is lost again and reconciliation proves it never arrived.
    world.step(rid, "unknown", evidence_ref="ord_timeout")
    gone = world.step(rid, "release", reason="REJECTED", evidence_ref="venue: no such order")
    assert gone.json()["status"] == "RELEASED"
    assert world.step(rid, "unknown", evidence_ref="again").status_code == 409


@pytest.mark.req("V3-10.06")
def test_a_fill_proves_an_unknown_order_and_a_late_fill_is_never_lost(world: World) -> None:
    world.set_policy()
    decision = world.reserve(quantity="10")
    rid = decision["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=decision["intent_hash"])
    world.step(rid, "unknown", evidence_ref="ord_timeout")
    fill = world.step(rid, "release", reason="PARTIALLY_FILLED", fill_quantity="3",
                      fill_price="100.00", venue_execution_id="exec-1")  # fmt: skip
    assert fill.json()["confirmed"] is True and fill.json()["remaining_quantity"] == "7"
    assert world.step(rid, "release", reason="CANCELED").json()["status"] == "RELEASED"
    # A fill that was already on its way when the cancel went out still counts.
    late = world.step(rid, "release", reason="PARTIALLY_FILLED", fill_quantity="2",
                      fill_price="100.00", venue_execution_id="exec-2")  # fmt: skip
    assert late.status_code == 200 and late.json()["status"] == "RELEASED"
    assert world.sql("SELECT quantity FROM positions WHERE account_id = %s", [world.account])[0][0] == Decimal("5")  # fmt: skip
    assert world.step(rid, "release", reason="FILLED").status_code == 422


@pytest.mark.req("V3-11.04")
def test_positions_and_pending_orders_count_toward_the_limits(world: World) -> None:
    world.set_policy(max_order_notional="60000", max_position_notional="100000")

    def buy(quantity: str) -> dict[str, Any]:
        return world.reserve(quantity=quantity, limit_price="100.00")

    first = buy("600")
    rid = first["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=first["intent_hash"])
    world.step(rid, "release", reason="FILLED", fill_quantity="600", fill_price="100.00", venue_execution_id="e1")  # fmt: skip
    assert buy("500")["outcome"] == "REJECTED"  # 60,000 held + 50,000 would pass 100,000
    assert buy("300")["outcome"] == "APPROVED"  # 60,000 + 30,000 pending
    over = buy("200")
    assert over["outcome"] == "REJECTED" and "max_position_notional" in failed(over)
    # The position is revalued as the price moves: at 150 the 600 shares alone are 90,000.
    world.h.market.set_price(world.instrument, "149.95", "150.05")
    repriced = world.reserve(quantity="10", limit_price="150.00")
    assert "max_position_notional" in failed(repriced)
    # Selling it down is always possible, and realises the gain at average cost.
    for execution in ("e2", "e3"):
        sell = world.reserve(side="SELL", quantity="300", limit_price="150.00")
        assert sell["outcome"] == "APPROVED"
        sid = sell["reservation"]["reservation_id"]
        world.step(sid, "confirm", intent_hash=sell["intent_hash"])
        world.step(sid, "release", reason="FILLED", fill_quantity="300", fill_price="150.00",
                   venue_execution_id=execution)  # fmt: skip
    assert world.sql("SELECT quantity, realized_pnl FROM positions WHERE account_id = %s", [world.account])[0] == (Decimal(0), Decimal("30000"))  # fmt: skip


@pytest.mark.req("V3-11.07")
def test_daily_loss_and_drawdown_are_measured_from_marks_risk_keeps(world: World) -> None:
    world.set_policy(max_daily_loss="20000", max_drawdown_pct="10")
    assert world.reserve()["outcome"] == "APPROVED"  # marks: opening and peak 1,000,000
    world.h.portfolio.set(world.account, "985000")
    assert world.reserve()["outcome"] == "APPROVED"  # 15,000 down on the day
    world.h.portfolio.set(world.account, "979000")
    lost = world.reserve()
    assert lost["outcome"] == "REJECTED" and failed(lost) == {"max_daily_loss"}
    # A new day starts from the last equity seen, so the daily loss is back to zero, but
    # the drawdown from the peak keeps counting.
    world.h.clock.advance(days=1)
    assert world.reserve()["outcome"] == "APPROVED"
    world.h.portfolio.set(world.account, "899000")
    deep = world.reserve()
    assert failed(deep) == {"max_daily_loss", "max_drawdown_pct"}


@pytest.mark.req("V3-11.02", "V3-13.07")
def test_a_bot_order_is_bound_by_its_mandate(world: World) -> None:
    world.set_policy()
    strategy, bot = new_id("strategy_version"), new_id("bot")
    terms = {
        "account_id": world.account, "strategy_version_ids": [strategy],
        "instrument_ids": [world.instrument], "mode": "PAPER",
        "max_capital": {"amount": "5000", "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (world.h.clock() + timedelta(days=30)).isoformat(),
    }  # fmt: skip
    proposed = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=terms)
    assert proposed.status_code == 201, proposed.text
    mandate = proposed.json()["mandate_id"]
    order = {"source": "BOT", "bot_id": bot, "strategy_version_id": strategy, "mandate_id": mandate}
    assert "mandate_approved" in failed(world.reserve(**order))  # proposed is not approved
    approved = world.client.post(f"/v1/mandates/{mandate}/approve", headers=world.officer | world.key())  # fmt: skip
    assert approved.status_code == 200, approved.text
    assert "mandate_approved" in failed(world.reserve(**(order | {"mandate_id": None})))
    assert "mandate_max_capital" in failed(world.reserve(**order, quantity="60"))
    first = world.reserve(**order, quantity="40")
    assert first["outcome"] == "APPROVED" and first["mandate_id"] == mandate
    rid = first["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=first["intent_hash"])
    world.step(rid, "release", reason="FILLED", fill_quantity="40", fill_price="100.00", venue_execution_id="b1")  # fmt: skip
    # Sold lower: the mandate's own loss budget is used up, and it may add nothing more.
    world.h.market.set_price(world.instrument, "96.95", "97.05")
    out = world.reserve(**order, side="SELL", quantity="40", limit_price="97.00")
    world.step(out["reservation"]["reservation_id"], "confirm", intent_hash=out["intent_hash"])
    world.step(out["reservation"]["reservation_id"], "release", reason="FILLED", fill_quantity="40",
               fill_price="97.00", venue_execution_id="b2")  # fmt: skip
    spent = world.reserve(**order, quantity="10", limit_price="97.00")
    assert failed(spent) == {"mandate_max_loss"}
    # Revoked: nothing more, at once.
    world.client.post(f"/v1/mandates/{mandate}/revoke", headers=world.trader | world.key())
    assert "mandate_approved" in failed(world.reserve(**order, quantity="1", limit_price="97.00"))


@pytest.mark.req("V3-10.01", "V3-11.02")
@pytest.mark.parametrize("ends", ["withdrawn", "expired", "outside its hours"])
def test_an_approval_ends_with_its_mandate(world: World, ends: str) -> None:
    """Approved while the mandate stood, the order is refused at the recheck, whichever way
    the mandate ended in between, and holds nothing."""
    world.set_policy()
    now = world.h.clock()
    almost_noon = now.replace(hour=11, minute=59, second=50, microsecond=0)
    world.h.clock.advance(seconds=((almost_noon - now) % timedelta(days=1)).total_seconds())
    now = world.h.clock()
    strategy, bot = new_id("strategy_version"), new_id("bot")
    terms: dict[str, Any] = {
        "account_id": world.account, "strategy_version_ids": [strategy],
        "instrument_ids": [world.instrument], "mode": "PAPER",
        "max_capital": {"amount": "5000", "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (now + timedelta(days=30)).isoformat(),
    }  # fmt: skip
    if ends == "expired":
        terms["expires_at"] = (now + timedelta(seconds=10)).isoformat()
    if ends == "outside its hours":
        terms["time_windows"] = ["Mon-Sun 09:00-12:00 UTC"]
    mandate = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=terms).json()["mandate_id"]  # fmt: skip
    world.client.post(f"/v1/mandates/{mandate}/approve", headers=world.officer | world.key())
    ready = world.reserve(source="BOT", bot_id=bot, strategy_version_id=strategy, mandate_id=mandate)  # fmt: skip
    assert ready["outcome"] == "APPROVED", failed(ready)
    if ends == "withdrawn":
        world.client.post(f"/v1/mandates/{mandate}/revoke", headers=world.trader | world.key())
    else:
        world.h.clock.advance(seconds=15)
    rid = ready["reservation"]["reservation_id"]
    for _ in range(2):
        late = world.step(rid, "confirm", intent_hash=ready["intent_hash"])
        assert late.status_code == 409, late.text
    first = world.step(rid, "release", reason="CANCELED").json()
    assert first["status"] == "RELEASED" and Decimal(first["remaining_quantity"]) == 0


@pytest.mark.at("AT-01")
@pytest.mark.req("V3-13.13")
def test_one_tenant_never_sees_or_touches_another_tenants_risk_data(world: World, database: Any) -> None:  # fmt: skip
    world.set_policy()
    decision = world.reserve()
    other_tenant = new_id("tenant")
    officer = world.h.user(other_tenant, R.RISK_OFFICER, R.TENANT_ADMIN)
    assert world.client.get(f"/v1/risk/policies/{world.account}", headers=officer).status_code == 404  # fmt: skip
    assert world.client.get("/v1/risk/events", headers=officer).json()["items"] == []
    assert world.client.get("/v1/mandates", headers=officer).json()["items"] == []
    # The other tenant's policy for the same account ID is its own first version.
    theirs = world.client.put(
        f"/v1/risk/policies/{world.account}", headers=officer | world.key() | {"If-Match": '"0"'},
        json=limits(),
    )  # fmt: skip
    assert theirs.status_code == 200 and theirs.json()["version"] == 1
    # Row-level security holds even for a query that forgets the tenant.
    with psycopg.connect(database.service_dsn("risk")) as conn:
        assert conn.execute("SELECT count(*) FROM risk_decisions").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", [other_tenant])
        assert conn.execute("SELECT count(*) FROM risk_decisions").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM reservations").fetchone() == (0,)
        updated = conn.execute("UPDATE reservations SET status = 'RELEASED' WHERE reservation_id = %s",
                               [decision["reservation"]["reservation_id"]])  # fmt: skip
        assert updated.rowcount == 0


@pytest.mark.req("V3-13.08")
def test_a_preview_runs_every_check_and_keeps_nothing(world: World) -> None:
    world.set_policy(max_order_notional="5000")
    url = "/internal/v1/risk/preview"
    fine = world.client.post(
        url, headers=world.oms | world.key(), json=world.intent(quantity="10").to_wire()
    )
    assert fine.status_code == 200, fine.text
    assert fine.json()["would_be_accepted"] is True and fine.json()["reason_codes"] == ["OK"]
    assert fine.json()["estimated_notional"] == {"amount": "1000.00", "currency": "INR"}
    assert fine.json()["quote_stale"] is False and fine.json()["simulated"] is True
    margin = fine.json()["margin"]
    assert margin["required_by_order"] == margin["required_in_total"] == {"amount": "1000.00", "currency": "INR"}  # fmt: skip
    assert Decimal(margin["left"]["amount"]) == Decimal(margin["equity"]["amount"]) - 1000
    big = world.client.post(
        url, headers=world.oms | world.key(), json=world.intent(quantity="60").to_wire()
    )
    assert big.json()["would_be_accepted"] is False and big.json()["reason_codes"] == ["RISK_LIMIT"]
    world.h.market.stale.add(world.instrument)
    stale = world.client.post(
        url, headers=world.oms | world.key(), json=world.intent().to_wire()
    ).json()
    assert stale["quote_stale"] is True and stale["estimated_notional"] is None
    assert stale["margin"] is None
    assert world.client.post(url, headers=world.trader | world.key(), json=world.intent().to_wire()).status_code == 403  # fmt: skip
    for table in ("risk_decisions", "reservations", "outbox", "account_books"):
        assert world.sql(f"SELECT count(*) FROM {table} WHERE tenant_id = %s", [world.tenant])[0][0] == (1 if table == "account_books" else 0), table  # fmt: skip


@pytest.mark.req("V3-10.01")
def test_every_decision_is_signed_into_the_record_before_it_is_returned(world: World) -> None:
    world.set_policy(max_order_notional="5000")
    intent = world.intent(quantity="10")
    approved = world.reserve(intent)
    assert approved["outcome"] == "APPROVED" and len(approved["passport_event_hash"]) == 64
    kinds = world.h.record.of(str(intent.decision_id))
    assert [kind for kind, _ in kinds] == ["RISK_DECIDED", "DECISION_MADE"]
    assert kinds[0][1]["risk_decision_id"] == approved["risk_decision_id"]
    assert "passport_event_hash" not in kinds[0][1]
    assert kinds[1][1]["decision_code"] == "APPROVED" and kinds[1][1]["decided_by"] == "risk"

    refused = world.intent(quantity="60")
    assert world.reserve(refused)["outcome"] == "REJECTED"
    final = world.h.record.of(str(refused.decision_id))[1][1]
    assert final["decision_code"] == "REJECTED" and final["reason_codes"] == ["RISK_LIMIT"]


@pytest.mark.req("V3-10.01")
def test_an_approval_that_cannot_be_signed_is_a_refusal_and_holds_nothing(world: World) -> None:
    world.set_policy()
    world.h.record.fail = True
    unsigned = world.reserve(quantity="10")
    assert unsigned["outcome"] == "REJECTED" and unsigned["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
    assert unsigned["reservation"] is None and unsigned["passport_event_hash"] is None
    assert {"check": "decision_recorded", "passed": False, "limit": None, "observed": None} in unsigned["checks"]  # fmt: skip
    world.h.record.fail = False
    nameless = world.reserve(world.intent(quantity="10", decision_id=None))
    assert nameless["outcome"] == "REJECTED" and nameless["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
    # Nothing is held by either: the full limit is still there for a signed approval.
    assert world.reserve(quantity="10")["outcome"] == "APPROVED"


@pytest.mark.req("V3-10.01")
def test_an_approved_intent_replayed_with_changed_terms_is_refused(world: World) -> None:
    world.set_policy()
    intent = world.intent(quantity="10")
    assert world.reserve(intent)["outcome"] == "APPROVED"
    for change in ({"mode": "ASSISTED"}, {"quantity": "40"}):
        altered = intent.to_wire() | change  # the old hash is left in place
        replay = world.client.post("/internal/v1/risk/reservations", headers=world.oms | world.key(), json=altered)  # fmt: skip
        assert replay.status_code == 409, replay.text
    same = world.client.post("/internal/v1/risk/reservations", headers=world.oms | world.key(), json=intent.to_wire())  # fmt: skip
    assert same.status_code == 200 and same.json()["outcome"] == "APPROVED"


@pytest.mark.req("V3-11.08")
def test_an_account_cannot_trade_with_itself(world: World) -> None:
    world.set_policy()
    sell = world.reserve(side="SELL", quantity="10", limit_price="100.00")
    assert sell["outcome"] == "APPROVED"
    crossing = world.reserve(side="BUY", quantity="10", limit_price="100.00")
    assert crossing["outcome"] == "REJECTED" and failed(crossing) == {"self_trade"}
    assert crossing["reason_codes"] == ["INELIGIBLE"] and crossing["simulated"] is True
    assert crossing.get("reservation") is None
    assert world.reserve(side="BUY", quantity="10", limit_price="99.95")["outcome"] == "APPROVED"
    # Once the account's own sell is gone, the same buy is an ordinary order.
    rid = sell["reservation"]["reservation_id"]
    assert world.step(rid, "release", reason="CANCELED").status_code == 200
    assert world.reserve(side="BUY", quantity="10", limit_price="100.00")["outcome"] == "APPROVED"
    # Another account of the workspace is another owner here, and is not held back.
    other = new_id("account")
    world.h.portfolio.set(other, "1000000")
    world.set_policy(account=other)
    world.reserve(side="SELL", quantity="10", limit_price="100.00")
    assert world.reserve(account_id=other, side="BUY", quantity="10", limit_price="100.00")["outcome"] == "APPROVED"  # fmt: skip


@pytest.mark.req("V3-11.08")
def test_placing_and_cancelling_over_and_over_is_stopped(world: World) -> None:
    world.set_policy()
    world.h.risk.settings = Settings(max_unfilled_orders_per_hour=3, max_open_orders_per_instrument=2, max_orders_per_instrument_per_day=8)  # fmt: skip
    for _ in range(3):
        placed = world.reserve(quantity="1", limit_price="99.00")
        assert placed["outcome"] == "APPROVED", placed
        assert world.step(placed["reservation"]["reservation_id"], "release", reason="CANCELED").status_code == 200  # fmt: skip
    churned = world.reserve(quantity="1", limit_price="99.00")
    assert churned["outcome"] == "REJECTED" and failed(churned) == {"unfilled_orders_per_hour"}
    assert churned["reason_codes"] == ["RISK_LIMIT"]
    # An hour later the count has run off. An order that fills is not churn.
    world.h.clock.advance(minutes=61)
    world.h.market.set_price(world.instrument, "99.95", "100.05")
    for n in range(2):
        filled = world.reserve(quantity="1", limit_price="99.00")
        assert filled["outcome"] == "APPROVED", filled
        rid = filled["reservation"]["reservation_id"]
        world.step(rid, "confirm", intent_hash=filled["intent_hash"])
        assert world.step(rid, "release", reason="FILLED", fill_quantity="1", fill_price="99.00", venue_execution_id=f"x-{n}").status_code == 200  # fmt: skip
    # Two orders may rest at once, and no more.
    for _ in range(2):
        assert world.reserve(quantity="1", limit_price="99.00")["outcome"] == "APPROVED"
    stacked = world.reserve(quantity="1", limit_price="99.00")
    assert failed(stacked) == {"open_orders_per_instrument"}
    # Seven orders were approved in this instrument within a day; the eighth is the last.
    live = world.sql("SELECT reservation_id FROM reservations WHERE account_id = %s AND status = 'HELD' ORDER BY created_at LIMIT 1", [world.account])[0][0]  # fmt: skip
    assert world.step(live, "release", reason="CANCELED").status_code == 200
    assert world.reserve(quantity="1", limit_price="99.00")["outcome"] == "APPROVED"
    live = world.sql("SELECT reservation_id FROM reservations WHERE account_id = %s AND status = 'HELD' ORDER BY created_at LIMIT 1", [world.account])[0][0]  # fmt: skip
    assert world.step(live, "release", reason="CANCELED").status_code == 200
    assert failed(world.reserve(quantity="1", limit_price="99.00")) == {"orders_per_instrument_per_day"}  # fmt: skip


@pytest.mark.req("V3-11.06")
def test_risk_reads_size_and_volume_from_the_feed_and_refuses_what_the_market_cannot_take(world: World) -> None:  # fmt: skip
    world.set_policy()
    world.h.market.liquidity[world.instrument] = {"bid_size": "40", "ask_size": "40", "volume": "300"}  # fmt: skip
    large = world.reserve(type="MARKET", quantity="41")
    assert large["outcome"] == "REJECTED"
    assert failed(large) == {"max_depth_participation_pct", "max_volume_participation_pct"}
    assert large["reason_codes"] == ["RISK_LIMIT"] and large["simulated"] is True
    shown = {c["check"]: c for c in large["checks"]}
    assert shown["max_depth_participation_pct"]["observed"] == "102.5000"
    assert world.reserve(type="MARKET", quantity="30")["outcome"] == "APPROVED"
    # Where the platform requires the figures, a feed that leaves them out is a refusal.
    del world.h.market.liquidity[world.instrument]
    assert world.reserve(type="MARKET", quantity="1")["outcome"] == "APPROVED"
    world.h.risk.settings = Settings(require_liquidity_data=True)
    blind = world.reserve(type="MARKET", quantity="1")
    assert blind["outcome"] == "REJECTED" and blind["reason_codes"] == ["STALE_DATA"]


@pytest.mark.req("V3-10.01", "V3-11.02")
def test_a_bot_may_still_sell_what_is_held_after_its_mandates_end_date(world: World) -> None:
    """Bought in time. After the end date a sale approved before goes, a new one is approved,
    and nothing that is larger than the position, or a purchase, is. Once a person withdraws
    the mandate, nothing goes at all."""
    world.set_policy()
    now = world.h.clock()
    strategy = new_id("strategy_version")
    terms = {
        "account_id": world.account, "strategy_version_ids": [strategy],
        "instrument_ids": [world.instrument], "mode": "PAPER",
        "max_capital": {"amount": "5000", "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (now + timedelta(seconds=20)).isoformat(),
    }  # fmt: skip
    mandate = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=terms).json()["mandate_id"]  # fmt: skip
    world.client.post(f"/v1/mandates/{mandate}/approve", headers=world.officer | world.key())
    order: dict[str, Any] = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy, "mandate_id": mandate}  # fmt: skip
    sale = {**order, "side": "SELL", "limit_price": "101.00"}

    def confirmed(decision: dict[str, Any]) -> int:
        rid = decision["reservation"]["reservation_id"]
        return int(world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code)

    bought = world.reserve(**order, quantity="10")
    assert bought["outcome"] == "APPROVED" and confirmed(bought) == 200
    world.step(bought["reservation"]["reservation_id"], "release", reason="FILLED", fill_quantity="10",
               fill_price="100.00", venue_execution_id="e1")  # fmt: skip
    before = world.reserve(**sale, quantity="4")
    also = world.reserve(**order, quantity="1")
    assert before["outcome"] == also["outcome"] == "APPROVED", failed(also)

    world.h.clock.advance(seconds=21)
    assert confirmed(before) == 200, "it only reduces the position"
    assert confirmed(also) == 409, "it would add to it"
    assert failed(world.reserve(**order, quantity="1")) == {"mandate_not_expired"}
    too_much = world.reserve(**sale, quantity="7")
    assert failed(too_much) == {"mandate_not_expired"} and too_much["reason_codes"] == ["EXPIRED"]
    rest, last = world.reserve(**sale, quantity="3"), world.reserve(**sale, quantity="3")
    assert rest["outcome"] == last["outcome"] == "APPROVED"
    [seen] = [c for c in rest["checks"] if c["check"] == "mandate_not_expired"]
    assert seen["passed"] is True and "only reduces" in seen["observed"]
    assert confirmed(rest) == 200

    world.client.post(f"/v1/mandates/{mandate}/revoke", headers=world.trader | world.key())
    assert confirmed(last) == 409
    assert "mandate_approved" in failed(world.reserve(**sale, quantity="3"))
