"""The arbitrage estimate.

Evidence for V3-09.06: an executable opportunity estimate from depth, venue balances, fees
and failure likelihood. It is an estimate only; nothing here places an order.
"""

from __future__ import annotations

import pathlib
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.main import SERVICE, create_app
from aadhi_research.voro import arbitrage
from aadhi_research.voro.arbitrage import ArbitrageService
from aadhi_research.voro.calibration import InMemoryCalibrationStore
from aadhi_research.voro.costs import PAPER_SCHEDULE, CostInput, ScheduleBook, estimate_costs
from aadhi_research.voro.learning import Cohort, Observation
from aadhi_research.voro.ports import InMemoryCandidateStore, UnconfiguredPassport
from aadhi_research.voro.service import VoroService
from aadhi_sdk import conformance
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.06"), pytest.mark.at("AT-13")]

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
PAPER = Cohort("PAPER", "EQUITY", "INR")
BOOK = ScheduleBook()


def instrument(venue: str = "SIM-A", **more: Any) -> models.Instrument:
    return models.Instrument.model_validate(
        {
            "instrument_id": new_id("instrument"), "symbol": "TEST", "venue": venue,
            "asset_class": "EQUITY", "quote_currency": "INR", "tick_size": "0.05",
            "lot_size": "1", "status": "ACTIVE", "data_source": "SYNTHETIC", **more,
        }
    )  # fmt: skip


def quote(
    item: models.Instrument, best_bid: str, best_ask: str, size: str = "500", **more: Any
) -> models.Quote:
    return models.Quote.model_validate(
        {
            "instrument_id": item.instrument_id, "bid": best_bid, "ask": best_ask,
            "bid_size": size, "ask_size": size, "currency": item.quote_currency, "as_of": NOW,
            "received_at": NOW, "stale": False, "data_source": item.data_source.value,
            "sequence": 1, **more,
        }
    )  # fmt: skip


def order(intended: int = 100, executed: int = 100, days_ago: int = 1) -> Observation:
    return Observation(
        cohort=PAPER, side="BUY", turnover=Decimal(100000),
        executed_at=NOW - timedelta(days=days_ago), cost_model_version=PAPER_SCHEDULE.version,
        expected_explicit=None, actual_explicit=None, expected_slippage=None,
        actual_slippage=None, intended_quantity=Decimal(intended),
        executed_quantity=Decimal(executed), simulated=True,
    )  # fmt: skip


NO_HISTORY = arbitrage.shortfall([])


def run(
    buy_quote: tuple[str, str] | None = ("999.50", "1000.50"),
    sell_quote: tuple[str, str] | None = ("1019.50", "1020.50"),
    *,
    quantity: str = "100",
    size: str = "500",
    buy: models.Instrument | None = None,
    sell: models.Instrument | None = None,
    shortfalls: tuple[dict[str, Any], dict[str, Any]] = (NO_HISTORY, NO_HISTORY),
    venues: tuple[str | None, str | None] = ("PAPER", "PAPER"),
    **more: Any,
) -> dict[str, Any]:
    buy, sell = buy or instrument("SIM-A"), sell or instrument("SIM-B")
    return arbitrage.estimate(
        buy=buy, sell=sell,
        buy_quote=quote(buy, *buy_quote, size, **more.pop("buy_more", {})) if buy_quote else None,
        sell_quote=quote(sell, *sell_quote, size, **more.pop("sell_more", {})) if sell_quote else None,
        quantity=Decimal(quantity), buy_cash=more.pop("buy_cash", None),
        sell_quantity=more.pop("sell_quantity", None), venues=venues, schedules=BOOK,
        shortfalls=shortfalls, now=NOW,
    )  # fmt: skip


# -- the estimate --------------------------------------------------------------------------


def test_the_edge_is_the_gap_between_the_mids_less_each_leg_s_costs() -> None:
    answer = run()
    assert answer["executable"] is True and answer["reasons"] == []
    assert answer["executable_quantity"] == "100" and answer["limited_by"] == []
    # Mids are 1000 and 1020: 20 a share on 100 shares.
    assert answer["gross_edge"] == {"amount": "2000.00", "currency": "INR"}
    legs = answer["legs"]
    assert [leg["side"] for leg in legs] == ["BUY", "SELL"]
    assert (legs[0]["price"], legs[1]["price"]) == ("1000.50", "1019.50")
    # Each leg is costed one way by VORO's own cost model, at the simulated venue.
    for leg, (side, bid, ask) in zip(legs, (("BUY", "999.50", "1000.50"), ("SELL", "1019.50", "1020.50")), strict=True):  # fmt: skip
        own = estimate_costs(
            CostInput(
                side=side, quantity=Decimal(100), multiplier=Decimal(1), currency="INR",
                asset_class="EQUITY", bid=Decimal(bid), ask=Decimal(ask),
                bid_size=Decimal(500), ask_size=Decimal(500), round_trip=False,
            ),
            PAPER_SCHEDULE,
        )  # fmt: skip
        assert leg["costs"] == own.to_wire() and leg["venue_id"] == "PAPER"
        assert leg["fee_schedule_version"] == PAPER_SCHEDULE.version
        assert leg["cost_basis"] == PAPER_SCHEDULE.basis
    total = Decimal(legs[0]["costs"]["total"]) + Decimal(legs[1]["costs"]["total"])
    assert Decimal(answer["costs"]["amount"]) == total > 0
    assert Decimal(answer["net_edge"]["amount"]) == Decimal(2000) - total
    assert answer["rules_version"] == arbitrage.RULES and answer["statement"] == arbitrage.STATEMENT
    assert answer["simulated"] is True and answer["balance_source"] == "NOT_GIVEN"
    assert answer["failed_leg"] is None, "no history, so no likelihood is made up"


def test_a_gap_smaller_than_the_costs_is_not_executable() -> None:
    answer = run(sell_quote=("1000.00", "1001.00"))
    assert answer["executable"] is False and answer["reasons"] == ["COST_EXCEEDS_EDGE"]
    assert Decimal(answer["net_edge"]["amount"]) < 0 < Decimal(answer["costs"]["amount"])


def test_the_size_is_cut_to_the_touch_and_to_the_stated_balances() -> None:
    thin = run(quantity="800")
    assert thin["executable_quantity"] == "500"
    assert thin["limited_by"] == ["DEPTH_BUY", "DEPTH_SELL"]
    assert thin["requested_quantity"] == "800"
    # Cash for 49.97 shares at the ask buys 49; the holding allows 60.
    stated = run(buy_cash=Decimal("50000"), sell_quantity=Decimal(60))
    assert stated["executable_quantity"] == "49" and stated["limited_by"] == ["BUY_CASH", "SELL_QUANTITY"]  # fmt: skip
    assert stated["balance_source"] == "STATED_BY_CALLER"
    assert stated["gross_edge"]["amount"] == "980.00"
    held = run(sell_quantity=Decimal(30))
    assert held["executable_quantity"] == "30" and held["limited_by"] == ["SELL_QUANTITY"]
    nothing = run(buy_cash=Decimal("500"))
    assert nothing["executable"] is False and nothing["reasons"] == ["INSUFFICIENT_BALANCE"]
    assert nothing["executable_quantity"] == "0" and nothing["net_edge"] is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"buy_more": {"stale": True}}, "STALE_DATA"),
        ({"sell_more": {"stale": True}}, "STALE_DATA"),
        ({"buy_quote": None}, "INCOMPLETE_EVIDENCE"),
        ({"buy_more": {"ask_size": None}}, "INCOMPLETE_EVIDENCE"),
        ({"sell_more": {"bid": None}}, "INCOMPLETE_EVIDENCE"),
        ({"sell": instrument("SIM-B", quote_currency="USD")}, "CURRENCY_MISMATCH"),
        ({"sell": instrument("SIM-B", asset_class="CRYPTO_SPOT")}, "INSTRUMENT_MISMATCH"),
        ({"buy": instrument("SIM-A", status="SUSPENDED")}, "INELIGIBLE"),
        ({"venues": ("PAPER", None)}, "NO_FEE_SCHEDULE"),
    ],
)
def test_nothing_is_estimated_from_what_cannot_be_trusted(
    changes: dict[str, Any], reason: str
) -> None:
    answer = run(**changes)
    assert answer["executable"] is False and answer["reasons"] == [reason]
    assert answer["gross_edge"] is None and answer["net_edge"] is None and answer["costs"] is None


def test_the_failed_leg_likelihood_comes_from_the_workspace_s_own_orders() -> None:
    # 8 of 40 orders filled short.
    seen = arbitrage.shortfall([order(100, 60) for _ in range(8)] + [order() for _ in range(32)])
    assert seen["observations"] == 40 and seen["likelihood"] == "0.2000"
    assert Decimal(seen["low"]) < Decimal("0.2") < Decimal(seen["high"])
    assert seen["reason"] is None and seen["simulated"] is True
    few = arbitrage.shortfall([order(100, 60) for _ in range(arbitrage.MIN_ORDERS - 1)])
    assert few["likelihood"] is None and few["reason"] == "NOT_ENOUGH_DATA"
    never = arbitrage.shortfall([order() for _ in range(40)])
    assert never["likelihood"] == "0.0000" and Decimal(never["high"]) > 0, "never seen is not never"
    # Either leg may fall short: 1 - 0.8 * 0.8, the legs taken as independent.
    both = run(shortfalls=(seen, seen))
    assert both["failed_leg"]["likelihood"] == "0.3600"
    assert both["failed_leg"]["basis"] == "INDEPENDENT_LEGS"
    assert Decimal(both["failed_leg"]["high"]) > Decimal("0.36")
    # One leg without history: no combined figure.
    assert run(shortfalls=(seen, few))["failed_leg"] is None


@settings(max_examples=60, deadline=None)
@given(
    st.integers(min_value=1, max_value=2000),
    st.integers(min_value=1, max_value=1500),
    st.decimals(min_value=1, max_value=200000, places=2),
    st.integers(min_value=0, max_value=1500),
)
def test_the_executable_size_never_exceeds_any_limit(
    asked: int, size: int, cash: Decimal, held: int
) -> None:
    answer = run(quantity=str(asked), size=str(size), buy_cash=cash, sell_quantity=Decimal(held))
    done = Decimal(answer["executable_quantity"])
    assert 0 <= done <= min(asked, size, held)
    assert done * Decimal("1000.50") <= cash
    if answer["net_edge"] is not None:
        net, gross, costs = (Decimal(answer[k]["amount"]) for k in ("net_edge", "gross_edge", "costs"))  # fmt: skip
        assert net == gross - costs and costs > 0
        assert answer["executable"] is (net > 0)


@settings(max_examples=40, deadline=None)
@given(st.integers(min_value=0, max_value=60), st.integers(min_value=30, max_value=60))
def test_a_likelihood_is_a_share_inside_its_range(short: int, n: int) -> None:
    short = min(short, n)
    seen = arbitrage.shortfall([order(100, 50) for _ in range(short)] + [order() for _ in range(n - short)])  # fmt: skip
    low, share, high = (Decimal(seen[k]) for k in ("low", "likelihood", "high"))
    assert 0 <= low <= share <= high <= 1


# -- the operation -------------------------------------------------------------------------


class Tokens:
    def __init__(self) -> None:
        self.tenant, self.other = new_id("tenant"), new_id("tenant")
        self.callers: dict[str, dict[str, Any]] = {
            "trader": {"roles": ["RETAIL_TRADER"]},
            "unlicensed": {"roles": ["RETAIL_TRADER"]},
            "outsider": {"roles": ["RETAIL_TRADER"], "tenant_id": self.other},
            "bot": {"actor_type": "SERVICE", "scopes": ["service:oms"]},
        }

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "sub": new_id("user"), "roles": [], "mfa": True, "mode_ceiling": "PAPER",
            "actor_type": "USER", "tenant_id": self.tenant,
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class Market:
    """Stands in for the market data service."""

    def __init__(self) -> None:
        self.instruments: dict[str, models.Instrument] = {}
        self.quotes_of: dict[str, models.Quote] = {}
        self.asked: list[str] = []
        self.down = False

    def add(self, bid: str, ask: str, venue: str = "SIM-A", **more: Any) -> str:
        item = instrument(venue, **more)
        self.instruments[item.instrument_id] = item
        self.quotes_of[item.instrument_id] = quote(item, bid, ask)
        return item.instrument_id

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        self.asked.append(token)
        if self.down:
            raise ApiError.dependency_unavailable("The market data service")
        if token == "unlicensed":
            raise ApiError.forbidden("You do not have access to this market data.")
        if instrument_id not in self.instruments:
            raise ApiError.not_found("Instrument")
        return self.instruments[instrument_id]

    async def quotes(self, token: str, instrument_ids: Any) -> dict[str, models.Quote]:
        self.asked.append(token)
        return {i: self.quotes_of[i] for i in instrument_ids if i in self.quotes_of}


class World:
    def __init__(self) -> None:
        self.tokens = Tokens()
        self.market = Market()
        self.orders = InMemoryCalibrationStore()
        self.buy = self.market.add("999.50", "1000.50")
        self.sell = self.market.add("1019.50", "1020.50", "SIM-B")
        self.client = TestClient(
            create_app(
                voro=VoroService(InMemoryCandidateStore(), UnconfiguredPassport()),
                arbitrage=ArbitrageService(self.market, self.orders, clock=lambda: NOW),
                token_verifier=self.tokens,
            )
        )
        self._n = 0

    def ask(self, token: str = "trader", **changes: Any) -> Any:
        self._n += 1
        body = {"buy_instrument_id": self.buy, "sell_instrument_id": self.sell, "quantity": "100"}
        return self.client.post(
            "/v1/arbitrage/estimates", json={**body, **changes},
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"arbitrage-key-{self._n:06d}"},
        )  # fmt: skip

    async def fills(self, tenant: str, short: int, full: int, days_ago: int = 1) -> None:
        for n in range(short + full):
            executed = 60 if n < short else 100
            assert await self.orders.add(
                tenant, new_id("tca"), None, order(100, executed, days_ago)
            )


@pytest.fixture
def world() -> World:
    return World()


def test_the_operation_is_in_the_contract_and_answers_with_an_estimate(world: World) -> None:
    built = {op.operation_id for op in conformance.implemented_operations(create_app(), SERVICE)}
    assert "estimateArbitrage" in built
    response = world.ask(buy_cash={"amount": "50000", "currency": "INR"}, sell_quantity="60")
    assert response.status_code == 200, response.text
    body = response.json()
    models.ArbitrageEstimate.model_validate(body)
    assert body["executable"] is True and body["executable_quantity"] == "49"
    assert body["as_of"] == "2026-12-23T12:00:00Z" and body["simulated"] is True
    assert [leg["venue_id"] for leg in body["legs"]] == ["PAPER", "PAPER"]
    assert body["legs"][0]["fill_shortfall"]["reason"] == "NOT_ENOUGH_DATA"
    # Quotes are read with the caller's own token.
    assert set(world.market.asked) == {"trader"}


async def test_the_likelihood_uses_only_this_workspace_s_recent_orders(world: World) -> None:
    await world.fills(world.tokens.tenant, short=4, full=36)
    await world.fills(world.tokens.other, short=40, full=0)
    await world.fills(world.tokens.tenant, short=40, full=0, days_ago=45)  # too long ago
    body = world.ask().json()
    for leg in body["legs"]:
        assert leg["fill_shortfall"]["observations"] == 40
        assert leg["fill_shortfall"]["likelihood"] == "0.1000"
    assert body["failed_leg"]["likelihood"] == "0.1900"
    assert world.ask("outsider").json()["legs"][0]["fill_shortfall"]["likelihood"] == "1.0000"


def test_an_instrument_of_a_market_without_a_schedule_is_not_costed(world: World) -> None:
    licensed = world.market.add("1019.50", "1020.50", "LSE", data_source="LICENSED")
    body = world.ask(sell_instrument_id=licensed).json()
    assert body["executable"] is False and body["reasons"] == ["NO_FEE_SCHEDULE"]
    assert body["legs"][1]["venue_id"] is None and body["net_edge"] is None


def test_it_is_for_people_and_refuses_what_makes_no_sense(world: World) -> None:
    assert world.ask("bot").status_code == 403
    assert world.ask("unlicensed").status_code == 403
    unsigned = {"Idempotency-Key": "arbitrage-key-unsigned"}
    assert (
        world.client.post("/v1/arbitrage/estimates", json={}, headers=unsigned).status_code == 401
    )
    assert world.ask(sell_instrument_id=world.buy).status_code == 422
    assert world.ask(quantity="0").status_code == 422
    assert world.ask(quantity="-5").status_code == 422
    assert world.ask(buy_instrument_id=new_id("instrument")).status_code == 404
    assert world.ask(buy_cash={"amount": "5", "currency": "USD"}).status_code == 422
    assert world.ask(mode="LIVE").status_code == 422
    assert world.ask(tenant_id=world.tokens.other).status_code == 422
    world.market.down = True
    assert world.ask().status_code == 503


def test_an_estimate_places_nothing(world: World) -> None:
    """The estimate has no order manager, risk service or Passport to call: the module
    imports none of them and the service holds only quotes and past orders."""
    source = pathlib.Path(arbitrage.__file__).read_text(encoding="utf-8")
    for name in ("oms", "aadhi_sdk.events", "PassportPort", "submit(", "adapters"):
        assert name not in source, name
    assert world.ask().status_code == 200
