"""The ledger service end to end: events in, portfolio, positions, entries and reports out.

Each test runs on the in-memory store and on PostgreSQL.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models, topics
from aadhi_ledger.main import SERVICE, create_app
from aadhi_ledger.ports import Price
from aadhi_sdk import conformance, testing
from aadhi_sdk.events import new_event, parse_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

from .conftest import (
    ACCOUNT,
    ACCOUNT_B,
    BTCUSDT,
    NIFTYFUT,
    OTHER_ACCOUNT,
    RELIANCE,
    SIMBANK,
    T0,
    TCS,
    TENANT_A,
    TENANT_B,
    World,
)

D = Decimal


def money(value: dict[str, str] | None) -> Decimal:
    assert value is not None
    return D(value["amount"])


def balances(entries: list[dict[str, Any]]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for e in entries:
        signed = D(e["amount"]["amount"]) * (1 if e["direction"] == "DEBIT" else -1)
        totals[e["ledger_account"]] = totals.get(e["ledger_account"], D(0)) + signed
    return {name: value for name, value in totals.items() if value != 0}


def assert_groups_balance(entries: list[dict[str, Any]]) -> None:
    groups: dict[tuple[str, str], Decimal] = {}
    for e in entries:
        key = (e["posting_group_id"], e["amount"]["currency"])
        groups[key] = groups.get(key, D(0)) + D(e["amount"]["amount"]) * (
            1 if e["direction"] == "DEBIT" else -1
        )
    assert groups and all(value == 0 for value in groups.values())


def open_account(
    world: World, cash: str | None = "1000000", kind: str = "PAPER", base: str = "INR"
) -> None:
    opened = models.AccountOpened.model_validate(
        {
            "account_id": ACCOUNT, "tenant_id": TENANT_A, "kind": kind, "base_currency": base,
            "mode": "PAPER" if kind == "PAPER" else "RESEARCH", "simulated": kind == "PAPER",
            "starting_cash": {"amount": cash, "currency": "INR"} if cash else None,
            "opened_at": T0,
        }
    )  # fmt: skip
    event = new_event(
        topics.ACCOUNT_OPENED_V1, opened, producer="control", tenant_id=TENANT_A,
        correlation_id=ACCOUNT, sequence=1,
    )  # fmt: skip
    assert world.deliver(event, by="control").json()["applied"] == 1


# -- the service and its contract ---------------------------------------------------------


def test_service_starts_and_reports_health() -> None:
    client = TestClient(create_app())
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/readyz").status_code == 200
    assert client.get("/version").json()["live_trading_enabled"] is False


@pytest.mark.req("V3-13.04")
def test_every_beta_operation_of_the_contract_is_served() -> None:
    app = create_app()
    assert conformance.unexpected_routes(app, SERVICE) == set()
    conformance.assert_implements(app, SERVICE, phase="beta")


@pytest.mark.req("V3-03.10")
def test_nothing_is_served_without_a_verified_token(world: World) -> None:
    assert world.client.get(f"/v1/accounts/{ACCOUNT}/portfolio").status_code == 401
    unconfigured = TestClient(create_app())
    assert (
        unconfigured.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=world.user()).status_code
        == 401
    )


# -- an imported tradebook ----------------------------------------------------------------


@pytest.mark.req("V3-13.04", "V3-12.03", "V3-01.06")
def test_an_imported_tradebook_becomes_positions_and_realized_pnl(world: World) -> None:
    """Buy 10 RELIANCE at 2500.50 and 5 TCS at 3900, sell 4 RELIANCE at 2600. No price is
    served for a real symbol without a licence, so the portfolio shows cost and realized
    P&L, says the market value is not licensed, and does not invent equity or cash."""
    result = world.apply(
        world.imported(RELIANCE, "BUY", "10", "2500.50"),
        world.imported(TCS, "BUY", "5", "3900"),
        world.imported(RELIANCE, "SELL", "4", "2600"),
    )
    assert result == {
        "received": 3,
        "applied": 3,
        "duplicates": 0,
        "parked": 0,
        "posting_groups": 3,
    }

    by_instrument = {p["instrument_id"]: p for p in world.positions()}
    reliance = by_instrument[RELIANCE]
    assert reliance["quantity"] == "6"
    assert money(reliance["average_cost"]) == D("2500.50")
    assert money(reliance["cost_basis"]) == D("15003.00")
    assert money(reliance["realized_pnl"]) == D("398.00")  # (2600 - 2500.50) * 4
    assert reliance["market_price"] is None and reliance["unrealized_pnl"] is None
    assert {a["field"]: a["reason"] for a in reliance["absences"]} == {
        "market_price": "NOT_LICENSED", "market_value": "NOT_LICENSED", "unrealized_pnl": "NOT_LICENSED",
        "notional_value": "NOT_LICENSED",
    }  # fmt: skip
    assert reliance["source_confidence"] == "USER_IMPORTED" and reliance["simulated"] is False

    portfolio = world.portfolio()
    assert money(portfolio["realized_pnl"]) == D("398.00")
    assert money(portfolio["positions_cost"]) == D("34503.00")
    assert portfolio["open_positions"] == 2
    assert portfolio["positions_value"] is None and portfolio["valuation_complete"] is False
    assert portfolio["cash"] == [] and portfolio["cash_tracked"] is False
    assert money(portfolio["equity"]) == 0
    assert {"field": "equity", "reason": "NOT_LICENSED"} in portfolio["absences"]
    assert portfolio["mode"] == "RESEARCH" and portfolio["simulated"] is False
    assert portfolio["source_confidence"] == "USER_IMPORTED"
    assert portfolio["reconciliation_status"] == "NOT_APPLICABLE"
    assert portfolio["cost_basis_method"] == "FIFO"

    entries = world.entries()
    assert_groups_balance(entries)
    assert balances(entries) == {
        f"position:{RELIANCE}": D("15003.00"), f"position:{TCS}": D("19500"),
        "broker:INR": D("-34105.00"), "realized_pnl:INR": D("-398.00"),
    }  # fmt: skip
    assert {e["source_type"] for e in entries} == {"IMPORTED_TRADE"}


@pytest.mark.req("V3-12.01", "V3-10.05")
def test_delivering_the_same_events_twice_changes_nothing(world: World) -> None:
    events = [
        world.imported(RELIANCE, "BUY", "10", "2500"),
        world.imported(RELIANCE, "SELL", "10", "2550"),
    ]
    world.apply(*events)
    before = (world.portfolio(), world.entries(), len(world.outbox()))
    world.clock.advance(minutes=5)
    again = world.apply(*events, events[0])
    assert again == {"received": 3, "applied": 0, "duplicates": 3, "parked": 0, "posting_groups": 0}
    after = (world.portfolio(), world.entries(), len(world.outbox()))
    assert before[1:] == after[1:]
    assert before[0] | {"as_of": None} == after[0] | {"as_of": None}


@pytest.mark.req("V3-12.01")
def test_an_older_tradebook_uploaded_later_rebooks_what_it_changes(world: World) -> None:
    """The newer file arrives first: sell 10 at 120 with only a buy at 110 on record (gain
    100). Then the older file brings an earlier buy at 100. Under FIFO the sale now closes
    that older lot (gain 200). The sale's first booking is reversed, not edited, and booked
    again; both remain in the ledger."""
    late_buy = world.imported(RELIANCE, "BUY", "10", "110", at=T0 + timedelta(days=30))
    sale = world.imported(RELIANCE, "SELL", "10", "120", at=T0 + timedelta(days=60))
    world.apply(late_buy, sale)
    assert money(world.portfolio()["realized_pnl"]) == D(100)
    first_entries = world.entries()

    world.clock.advance(hours=1)
    result = world.apply(world.imported(RELIANCE, "BUY", "10", "100", at=T0))
    assert result["posting_groups"] == 3  # the old buy, a reversal of the sale, the sale again
    assert money(world.portfolio()["realized_pnl"]) == D(200)
    position = world.positions()[0]
    assert position["quantity"] == "10" and money(position["average_cost"]) == D(110)

    entries = world.entries()
    assert entries[: len(first_entries)] == first_entries, "earlier entries are never touched"
    assert_groups_balance(entries)
    reversals = [e for e in entries if e["reverses_entry_id"]]
    assert {e["reverses_entry_id"] for e in reversals} == {
        e["entry_id"] for e in first_entries if e["source_id"] == sale.payload["trade_id"]
    }
    assert {e["source_type"] for e in reversals} == {"CORRECTION"}
    assert balances(entries) == {
        f"position:{RELIANCE}": D(1100), "broker:INR": D(-900), "realized_pnl:INR": D(-200),
    }  # fmt: skip


@pytest.mark.req("V3-12.01", "V3-28.01")
def test_a_corrected_row_reverses_the_old_trade_and_books_the_new_one(world: World) -> None:
    """The import service sends a trade that supersedes an earlier one (the price was 101,
    not 100). The old trade's entries are reversed with a reason and the P&L follows."""
    buy = world.imported(RELIANCE, "BUY", "10", "100")
    world.apply(buy, world.imported(RELIANCE, "SELL", "10", "120"))
    assert money(world.portfolio()["realized_pnl"]) == D(200)
    correction = world.imported(
        RELIANCE, "BUY", "10", "101", supersedes=buy.payload["trade_id"],
        at=T0 + timedelta(minutes=1), row=1,
    )  # fmt: skip
    world.apply(correction)
    assert money(world.portfolio()["realized_pnl"]) == D(190)
    assert world.positions() == []
    entries = world.entries()
    assert_groups_balance(entries)
    assert balances(entries) == {"broker:INR": D(190), "realized_pnl:INR": D(-190)}
    posted = [
        parse_event(e.to_wire())[1] for e in world.outbox() if e.event_type == "ledger.posted/v1"
    ]
    reasons = [
        g.reason
        for g in posted
        if isinstance(g, models.PostingGroup) and g.reverses_posting_group_id
    ]
    assert any(reason and correction.payload["trade_id"] in reason for reason in reasons)


@pytest.mark.req("V3-12.03")
def test_more_sold_than_bought_is_shown_as_recorded_with_a_note(world: World) -> None:
    """A tradebook that starts mid-history sells shares bought before it. The ledger shows
    the quantity as recorded and says earlier purchases are probably missing."""
    world.apply(world.imported(TCS, "SELL", "5", "3900"))
    position = world.positions()[0]
    assert position["quantity"] == "-5" and position["notes"] == ["SOLD_MORE_THAN_BOUGHT"]
    assert money(position["realized_pnl"]) == 0


# -- paper trading --------------------------------------------------------------------------


@pytest.mark.req("V3-13.04", "V3-12.03")
def test_a_paper_account_has_cash_equity_fees_and_marked_positions(world: World) -> None:
    """Open with 1,000,000. Buy 100 SIMBANK at 1500 paying 75 brokerage and 15 tax, sell 40
    at 1520 paying 30.40 brokerage. Marked at 1510:
    cash 1,000,000 - 150,000 - 90 + 60,800 - 30.40 = 910,679.60; position 60 worth 90,600;
    equity 1,001,279.60; realized 800; unrealized 600; fees 120.40; net 1,279.60."""
    open_account(world)
    world.apply(
        world.fill(SIMBANK, "BUY", "100", "1500", fees={"brokerage": "75", "taxes": "15"}),
        world.fill(SIMBANK, "SELL", "40", "1520", fees={"brokerage": "30.40"}),
    )
    world.market.set_price(SIMBANK, "1510")
    portfolio = world.portfolio()
    assert portfolio["cash"] == [{"amount": "910679.60", "currency": "INR"}]
    assert money(portfolio["equity"]) == D("1001279.60")
    assert money(portfolio["positions_value"]) == D(90600)
    assert money(portfolio["gross_exposure"]) == D(90600) and money(portfolio["net_exposure"]) == D(
        90600
    )
    assert money(portfolio["realized_pnl"]) == D(800)
    assert money(portfolio["unrealized_pnl"]) == D(600)
    assert money(portfolio["fees_paid"]) == D("120.40")
    assert money(portfolio["net_pnl"]) == D("1279.60")
    assert portfolio["valuation_complete"] is True and portfolio["absences"] == []
    assert portfolio["cash_tracked"] is True
    assert portfolio["mode"] == "PAPER" and portfolio["simulated"] is True
    assert portfolio["source_confidence"] == "SYNTHETIC"
    position = world.positions()[0]
    assert money(position["market_price"]) == D(1510) and money(position["market_value"]) == D(
        90600
    )
    assert position["simulated"] is True and position["price_stale"] is False
    entries = world.entries()
    assert_groups_balance(entries)
    assert balances(entries)["opening_equity:INR"] == D(-1000000)
    assert {e["source_type"] for e in entries} == {"DEPOSIT", "FILL", "FEE"}


@pytest.mark.req("V3-13.04")
def test_a_new_paper_account_has_its_opening_balance_and_nothing_else(world: World) -> None:
    open_account(world, cash="250000.50")
    portfolio = world.portfolio()
    assert money(portfolio["equity"]) == D("250000.50") and portfolio["open_positions"] == 0
    assert portfolio["valuation_complete"] is True and portfolio["simulated"] is True


def test_an_account_the_ledger_has_never_heard_of_is_empty(world: World) -> None:
    portfolio = world.portfolio()
    assert (
        money(portfolio["equity"]) == 0
        and portfolio["cash"] == []
        and portfolio["open_positions"] == 0
    )
    assert world.positions() == [] and world.entries() == []


@pytest.mark.req("V3-12.03", "V3-11.09")
def test_a_stale_price_is_marked_and_a_missing_one_is_never_guessed(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMBANK, "BUY", "10", "1500"), world.fill(NIFTYFUT, "BUY", "1", "22000"))
    world.market.set_price(SIMBANK, "1490", stale=True, as_of=T0 - timedelta(hours=3))
    portfolio = world.portfolio()
    by_instrument = {p["instrument_id"]: p for p in world.positions()}
    assert by_instrument[SIMBANK]["price_stale"] is True
    assert by_instrument[NIFTYFUT]["market_value"] is None
    assert portfolio["valuation_complete"] is False
    assert {"field": f"market_value:{NIFTYFUT}", "reason": "NOT_YET_AVAILABLE"} in portfolio[
        "absences"
    ]
    assert money(portfolio["positions_value"]) == D(14900), "only what has a price is valued"
    assert portfolio["prices_as_of"] == "2026-12-23T06:30:00Z"

    world.market.down = True  # the data service cannot be reached
    portfolio = world.portfolio()
    # The future is not paid for, so only the shares have a cost.
    assert portfolio["positions_value"] is None and money(portfolio["positions_cost"]) == D(15000)


@pytest.mark.req("V3-12.01")
def test_a_futures_position_uses_the_contract_multiplier(world: World) -> None:
    open_account(world)
    world.apply(world.fill(NIFTYFUT, "BUY", "2", "22000"))
    world.market.set_price(NIFTYFUT, "21990.50")
    position = world.positions()[0]
    assert position["contract_multiplier"] == "50"
    assert money(position["average_cost"]) == D(22000)
    assert money(position["cost_basis"]) == D(2200000)
    # A future is not paid for: it stands for its full contract value and is worth only
    # the difference since it was bought or last settled.
    assert position["margined"] is True
    assert money(position["notional_value"]) == D("2199050.00")
    assert money(position["market_value"]) == D("-950.00")
    assert money(position["unrealized_pnl"]) == D("-950.00")
    portfolio = world.portfolio()
    assert money(portfolio["cash"][0]) == D(1000000), "buying a future moves no cash for its value"
    assert money(portfolio["equity"]) == D(1000000) - D(950)
    assert money(portfolio["gross_exposure"]) == money(portfolio["net_exposure"]) == D("2199050.00")
    assert money(portfolio["positions_cost"]) == D(0)


@pytest.mark.req("V3-12.01")
def test_another_currency_is_left_out_of_the_totals_and_named(world: World) -> None:
    """No conversion rates are recorded yet. A USDT position in an INR account is listed in
    its own currency and left out of the INR totals, which say so."""
    open_account(world)
    world.apply(world.fill(BTCUSDT, "BUY", "0.01000000", "65000.50", currency="USDT"))
    world.market.set_price(BTCUSDT, "66000")
    position = world.positions()[0]
    assert (
        money(position["market_value"]) == D(660) and position["market_value"]["currency"] == "USDT"
    )
    portfolio = world.portfolio()
    assert money(portfolio["equity"]) == D(1000000) and portfolio["valuation_complete"] is False
    assert {"field": "fx:USDT", "reason": "NOT_YET_AVAILABLE"} in portfolio["absences"]
    assert {c["currency"] for c in portfolio["cash"]} == {"INR", "USDT"}


@pytest.mark.req("V3-13.13", "V3-12.02")
def test_the_same_fill_reported_twice_is_booked_once(world: World) -> None:
    """A fill is unique by venue, account and the venue's execution ID, whatever event carries it."""
    open_account(world)
    first = world.fill(SIMBANK, "BUY", "10", "1500", execution="EX-1")
    again = world.fill(SIMBANK, "BUY", "10", "1500", execution="EX-1")
    assert world.apply(first)["applied"] == 1
    assert world.apply(again) == {
        "received": 1,
        "applied": 0,
        "duplicates": 1,
        "parked": 0,
        "posting_groups": 0,
    }
    assert world.positions()[0]["quantity"] == "10"


# -- events that cannot be booked -----------------------------------------------------------


@pytest.mark.req("V3-12.02", "V3-11.09")
def test_an_event_that_cannot_be_booked_is_parked_and_reported(world: World) -> None:
    """A trade in an unknown instrument, one in the wrong currency and a correction of a
    trade never received are kept and reported, the good trade beside them is booked, and
    the account says EXCEPTION."""
    unknown = world.imported(new_id("instrument"), "BUY", "1", "10")
    wrong_currency = world.imported(RELIANCE, "BUY", "1", "30", currency="USD")
    orphan = world.imported(TCS, "BUY", "1", "3900", supersedes=new_id("trade"))
    good = world.imported(TCS, "BUY", "2", "3900")
    result = world.apply(unknown, wrong_currency, orphan, good)
    assert result == {
        "received": 4,
        "applied": 1,
        "duplicates": 0,
        "parked": 3,
        "posting_groups": 1,
    }
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"
    assert [p["quantity"] for p in world.positions()] == ["2"]
    exceptions = [e for e in world.outbox() if e.event_type == "reconcile.exception/v1"]
    assert len(exceptions) == 3
    assert {e.causation_id for e in exceptions} == {
        unknown.event_id,
        wrong_currency.event_id,
        orphan.event_id,
    }
    assert all(
        e.payload["kind"] == "UNKNOWN_FILL" and e.payload["status"] == "OPEN" for e in exceptions
    )


@pytest.mark.req("V3-12.01")
def test_an_account_announced_after_its_trades_takes_its_base_currency_from_the_announcement(
    world: World,
) -> None:
    """A tradebook imported at once can reach the ledger before account.opened/v1. Until
    then the first trade's currency stands in; the announcement then decides, once."""
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500"))
    assert world.portfolio()["base_currency"] == "INR"
    open_account(world, cash=None, kind="IMPORTED", base="USD")
    portfolio = world.portfolio()
    assert (portfolio["base_currency"], portfolio["mode"]) == ("USD", "RESEARCH")
    # The rupee position is now another currency: left out and named, not relabelled.
    assert portfolio["valuation_complete"] is False
    assert {"field": "fx:INR", "reason": "NOT_YET_AVAILABLE"} in portfolio["absences"]
    assert world.positions()[0]["average_cost"] == {"amount": "2500", "currency": "INR"}


@pytest.mark.req("V3-12.02")
def test_a_parked_event_is_booked_when_it_is_delivered_again_and_can_be(world: World) -> None:
    listed_later = new_id("instrument")
    event = world.imported(listed_later, "BUY", "3", "10")
    assert world.apply(event)["parked"] == 1
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"
    world.market.instruments[listed_later] = world.market.instruments[RELIANCE]
    assert world.apply(event) == {
        "received": 1,
        "applied": 1,
        "duplicates": 0,
        "parked": 0,
        "posting_groups": 1,
    }
    assert world.portfolio()["reconciliation_status"] == "NOT_APPLICABLE"
    assert world.apply(event)["duplicates"] == 1
    # The case that was announced open is announced closed, once.
    told = {e.event_type: e.payload for e in world.outbox() if e.event_type.startswith("reconcile.")}  # fmt: skip
    opened, closed = told["reconcile.exception/v1"], told["reconcile.resolved/v1"]
    assert (closed["case_id"], closed["status"]) == (opened["case_id"], "RESOLVED")
    assert closed["resolved_at"] is not None
    assert [e.event_type for e in world.outbox()].count("reconcile.resolved/v1") == 1


@pytest.mark.req("V3-12.02")
def test_a_parked_event_is_tried_again_with_the_next_delivery_for_its_account(world: World) -> None:
    """The relay delivers each event once. A parked event is therefore tried again whenever
    anything else arrives for its account; while it still cannot be booked, nothing more is
    recorded about it."""
    listed_later = new_id("instrument")
    held = world.imported(listed_later, "BUY", "3", "10")
    assert world.apply(held)["parked"] == 1
    assert world.apply(world.imported(TCS, "BUY", "1", "3900")) == {
        "received": 1, "applied": 1, "duplicates": 0, "parked": 0, "posting_groups": 1,
    }  # fmt: skip
    exceptions = [e for e in world.outbox() if e.event_type == "reconcile.exception/v1"]
    assert len(exceptions) == 1, "still parked: no second case"
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"

    world.market.instruments[listed_later] = world.market.instruments[RELIANCE]
    assert world.apply(world.imported(TCS, "BUY", "1", "3900")) == {
        "received": 1, "applied": 2, "duplicates": 0, "parked": 0, "posting_groups": 2,
    }  # fmt: skip
    assert world.portfolio()["reconciliation_status"] == "NOT_APPLICABLE"
    assert sorted(p["quantity"] for p in world.positions()) == ["2", "3"]
    assert world.apply(held)["duplicates"] == 1


def test_the_database_address_is_read_from_a_secret_file(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The server passes secrets as files named by ``<NAME>_FILE``."""
    from aadhi_ledger import main

    for name in (
        "AADHI_DATABASE_URL",
        "AADHI_LEDGER_DATABASE_URL",
        "AADHI_DATABASE_URL_FILE",
        "AADHI_EVENT_ROUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    assert main.secret("AADHI_DATABASE_URL") is None
    monkeypatch.setenv("AADHI_ENV", "production")
    assert type(main._default_store()).__name__ == "_UnavailableStore"
    file = tmp_path / "database_url"
    file.write_text("postgresql://svc_ledger:pw@db/aadhi\n")
    monkeypatch.setenv("AADHI_DATABASE_URL_FILE", str(file))
    assert main.secret("AADHI_DATABASE_URL") == "postgresql://svc_ledger:pw@db/aadhi"
    assert type(main._default_store()).__name__ == "PostgresStore"


# -- who may deliver and who may read -------------------------------------------------------


@pytest.mark.req("V3-03.10", "V3-06.25")
def test_only_the_owning_service_delivers_an_event_and_only_for_its_own_tenant(
    world: World,
) -> None:
    event = world.imported(RELIANCE, "BUY", "1", "2500")
    as_user = world.client.post(
        "/internal/v1/ledger/events",
        json={"events": [event.to_wire()]},
        headers=world.user() | world.key(),
    )
    assert as_user.status_code == 403
    assert world.deliver(event, by="oms").status_code == 403, (
        "an import event from the order manager"
    )
    assert world.deliver(event, tenant=TENANT_B).status_code == 403, "a token for another workspace"
    forged = event.model_copy(update={"producer": "oms"})
    assert world.deliver(forged, by="ingress").status_code == 403
    unknown_topic = world.deliver(event.model_copy(update={"event_type": "bot.state/v1"}), by="oms")
    assert unknown_topic.status_code == 422
    broken = event.model_copy(update={"payload": event.payload | {"quantity": 1.5}})
    assert world.deliver(broken).status_code == 422
    no_key = world.client.post(
        "/internal/v1/ledger/events",
        json={"events": [event.to_wire()]},
        headers=world.service_caller("ingress"),
    )
    assert no_key.status_code == 400
    assert world.entries() == [], "nothing was booked by any of these"


@pytest.mark.req("V3-03.10", "V3-13.13")
def test_one_tenant_never_sees_another_tenants_ledger(world: World) -> None:
    """Tenant B holds the same account ID in its token and still sees none of tenant A's
    records: the tenant comes from the token and the database enforces it."""
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500"))
    report = world.client.post(
        "/v1/reports", json={"kind": "TRADES", "format": "CSV", "account_id": ACCOUNT},
        headers=world.user() | world.key(),
    ).json()  # fmt: skip
    intruder = world.user(tenant=TENANT_B, accounts=(ACCOUNT, ACCOUNT_B))
    assert world.get(f"/v1/accounts/{ACCOUNT}/positions", headers=intruder)["items"] == []
    assert world.get(f"/v1/accounts/{ACCOUNT}/ledger", headers=intruder)["items"] == []
    assert (
        money(world.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=intruder)["positions_cost"])
        == 0
    )
    assert world.get("/v1/reports", headers=intruder)["items"] == []
    assert (
        world.client.get(f"/v1/reports/{report['report_id']}", headers=intruder).status_code == 404
    )
    assert (
        world.client.get(f"/v1/reports/{report['report_id']}/content", headers=intruder).status_code
        == 404
    )


@pytest.mark.req("V3-03.10")
def test_a_person_reads_only_the_accounts_in_their_token(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500"))
    stranger = world.user(accounts=(OTHER_ACCOUNT,))
    for path in ("portfolio", "positions", "ledger"):
        assert (
            world.client.get(f"/v1/accounts/{ACCOUNT}/{path}", headers=stranger).status_code == 404
        )
    refused = world.client.post(
        "/v1/reports", json={"kind": "PNL", "format": "CSV", "account_id": ACCOUNT},
        headers=stranger | world.key(),
    )  # fmt: skip
    assert refused.status_code == 404


@pytest.mark.req("V3-13.04", "V3-06.25")
def test_the_risk_service_reads_a_portfolio_with_its_own_identity(world: World) -> None:
    """The risk service needs equity before it lets any order through. It reads with a
    service token for the tenant; a service without that scope is refused."""
    open_account(world, cash="500000")
    risk = world.service_caller("risk")
    assert money(world.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=risk)["equity"]) == D(
        500000
    )
    assert (
        world.client.get(
            f"/v1/accounts/{ACCOUNT}/portfolio", headers=world.service_caller("ingress")
        ).status_code
        == 403
    )
    other_tenant = world.service_caller("risk", tenant=TENANT_B)
    assert (
        money(world.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=other_tenant)["equity"]) == 0
    )


def test_the_control_service_reads_the_portfolio_and_nothing_else(world: World) -> None:
    """For the daily summary by email (ADR 0087)."""
    open_account(world, cash="500000")
    control = world.service_caller("control")
    read = world.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=control)
    assert money(read["equity"]) == D(500000)
    for path in ("positions", "ledger", "settlements", "external-activity"):
        refused = world.client.get(f"/v1/accounts/{ACCOUNT}/{path}", headers=control)
        assert refused.status_code == 403, path
    elsewhere = world.service_caller("control", tenant=TENANT_B)
    other = world.get(f"/v1/accounts/{ACCOUNT}/portfolio", headers=elsewhere)
    assert money(other["equity"]) == 0


@pytest.mark.req("V3-06.10", "V3-17.06")
def test_risk_reads_several_portfolios_at_once_exactly_as_one_by_one(world: World) -> None:
    open_account(world)
    world.apply(
        world.fill(SIMBANK, "BUY", "100", "1500"),
        world.fill(SIMBANK, "BUY", "7", "1500", account=OTHER_ACCOUNT),
        world.fill(TCS, "BUY", "3", "3000", account=OTHER_ACCOUNT),
    )
    world.market.set_price(SIMBANK, "1510")  # TCS has no price, so that sum is not complete
    risk = world.service_caller("risk")
    path = "/internal/v1/account-portfolios"

    def without_time(portfolio: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in portfolio.items() if k != "as_of"}

    asked: list[set[str]] = []
    real = world.market.prices

    async def prices(ids: set[str], *, authorization: str) -> dict[str, Price]:
        asked.append(set(ids))
        return await real(ids, authorization=authorization)

    world.market.prices = prices  # type: ignore[method-assign]
    both = world.get(
        path, headers=risk, params={"account_ids": f"{ACCOUNT},{OTHER_ACCOUNT},{ACCOUNT}"}
    )
    assert asked == [{SIMBANK}, {TCS}], "a price they share is asked for once"
    alone = [
        world.get(f"/v1/accounts/{a}/portfolio", headers=risk) for a in (ACCOUNT, OTHER_ACCOUNT)
    ]
    assert list(map(without_time, both["items"])) == list(map(without_time, alone))
    assert [p["valuation_complete"] for p in both["items"]] == [True, False]

    # Another tenant's risk check learns nothing, and nobody else may ask, not even a person.
    elsewhere = world.service_caller("risk", tenant=TENANT_B)
    [foreign] = world.get(path, headers=elsewhere, params={"account_ids": ACCOUNT})["items"]
    assert money(foreign["equity"]) == 0 and foreign["open_positions"] == 0
    for caller in (world.user(), world.service_caller("control"), world.service_caller("tca")):
        answer = world.client.get(path, params={"account_ids": ACCOUNT}, headers=caller)
        assert answer.status_code == 403
    for wrong in ("", "not-an-id", ",".join(new_id("account") for _ in range(21))):
        answer = world.client.get(path, params={"account_ids": wrong}, headers=risk)
        assert answer.status_code == 422, wrong


# -- what is announced ------------------------------------------------------------------------


@pytest.mark.req("V3-13.13")
def test_every_posting_group_is_announced_once_in_order(world: World) -> None:
    world.apply(
        world.imported(RELIANCE, "BUY", "10", "2500"),
        world.imported(RELIANCE, "SELL", "10", "2550"),
    )
    world.apply(world.imported(TCS, "BUY", "1", "3900"))
    events = world.outbox()
    assert [e.event_type for e in events] == ["ledger.posted/v1"] * 3
    assert [e.sequence for e in events] == [1, 2, 3]
    assert all(
        e.tenant_id == TENANT_A and e.partition_key == ACCOUNT and e.simulated is False
        for e in events
    )
    entries = {e["entry_id"] for e in world.entries()}
    announced = set()
    for event in events:
        _, group = parse_event(event.to_wire())
        assert isinstance(group, models.PostingGroup)
        announced |= {entry.entry_id for entry in group.entries}
    assert announced == entries


# -- paging -----------------------------------------------------------------------------------


def test_entries_and_positions_page_without_gaps_or_repeats(world: World) -> None:
    world.apply(*[world.imported(i, "BUY", "1", "100") for i in (RELIANCE, TCS, SIMBANK)])
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = world.get(
            f"/v1/accounts/{ACCOUNT}/ledger",
            params={"limit": 4} | ({"cursor": cursor} if cursor else {}),
        )
        seen += [e["entry_id"] for e in page["items"]]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    assert len(seen) == 6 and len(set(seen)) == 6
    first = world.get(f"/v1/accounts/{ACCOUNT}/positions", params={"limit": 2})
    rest = world.get(
        f"/v1/accounts/{ACCOUNT}/positions", params={"limit": 2, "cursor": first["next_cursor"]}
    )
    assert len(first["items"]) == 2 and len(rest["items"]) == 1 and rest["next_cursor"] is None
    bad = world.client.get(
        f"/v1/accounts/{ACCOUNT}/ledger", params={"cursor": "x"}, headers=world.user()
    )
    assert bad.status_code == 422


def test_closed_positions_are_listed_only_when_asked_for(world: World) -> None:
    world.apply(
        world.imported(RELIANCE, "BUY", "1", "100"), world.imported(RELIANCE, "SELL", "1", "130")
    )
    assert world.positions() == []
    closed = world.positions(include_closed=True)
    assert closed[0]["quantity"] == "0" and money(closed[0]["realized_pnl"]) == D(30)
    assert closed[0]["absences"] == []


# -- reports ----------------------------------------------------------------------------------


def make_report(world: World, kind: str, fmt: str = "CSV", **extra: Any) -> dict[str, Any]:
    response = world.client.post(
        "/v1/reports", json={"kind": kind, "format": fmt, "account_id": ACCOUNT} | extra,
        headers=world.user() | world.key(),
    )  # fmt: skip
    assert response.status_code == 202, response.text
    return response.json()  # type: ignore[no-any-return]


def read_csv(text: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    header = dict(line[2:].split(": ", 1) for line in text.splitlines() if line.startswith("# "))
    body = "\r\n".join(line for line in text.splitlines() if not line.startswith("# "))
    return header, list(csv.DictReader(io.StringIO(body)))


@pytest.mark.req("V3-12.05", "V3-13.12")
def test_the_gains_and_losses_report_lists_every_closed_quantity(world: World) -> None:
    world.apply(
        world.imported(RELIANCE, "BUY", "10", "100", at=T0),
        world.imported(RELIANCE, "BUY", "10", "110", at=T0 + timedelta(days=1)),
        world.imported(RELIANCE, "SELL", "15", "120", at=T0 + timedelta(days=400)),
    )
    report = make_report(world, "PNL")
    assert report["status"] == "READY" and report["row_count"] == 2 and report["simulated"] is False
    assert report["schema"] == "aadhi.report.pnl/v1"
    download = world.client.get(report["download_url"], headers=world.user())
    assert download.status_code == 200 and download.headers["content-type"].startswith("text/csv")
    assert "attachment" in download.headers["content-disposition"]
    assert hashlib.sha256(download.content).hexdigest() == report["content_sha256"]
    header, rows = read_csv(download.text)
    assert (
        header["Account"] == ACCOUNT
        and header["Cost basis"] == "FIFO"
        and header["Simulated"] == "no"
    )
    assert "not a tax determination" in header["Notice"]
    assert [
        (r["quantity"], r["cost"], r["proceeds"], r["gain_or_loss"], r["holding_days"])
        for r in rows
    ] == [
        ("10", "1000", "1200", "200", "400"),
        ("5", "550", "600", "50", "399"),
    ]


@pytest.mark.req("V3-12.05")
def test_a_report_is_a_snapshot_and_json_carries_the_same_rows(world: World) -> None:
    """A report downloaded later is the file that was generated, even after more trades."""
    world.apply(world.imported(RELIANCE, "BUY", "10", "100"))
    report = make_report(world, "TRADES", "JSON")
    first = world.client.get(report["download_url"], headers=world.user()).content
    world.apply(world.imported(RELIANCE, "SELL", "10", "120"))
    assert world.client.get(report["download_url"], headers=world.user()).content == first
    document = models.ReportDocument.model_validate(json.loads(first))
    assert document.report_id == report["report_id"] and len(document.rows) == 1
    assert document.simulated is False and document.schema_ == "aadhi.report.trades/v1"
    later = json.loads(
        world.client.get(
            make_report(world, "TRADES", "JSON")["download_url"], headers=world.user()
        ).content
    )
    assert len(later["rows"]) == 2
    listed = world.get("/v1/reports")["items"]
    assert [r["report_id"] for r in listed][-1] == report["report_id"] and len(listed) == 2
    assert (
        world.get(f"/v1/reports/{report['report_id']}")["content_sha256"]
        == report["content_sha256"]
    )


@pytest.mark.req("V3-12.05")
def test_ledger_and_journal_reports_balance_and_respect_the_period(world: World) -> None:
    world.apply(
        world.imported(RELIANCE, "BUY", "10", "100", at=T0),
        world.imported(RELIANCE, "SELL", "10", "120", at=T0 + timedelta(days=10)),
    )
    for kind in ("LEDGER", "JOURNAL"):
        _, rows = read_csv(
            world.client.get(make_report(world, kind)["download_url"], headers=world.user()).text
        )
        assert len(rows) == 5
        assert sum(D(r["debit"] or "0") for r in rows) == sum(D(r["credit"] or "0") for r in rows)
    window = {"from": "2026-12-30T00:00:00Z", "to": "2027-01-10T00:00:00Z"}
    _, rows = read_csv(
        world.client.get(
            make_report(world, "LEDGER", **window)["download_url"], headers=world.user()
        ).text
    )
    assert len(rows) == 3 and {r["source_id"] for r in rows} == {rows[0]["source_id"]}
    backwards = world.client.post(
        "/v1/reports", headers=world.user() | world.key(),
        json={"kind": "LEDGER", "format": "CSV", "account_id": ACCOUNT, "from": window["to"], "to": window["from"]},
    )  # fmt: skip
    assert backwards.status_code == 422


@pytest.mark.req("V3-12.05", "V3-10.05")
def test_asking_for_a_report_twice_with_one_key_makes_one_report(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "100"))
    headers = world.user() | world.key()
    body = {"kind": "TRADES", "format": "CSV", "account_id": ACCOUNT}
    first = world.client.post("/v1/reports", json=body, headers=headers).json()
    assert world.client.post("/v1/reports", json=body, headers=headers).json() == first
    assert (
        world.client.post("/v1/reports", json=body | {"kind": "PNL"}, headers=headers).status_code
        == 409
    )
    assert len(world.get("/v1/reports")["items"]) == 1


@pytest.mark.req("V3-12.05")
def test_a_report_expires_and_unavailable_kinds_say_so(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "100"))
    report = make_report(world, "TRADES")
    world.clock.advance(hours=25)
    assert world.client.get(report["download_url"], headers=world.user()).status_code == 404
    assert world.get(f"/v1/reports/{report['report_id']}")["download_url"] is None
    for body in ({"kind": "TRADES", "format": "PDF"}, {"kind": "TCA_SUMMARY", "format": "CSV"}):
        refused = world.client.post(
            "/v1/reports", json=body | {"account_id": ACCOUNT}, headers=world.user() | world.key()
        )
        assert refused.status_code == 422 and refused.json()["code"] == "UNSUPPORTED_OPERATION"
    no_account = world.client.post(
        "/v1/reports", json={"kind": "TRADES", "format": "CSV"}, headers=world.user() | world.key()
    )
    assert no_account.status_code == 422


@pytest.mark.req("V3-12.06")
@pytest.mark.parametrize(("kind", "simulated"), [("PAPER", True), ("IMPORTED", False)])
def test_a_report_without_trades_is_labelled_by_its_account(
    world: World, kind: str, simulated: bool
) -> None:
    """The opening balance of a paper account is simulated, before its first trade too."""
    open_account(world, cash="1000" if kind == "PAPER" else None, kind=kind)
    report = make_report(world, "LEDGER", fmt="JSON")
    assert report["simulated"] is simulated
    content = world.client.get(report["download_url"], headers=world.user()).json()
    assert content["simulated"] is simulated


@pytest.mark.req("V3-04.05")
def test_csv_cells_cannot_run_as_spreadsheet_formulas() -> None:
    from aadhi_ledger import reports

    assert [reports._safe(c) for c in ("=SUM(A1)", "+1+1", "@x", "-cmd", "-12.50", "12", "RELIANCE")] == [
        "'=SUM(A1)", "'+1+1", "'@x", "'-cmd", "-12.50", "12", "RELIANCE",
    ]  # fmt: skip


# -- what only the database can prove ---------------------------------------------------------


@pytest.mark.req("V3-12.01", "V3-13.13")
def test_the_database_refuses_to_change_or_unbalance_the_ledger(
    ledger_database: testing.TestDatabase, world: World
) -> None:
    """The service's own database role cannot edit or delete an entry or a trade, cannot
    commit a posting group that does not balance, and sees nothing without a tenant."""
    if world.kind != "postgres":
        return
    world.apply(world.imported(RELIANCE, "BUY", "10", "100"))
    dsn = ledger_database.service_dsn("ledger")
    for statement in (
        "UPDATE ledger.ledger_entries SET amount = amount + 1",
        "DELETE FROM ledger.ledger_entries",
        "TRUNCATE ledger.ledger_entries",
        "UPDATE ledger.trades SET executed_at = now()",
        "DELETE FROM ledger.trades",
    ):
        with psycopg.connect(dsn) as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, false)", [TENANT_A])
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(statement)
    with (
        psycopg.connect(dsn) as conn,
        pytest.raises(psycopg.errors.RaiseException, match="does not balance"),
    ):
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [TENANT_A])
        conn.execute(
            "INSERT INTO ledger.ledger_entries (tenant_id, entry_id, posting_group_id, account_id, "
            "ledger_account, direction, amount, currency, entry) "
            "VALUES (%s, %s, %s, %s, 'cash:INR', 'DEBIT', 5, 'INR', '{}')",
            [TENANT_A, new_id("entry"), new_id("posting_group"), ACCOUNT],
        )
        conn.commit()
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM ledger.ledger_entries").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [TENANT_B])
        assert conn.execute("SELECT count(*) FROM ledger.trades").fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO ledger.accounts (tenant_id, account_id, record) VALUES (%s, %s, '{}')",
                [TENANT_A, ACCOUNT],
            )
