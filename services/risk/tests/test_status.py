"""Today's loss against the limits, read by a person, from the figures a decision uses."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from aadhi_contracts import models
from aadhi_risk import engine
from aadhi_risk.status import standing
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import World, failed
from .test_engine import ACCOUNT_FACTS, LIMITS, inputs

R = models.Role
D = Decimal


def status(world: World, headers: dict[str, str] | None = None, account: str | None = None) -> dict:  # type: ignore[type-arg]
    response = world.client.get(f"/v1/risk/status/{account or world.account}", headers=headers or world.trader)  # fmt: skip
    assert response.status_code == 200, response.text
    body: dict = response.json()  # type: ignore[type-arg]
    return body


@pytest.mark.req("V3-11.07")
def test_the_status_shows_the_days_loss_from_the_figures_risk_refuses_on(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="5")
    assert world.reserve(quantity="1")["outcome"] == "APPROVED"  # risk has seen 1,000,000
    flat = status(world)
    assert flat["state"] == "OK" and flat["unknown_reason"] is None and flat["simulated"] is True
    assert flat["daily_loss"] == flat["day_pnl"] == {"amount": "0", "currency": "INR"}
    assert flat["max_daily_loss"] == {"amount": "10000", "currency": "INR"}
    assert flat["max_drawdown_pct"] == "5" and flat["drawdown_pct"] == "0.0000"
    assert flat["time_zone"] == "Asia/Kolkata" and flat["policy_version"] == 1
    # The risk day begins at midnight in India, which is 18:30 the evening before in UTC.
    began = datetime.fromisoformat(flat["day_start"])
    assert (began.hour, began.minute) == (18, 30) and began.utcoffset() == timedelta(0)
    assert timedelta(0) <= world.h.clock() - began < timedelta(days=1)

    world.h.portfolio.set(world.account, "992000")
    near = status(world)
    assert near["state"] == "NEAR_LIMIT"
    assert near["daily_loss"]["amount"] == "8000" and near["day_pnl"]["amount"] == "-8000"
    assert near["day_start_equity"]["amount"] == "1000000" and near["equity"]["amount"] == "992000"
    assert near["drawdown_pct"] == "0.8000"
    assert world.reserve(quantity="1")["outcome"] == "APPROVED"  # not refused yet

    world.h.portfolio.set(world.account, "990000")
    reached = status(world)
    assert reached["state"] == "REACHED" and reached["daily_loss"]["amount"] == "10000"
    refused = world.reserve(quantity="1")
    assert failed(refused) == {"max_daily_loss"}
    shown = {c["check"]: c for c in refused["checks"]}["max_daily_loss"]
    assert shown["observed"] == reached["daily_loss"]["amount"] and shown["limit"] == reached["max_daily_loss"]["amount"]  # fmt: skip

    # A day that is up shows no loss, and the gain is in the signed figure.
    world.h.portfolio.set(world.account, "1004000")
    up = status(world)
    assert up["state"] == "OK" and up["daily_loss"]["amount"] == "0" and up["day_pnl"]["amount"] == "4000"  # fmt: skip


@pytest.mark.req("V3-11.07")
def test_the_fall_from_the_peak_alone_can_reach_the_limit(world: World) -> None:
    world.set_policy(max_daily_loss="20000", max_drawdown_pct="5")
    world.reserve(quantity="1")
    world.h.clock.advance(days=1)
    world.h.portfolio.set(world.account, "960000")
    world.reserve(quantity="1")  # a new day starts from 1,000,000; the peak stays
    world.h.clock.advance(days=1)
    world.h.portfolio.set(world.account, "950000")
    fallen = status(world)
    assert fallen["daily_loss"]["amount"] == "10000" and fallen["drawdown_pct"] == "5.0000"
    assert fallen["state"] == "REACHED"
    assert "max_drawdown_pct" in failed(world.reserve(quantity="1"))


@pytest.mark.req("V3-11.07")
def test_reading_the_status_changes_nothing(world: World) -> None:
    world.set_policy()
    world.reserve(quantity="1")
    before = world.sql("SELECT risk_day, day_start_equity, peak_equity, last_equity, updated_at FROM account_books WHERE account_id = %s", [world.account])  # fmt: skip
    world.h.clock.advance(days=2)
    world.h.portfolio.set(world.account, "1200000")
    assert status(world)["equity"]["amount"] == "1200000"
    after = world.sql("SELECT risk_day, day_start_equity, peak_equity, last_equity, updated_at FROM account_books WHERE account_id = %s", [world.account])  # fmt: skip
    assert before == after
    # An account risk has never decided for has no book yet, and reading makes none.
    fresh = new_id("account")
    world.h.portfolio.set(fresh, "500000")
    world.set_policy(account=fresh)
    overseer = world.officer
    first = status(world, overseer, fresh)
    assert first["state"] == "OK" and first["daily_loss"]["amount"] == "0"
    assert first["day_start_equity"]["amount"] == "500000"
    assert world.sql("SELECT day_start_equity FROM account_books WHERE account_id = %s", [fresh]) in ([], [(None,)])  # fmt: skip


@pytest.mark.req("V3-11.07")
def test_what_cannot_be_known_is_said_and_never_shown_as_zero(world: World) -> None:
    world.set_policy()
    world.h.portfolio.down = True
    unknown = status(world)
    assert (
        unknown["state"] == "UNKNOWN" and unknown["unknown_reason"] == "ACCOUNT_VALUE_UNAVAILABLE"
    )
    for name in ("daily_loss", "day_pnl", "equity", "day_start_equity", "drawdown_pct"):
        assert unknown[name] is None
    assert unknown["max_daily_loss"]["amount"] == "20000" and unknown["simulated"] is True
    assert "account_state" in failed(world.reserve(quantity="1"))  # and risk refuses meanwhile
    world.h.portfolio.down = False
    world.h.portfolio.set(world.account, "1000000", currency="USD")
    foreign = status(world)
    assert foreign["state"] == "UNKNOWN" and foreign["unknown_reason"] == "CURRENCY_NOT_SUPPORTED"
    assert foreign["daily_loss"] is None


@pytest.mark.req("V3-11.07")
def test_only_those_who_may_see_the_account_read_its_status(world: World) -> None:
    url = f"/v1/risk/status/{world.account}"
    assert world.client.get(url, headers=world.trader).status_code == 404  # no limits set yet
    world.set_policy()
    assert world.client.get(url, headers=world.trader).status_code == 200
    assert world.client.get(url, headers=world.officer).status_code == 200
    assert world.client.get(url).status_code == 401
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    assert world.client.get(url, headers=stranger).status_code == 404
    elsewhere = world.h.user(new_id("tenant"), R.RISK_OFFICER)
    assert world.client.get(url, headers=elsewhere).status_code == 404
    assert world.client.get("/v1/risk/status/not-an-id", headers=world.trader).status_code == 404


@pytest.mark.req("V3-11.07")
@settings(max_examples=300, deadline=None)
@given(
    equity=st.integers(min_value=1, max_value=2_000_000),
    day_start=st.integers(min_value=1, max_value=2_000_000),
    above_peak=st.integers(min_value=0, max_value=500_000),
)
def test_the_status_reads_reached_exactly_when_the_engine_refuses_for_a_loss(equity: int, day_start: int, above_peak: int) -> None:  # fmt: skip
    account = replace(ACCOUNT_FACTS, equity=D(equity), day_start_equity=D(day_start), peak_equity=D(max(equity, day_start) + above_peak))  # fmt: skip
    verdict = engine.evaluate(inputs(account=account))
    refused = {c.name for c in verdict.checks if not c.passed} & {"max_daily_loss", "max_drawdown_pct"}  # fmt: skip
    assert (standing(account, LIMITS) == "REACHED") is bool(refused)
