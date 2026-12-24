"""Rebalancing proposals over the API: the real order manager and risk service on a real
database, with the ledger's holdings stood in."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from .conftest import World

URL = "/v1/rebalances/proposal"
R = models.Role


class Desk:
    """A world with a second instrument and an approved mandate over both."""

    def __init__(self, world: World, *, max_capital: str = "100000") -> None:
        self.world, h = world, world.h
        self.first = world.instrument
        self.second = h.market.add("SECOND", bid="49.95", ask="50.05")
        self.strategy = new_id("strategy_version")
        self.admin = h.user(world.tenant, R.TENANT_ADMIN, account=world.account)
        self.officer = h.user(world.tenant, R.RISK_OFFICER, account=world.account)
        self.mandate = self.new_mandate(max_capital=max_capital)

    def new_mandate(self, *, approve: bool = True, max_capital: str = "100000", instruments: list[str] | None = None) -> str:  # fmt: skip
        h, world = self.world.h, self.world
        terms = {
            "account_id": world.account, "strategy_version_ids": [self.strategy],
            "instrument_ids": instruments or [self.first, self.second], "venue_ids": ["PAPER"],
            "mode": "PAPER", "max_capital": {"amount": max_capital, "currency": "INR"},
            "max_loss": {"amount": "5000", "currency": "INR"},
            "time_windows": ["Mon-Sun 00:00-23:59 Asia/Kolkata"],
            "expires_at": (h.clock() + timedelta(days=30)).isoformat(),
        }  # fmt: skip
        made = h.risk_client.post("/v1/mandates", headers=self.admin | h.key(), json=terms)
        assert made.status_code == 201, made.text
        mandate: str = made.json()["mandate_id"]
        if approve:
            ok = h.risk_client.post(f"/v1/mandates/{mandate}/approve", headers=self.officer | h.key())  # fmt: skip
            assert ok.status_code == 200, ok.text
        return mandate

    def body(self, weights: dict[str, str], **changes: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "account_id": self.world.account, "mandate_id": self.mandate,
            "strategy_version_id": self.strategy,
            "targets": [{"instrument_id": i, "weight_pct": w} for i, w in weights.items()],
        }  # fmt: skip
        return base | changes

    def ask(self, weights: dict[str, str], headers: dict[str, str] | None = None, **changes: Any) -> Any:  # fmt: skip
        return self.world.h.client.post(URL, headers=(headers or self.world.trader) | self.world.h.key(), json=self.body(weights, **changes))  # fmt: skip

    def propose(self, weights: dict[str, str], **changes: Any) -> dict[str, Any]:
        answer = self.ask(weights, **changes)
        assert answer.status_code == 200, answer.text
        proposal: dict[str, Any] = answer.json()
        return proposal


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk(world)


def lines(proposal: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {line["instrument_id"]: line for line in proposal["lines"]}


@pytest.mark.req("V3-09.07")
def test_a_proposal_sizes_orders_to_the_weights_inside_the_mandate_and_places_nothing(desk: Desk) -> None:  # fmt: skip
    world = desk.world
    world.h.books.set(world.account, desk.first, "100")  # worth 10,000 at 100
    proposal = desk.propose({desk.first: "40", desk.second: "50"}, capital={"amount": "50000", "currency": "INR"})  # fmt: skip
    assert proposal["simulated"] is True and proposal["mode"] == "PAPER"
    assert proposal["capital"] == {"amount": "50000", "currency": "INR"} and proposal["unallocated_pct"] == "10"  # fmt: skip
    seen = lines(proposal)
    first, second = seen[desk.first], seen[desk.second]
    assert (first["action"], first["quantity"]) == ("BUY", "100")  # 20,000 wanted, 10,000 held
    assert first["current_value"]["amount"] == "10000.00" and first["target_value"]["amount"] == "20000"  # fmt: skip
    assert (second["action"], second["quantity"]) == ("BUY", "500")  # 25,000 at 50
    for line in (first, second):
        assert line["reason_codes"] == [] and line["estimated_notional"]["currency"] == "INR"
        order = line["order"]
        assert order["account_id"] == world.account and order["type"] == "MARKET"
        assert order["side"] == line["action"] and order["quantity"] == line["quantity"]
    # Nothing was stored, reserved or sent.
    assert world.h.rows(world.tenant, "SELECT order_id FROM orders") == [] and world.held() == []
    assert (
        world.h.run(world.h.venue.query(world.account, first["order"]["client_order_id"])) is None
    )
    # A person who agrees submits the order, and risk decides on it again.
    placed = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=second["order"])  # fmt: skip
    assert placed.status_code == 202 and placed.json()["state"] == "FILLED"
    assert placed.json()["simulated"] is True


@pytest.mark.req("V3-09.07")
def test_sales_come_first_and_a_weight_of_zero_sells_the_holding(desk: Desk) -> None:
    world = desk.world
    world.h.books.set(world.account, desk.first, "300")
    proposal = desk.propose({desk.second: "30", desk.first: "0"})
    assert [line["action"] for line in proposal["lines"]] == ["SELL", "BUY"]
    sale = lines(proposal)[desk.first]
    assert sale["quantity"] == "300" and sale["order"]["side"] == "SELL"
    assert lines(proposal)[desk.second]["quantity"] == "600"  # 30,000 of the mandate's 100,000
    # With nothing held, zero is simply no trade.
    world.h.books.set(world.account, desk.first, "0")
    nothing = lines(desk.propose({desk.first: "0"}))[desk.first]
    assert nothing["action"] == "NONE" and nothing["order"] is None and nothing["quantity"] == "0"


@pytest.mark.req("V3-09.07", "V3-09.19")
def test_the_mandate_bounds_the_proposal(desk: Desk) -> None:
    world = desk.world
    assert desk.ask({desk.first: "50"}, capital={"amount": "100001", "currency": "INR"}).status_code == 422  # fmt: skip
    assert desk.ask({desk.first: "50"}, capital={"amount": "1000", "currency": "USD"}).status_code == 422  # fmt: skip
    assert desk.ask({desk.first: "60", desk.second: "50"}).status_code == 422
    assert desk.ask({desk.first: "50"}, strategy_version_id=new_id("strategy_version")).status_code == 409  # fmt: skip
    assert desk.ask({desk.first: "50"}, mandate_id=new_id("mandate")).status_code == 404
    waiting = desk.new_mandate(approve=False)
    assert desk.ask({desk.first: "50"}, mandate_id=waiting).status_code == 409
    revoked = desk.new_mandate()
    world.h.risk_client.post(f"/v1/mandates/{revoked}/revoke", headers=world.trader | world.h.key())
    assert desk.ask({desk.first: "50"}, mandate_id=revoked).status_code == 409
    # An instrument the mandate does not name is listed as blocked, and the rest is proposed.
    outside = world.h.market.add("OUTSIDE")
    proposal = lines(desk.propose({outside: "20", desk.first: "20"}))
    assert proposal[outside]["action"] == "BLOCKED" and proposal[outside]["reason_codes"] == ["INELIGIBLE"]  # fmt: skip
    assert proposal[outside]["order"] is None and proposal[desk.first]["action"] == "BUY"


@pytest.mark.req("V3-09.19")
def test_what_risk_would_refuse_is_blocked_with_its_reasons_and_not_made_smaller(desk: Desk) -> None:  # fmt: skip
    world = desk.world
    # 60,000 in one instrument fits the mandate; risk's own order limit is 100,000 and its
    # position limit 200,000, so that passes. A halt then refuses everything.
    ok = lines(desk.propose({desk.first: "60"}))[desk.first]
    assert ok["action"] == "BUY" and ok["quantity"] == "600"
    halted = world.h.risk_client.post(
        "/v1/risk/halts", headers=world.trader | world.h.key(),
        json={"scope": "ACCOUNT", "scope_id": world.account, "reason": "stop"},
    )  # fmt: skip
    assert halted.status_code == 201
    blocked = lines(desk.propose({desk.first: "60"}))[desk.first]
    assert blocked["action"] == "BLOCKED" and blocked["reason_codes"] == ["HALTED"]
    assert (
        blocked["order"] is None and blocked["quantity"] == "0" and "kill_switch" in blocked["note"]
    )


@pytest.mark.req("V3-09.19")
def test_a_proposal_is_never_larger_than_the_hard_limits_allow(database: Any) -> None:
    from aadhi_oms.testing import OmsHarness

    harness = OmsHarness(database)
    desk = Desk(World(harness, max_order_notional="20000"))
    line = lines(desk.propose({desk.first: "60"}))[desk.first]
    assert line["action"] == "BLOCKED" and line["reason_codes"] == ["RISK_LIMIT"]
    assert "max_order_notional" in line["note"] and line["order"] is None
    small = lines(desk.propose({desk.first: "10"}))[desk.first]
    assert small["action"] == "BUY" and small["quantity"] == "100"
    harness.pump()


@pytest.mark.req("V3-09.07")
def test_without_a_price_or_the_ledger_nothing_is_guessed(desk: Desk) -> None:
    world = desk.world
    world.h.market.stale.add(desk.second)
    proposal = lines(desk.propose({desk.first: "10", desk.second: "10"}))
    assert proposal[desk.second]["action"] == "BLOCKED" and proposal[desk.second]["reason_codes"] == ["STALE_DATA"]  # fmt: skip
    assert (
        proposal[desk.second]["current_value"] is None and proposal[desk.first]["action"] == "BUY"
    )
    world.h.books.down = True
    assert desk.ask({desk.first: "10"}).status_code == 503
    world.h.books.down = False
    world.h.to_risk.down = True
    assert desk.ask({desk.first: "10"}).status_code == 503


@pytest.mark.req("V3-09.07")
def test_only_someone_who_may_trade_the_account_gets_a_proposal(desk: Desk) -> None:
    world = desk.world
    assert (
        world.h.client.post(
            URL, headers=world.h.key(), json=desk.body({desk.first: "10"})
        ).status_code
        == 401
    )
    stranger = world.h.user(world.tenant, account=new_id("account"))
    assert desk.ask({desk.first: "10"}, headers=stranger).status_code == 403
    viewer = world.h.user(world.tenant, R.RESEARCHER, account=world.account)
    assert desk.ask({desk.first: "10"}, headers=viewer).status_code == 403
    elsewhere = world.h.user(new_id("tenant"), account=world.account)
    assert desk.ask({desk.first: "10"}, headers=elsewhere).status_code == 404
    # A tenant cannot be named in the request.
    assert desk.ask({desk.first: "10"}, tenant_id=world.tenant).status_code == 422
