"""AT-22, cost analysis: costs against an independent second calculation.

The real import, data and cost-analysis applications run together, with really signed
tokens. A Zerodha tradebook is uploaded and confirmed through the import service and its
events are handed to cost analysis as the outbox relay hands them. Paper orders and fills
are delivered as the order manager announces them, and their benchmarks come from the data
service's simulated market. The stores are in memory here; the same behaviour on PostgreSQL
is in ``services/tca/tests``.

The second calculation is written in this file from the formulas of Version 3.0 section
28.2 and the broker's published rates, in exact fractions, using none of the service's code.
"""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

import httpx
import pytest
from aadhi_contracts import models, topics
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress.main import create_app as create_ingress_app
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.store import MemoryStore as ImportStore
from aadhi_sdk import testing
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_tca.main import create_app as create_tca_app
from aadhi_tca.ports import DataServiceMarket
from fastapi.testclient import TestClient

D, F = Decimal, Fraction
TENANT, IMPORTED, PAPER = new_id("tenant"), new_id("account"), new_id("account")
# A Tuesday. 10:15:30 in Mumbai, inside the simulated exchange's session.
ARRIVAL = datetime(2026, 12, 15, 4, 45, 30, tzinfo=UTC)
HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
# RELIANCE on NSE: 10 bought on 3 November and 12 sold on 20 November: both delivery.
# TCS on NSE on 4 November: 4 bought and 3 sold the same day, so 3 of each side are intraday.
# SBIN on BSE: one order of 100 filled in two trades.
TRADEBOOK = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-20,NSE,EQ,EQ,sell,false,12,2450.25,75200001,1100000012399999,2026-11-20T14:15:00
TCS,INE467B01029,2026-11-04,NSE,EQ,EQ,buy,false,4,3890.05,2200431,1730707200000000123,2026-11-04T11:29:59
TCS,INE467B01029,2026-11-04,NSE,EQ,EQ,sell,false,3,3901,2200999,1730707200000000789,2026-11-04T14:00:00
SBIN,INE062A01020,2026-11-06,BSE,EQ,EQ,buy,false,40,812.4,3300111,1730707200000000456,2026-11-06T09:45:00
SBIN,INE062A01020,2026-11-06,BSE,EQ,EQ,buy,false,60,812.9,3300112,1730707200000000456,2026-11-06T09:45:03
""".encode()


# -- the second calculation ----------------------------------------------------------------


def paisa(value: Fraction) -> Decimal:
    return (D(value.numerator) / D(value.denominator)).quantize(D("0.01"), rounding=ROUND_HALF_UP)


def second_charges(
    side: str, exchange: str, delivery: Fraction, intraday: Fraction, depository: bool
) -> dict[str, Decimal]:
    """Zerodha's equity charges as its charges page stated them on 23 December 2026."""
    brokerage = min(intraday * F(3, 10000), F(20))
    transaction = (delivery + intraday) * (F(307, 10**7) if exchange == "NSE" else F(375, 10**7))
    sebi = (delivery + intraday) * F(10, 10**7)
    dp = F(13) if depository and side == "SELL" else F(0)
    stt = delivery * F(1, 1000) + (intraday * F(25, 100000) if side == "SELL" else 0)
    stamp = delivery * F(15, 100000) + intraday * F(3, 100000) if side == "BUY" else F(0)
    gst = (brokerage + transaction + sebi + dp) * F(18, 100)
    parts = {
        "brokerage": paisa(brokerage), "exchange_fees": paisa(transaction),
        "taxes": paisa(stt + gst), "stamp_duty": paisa(stamp), "regulatory_fees": paisa(sebi),
        "depository": paisa(dp),
    }  # fmt: skip
    return parts | {"total": sum(parts.values(), D(0))}


def second_shortfall(
    side: str, intended: str, fills: list[tuple[str, str]], reference: Decimal,
    horizon: Decimal | None, fees: str,
) -> tuple[Fraction, Fraction, Fraction, Fraction]:  # fmt: skip
    """(slippage, opportunity cost, shortfall, bps): positive is adverse."""
    sign = 1 if side == "BUY" else -1
    slippage = sum((sign * F(q) * (F(p) - F(reference)) for q, p in fills), F(0))
    unfilled = F(intended) - sum((F(q) for q, _ in fills), F(0))
    opportunity = (
        sign * unfilled * (F(horizon if horizon is not None else reference) - F(reference))
    )
    total = slippage + opportunity + F(fees)
    return slippage, opportunity, total, total / (F(intended) * F(reference)) * 10000


# -- the platform ----------------------------------------------------------------------------


class Platform:
    """The import, data and cost-analysis services wired together as they are deployed."""

    def __init__(self) -> None:
        self.tokens = testing.TokenFactory()
        verifier = self.tokens.verifier()
        self.data = create_data_app(token_verifier=verifier)

        def data_client() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.data), base_url="http://data"
            )

        self.import_store = ImportStore()
        self.ingress = TestClient(
            create_ingress_app(
                token_verifier=verifier, store=self.import_store,
                resolver=DataServiceResolver(data_client()),
            )
        )  # fmt: skip
        self.tca = TestClient(
            create_tca_app(token_verifier=verifier, market=DataServiceMarket(data_client()))
        )
        self.market = TestClient(self.data)
        self._n = 0

    def user(self) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=TENANT, roles=[models.Role.RETAIL_TRADER], account_ids=[IMPORTED, PAPER]
        )
        return {"Authorization": f"Bearer {token}"}

    def service(self, name: str) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=TENANT, actor_type="SERVICE", scopes=[f"service:{name}"]
        )
        return {"Authorization": f"Bearer {token}"}

    def key(self) -> dict[str, str]:
        self._n += 1
        return {"Idempotency-Key": f"at22-key-{self._n:012d}"}

    def import_tradebook(self, data: bytes) -> dict[str, dict[str, Any]]:
        """Upload, confirm and relay. Returns the imported trades by the broker's trade ID."""
        uploaded = self.ingress.post(
            "/v1/imports", data={"account_id": IMPORTED, "source": "ZERODHA_TRADEBOOK_CSV"},
            files={"file": ("tradebook.csv", io.BytesIO(data))}, headers=self.user() | self.key(),
        )  # fmt: skip
        assert uploaded.status_code == 201, uploaded.text
        confirmed = self.ingress.post(
            f"/v1/imports/{uploaded.json()['import_id']}/confirm", headers=self.user() | self.key()
        )
        assert confirmed.status_code == 200, confirmed.text

        async def read() -> list[models.EventEnvelope]:
            async with self.import_store.transaction(TENANT) as tx:
                return await tx.list_events()

        events = asyncio.run(read())
        # The relay hands events over one at a time, in the order they were written.
        for event in events:
            self.deliver("ingress", event)
        return {
            e.payload["broker_trade_id"]: e.payload
            for e in events
            if e.event_type == "import.trade/v1"
        }

    def deliver(self, owner: str, *events: models.EventEnvelope) -> dict[str, Any]:
        response = self.tca.post(
            "/internal/v1/tca/events", json={"events": [e.to_wire() for e in events]},
            headers=self.service(owner) | self.key(),
        )  # fmt: skip
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    def read(self, path: str, **params: Any) -> Any:
        response = self.tca.get(path, params=params, headers=self.user())
        assert response.status_code == 200, response.text
        return response.json()

    def instrument(self, venue: str, symbol: str) -> models.Instrument:
        page = self.market.get(
            "/v1/markets/instruments", params={"venue": venue, "q": symbol}, headers=self.user()
        ).json()
        return next(
            models.Instrument.model_validate(i) for i in page["items"] if i["symbol"] == symbol
        )

    def last_price_before(self, instrument_id: str, moment: datetime) -> Decimal:
        """The benchmark, looked up by the test itself: the close of the last complete
        one-minute candle before the moment."""
        minute = moment.replace(second=0, microsecond=0)
        page = self.market.get(
            "/v1/markets/candles",
            params={
                "instrument_id": instrument_id, "interval": "1m",
                "from": (minute - timedelta(minutes=5)).isoformat(), "to": minute.isoformat(),
            },
            headers=self.user(),
        ).json()  # fmt: skip
        last = max(page["items"], key=lambda c: c["start"])
        assert datetime.fromisoformat(last["start"].replace("Z", "+00:00")) == minute - timedelta(minutes=1)  # fmt: skip
        return D(last["close"])

    def order(
        self, instrument: models.Instrument, side: str, quantity: str, *, state: str,
        filled: str = "0", sequence: int, order_id: str, updated: datetime = ARRIVAL,
    ) -> models.EventEnvelope:  # fmt: skip
        payload = models.Order.model_validate(
            {
                "order_id": order_id, "account_id": PAPER,
                "intent": {
                    "intent_id": new_id("intent"), "tenant_id": TENANT, "account_id": PAPER,
                    "instrument_id": instrument.instrument_id, "side": side, "type": "MARKET",
                    "quantity": quantity, "time_in_force": "DAY", "client_order_id": order_id,
                    "source": "MANUAL", "mode": "PAPER", "decision_time": ARRIVAL,
                    "expires_at": ARRIVAL + timedelta(hours=5), "intent_hash": "c" * 64,
                },
                "state": state, "filled_quantity": filled,
                "remaining_quantity": str(D(quantity) - D(filled)), "venue": "PAPER",
                "created_at": ARRIVAL, "updated_at": updated, "state_sequence": sequence,
                "mode": "PAPER", "simulated": True,
            }
        )  # fmt: skip
        return new_event(topics.ORDER_STATE_V1, payload, producer="oms", tenant_id=TENANT,
                         correlation_id=order_id, sequence=sequence)  # fmt: skip

    def fill(
        self, order_id: str, instrument: models.Instrument, side: str, quantity: str, price: str,
        n: int, **fees: str,
    ) -> models.EventEnvelope:  # fmt: skip
        currency = instrument.quote_currency
        payload = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": order_id, "account_id": PAPER,
                "instrument_id": instrument.instrument_id, "venue": "PAPER",
                "venue_execution_id": f"AT22-{order_id}-{n}", "side": side, "quantity": quantity,
                "price": {"amount": price, "currency": currency},
                "fees": {"currency": currency, "total": str(sum(map(D, fees.values()), D(0)))} | fees,
                "executed_at": ARRIVAL + timedelta(seconds=n), "simulated": True,
            }
        )  # fmt: skip
        return new_event(topics.TRADE_FILL_V1, payload, producer="oms", tenant_id=TENANT,
                         correlation_id=order_id, sequence=100 + n)  # fmt: skip

    def paper_order(
        self, instrument: models.Instrument, side: str, quantity: str,
        fills: list[tuple[str, str]], *, end: str, fees: dict[str, str] | None = None,
        ended_at: datetime = ARRIVAL,
    ) -> dict[str, Any]:  # fmt: skip
        """An order as the order manager announces it: working, its fills, its end."""
        order_id = new_id("order")
        filled = str(sum((D(q) for q, _ in fills), D(0)))
        self.deliver("oms", self.order(instrument, side, quantity, state="WORKING", sequence=3, order_id=order_id))  # fmt: skip
        for n, (q, p) in enumerate(fills):
            self.deliver("oms", self.fill(order_id, instrument, side, q, p, n, **(fees if fees and n == 0 else {})))  # fmt: skip
        self.deliver("oms", self.order(instrument, side, quantity, state=end, filled=filled,
                                       sequence=4 + len(fills), order_id=order_id, updated=ended_at))  # fmt: skip
        return self.read(f"/v1/tca/orders/{order_id}")  # type: ignore[no-any-return]


@pytest.fixture
def platform() -> Platform:
    return Platform()


def charges(report: dict[str, Any]) -> dict[str, Decimal]:
    return {
        name: D(value)
        for name, value in report["explicit_costs"].items()
        if name not in ("currency", "fee_schedule_version") and value is not None
    }


def money(value: dict[str, str] | None) -> Decimal:
    assert value is not None
    return D(value["amount"])


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [str(k), *strings(v)]]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


# -- scenarios -------------------------------------------------------------------------------


@pytest.mark.scenario("AT-22.01")
@pytest.mark.req("V3-28.10", "V3-28.13", "V3-28.04", "V3-13.15")
def test_the_costs_of_an_uploaded_tradebook_match_the_second_calculation(
    platform: Platform,
) -> None:
    """Six rows of a Zerodha tradebook give five broker orders. Each order's estimated charges equal the second calculation to the paisa: a delivery buy and a delivery sale of RELIANCE (with the depository charge), a TCS buy and sale on one day where three shares of each are intraday, and one SBIN order filled in two trades on BSE. Every figure says it is an estimate from Zerodha's published rates and is not labelled simulated."""
    trades = platform.import_tradebook(TRADEBOOK)
    by_trade = {
        number: platform.read(f"/v1/tca/orders/{trade['trade_id']}")
        for number, trade in trades.items()
    }
    assert len(platform.read("/v1/tca/orders", account_id=IMPORTED, limit=100)["items"]) == 5

    expected = {
        # RELIANCE delivery buy: 10 * 2331.50 = 23,315.00
        "75123456": second_charges("BUY", "NSE", F("23315"), F(0), False),
        # RELIANCE delivery sale: 12 * 2450.25 = 29,403.00, with the depository charge
        "75200001": second_charges("SELL", "NSE", F("29403"), F(0), True),
        # TCS buy 4 * 3890.05 = 15,560.20 of which 3/4 intraday
        "2200431": second_charges("BUY", "NSE", F("3890.05"), F("11670.15"), False),
        # TCS sale 3 * 3901 = 11,703.00, all intraday
        "2200999": second_charges("SELL", "NSE", F(0), F("11703"), False),
        # SBIN delivery buy: 40 * 812.40 + 60 * 812.90 = 81,270.00 on BSE
        "3300111": second_charges("BUY", "BSE", F("81270"), F(0), False),
    }
    for number, costs in expected.items():
        assert charges(by_trade[number]) == costs, number
    # The same figures by hand, so that a mistake shared by both calculations would show.
    assert charges(by_trade["75123456"])["total"] == D("27.69")
    assert charges(by_trade["75200001"]) == {
        "brokerage": D("0.00"), "exchange_fees": D("0.90"), "taxes": D("31.91"),
        "stamp_duty": D("0.00"), "regulatory_fees": D("0.03"), "depository": D("13.00"),
        "total": D("45.84"),
    }  # fmt: skip
    assert by_trade["3300111"] == by_trade["3300112"], "two trades of one order are one analysis"
    assert D(by_trade["3300111"]["fill_vwap"]) == D("812.7")
    assert D(by_trade["2200431"]["intraday_quantity"]) == 3

    for report in by_trade.values():
        assert report["simulated"] is False and report["source_confidence"] == "USER_IMPORTED"
        assert report["cost_source"] == "SCHEDULE_ESTIMATE" and report["coverage"] == "FILL_ONLY"
        assert report["fee_schedule"]["basis"] == "SOURCED"
        assert report["fee_schedule"]["source_url"] == "https://zerodha.com/charges"
        assert report["implementation_shortfall"] is None
    summary = platform.read("/v1/tca/summary", account_id=IMPORTED)
    (total,) = summary["totals"]
    assert D(total["explicit_costs"]["total"]) == sum((c["total"] for c in expected.values()), D(0))
    assert D(total["estimated_costs"]) == D(total["explicit_costs"]["total"])
    assert summary["simulated"] is False


@pytest.mark.scenario("AT-22.01")
@pytest.mark.req("V3-28.05", "V3-28.10", "V3-28.13")
def test_the_shortfall_of_a_paper_buy_and_a_paper_sell_matches_the_second_calculation(
    platform: Platform,
) -> None:
    """A paper buy of 40 SIMBANK and a paper sale of 25, each filled completely in two fills with recorded fees: arrival slippage, shortfall and shortfall in basis points equal the second calculation, measured against the last traded price before the order as the test itself reads it from the data service. A positive figure is adverse for the buy and for the sell."""
    simbank = platform.instrument("SIM", "SIMBANK")
    benchmark = platform.last_price_before(simbank.instrument_id, ARRIVAL)
    above, below = str(benchmark + D("1.25")), str(benchmark - D("0.50"))
    for side, quantity, fills, fee in (
        ("BUY", "40", [("15", above), ("25", str(benchmark + D("2.00")))], "24.51"),
        ("SELL", "25", [("10", below), ("15", str(benchmark - D("1.00")))], "19.07"),
        ("SELL", "25", [("25", above)], "19.07"),  # sold above the benchmark: favourable
    ):
        report = platform.paper_order(simbank, side, quantity, fills, end="FILLED", fees={"brokerage": fee})  # fmt: skip
        slippage, opportunity, total, bps = second_shortfall(side, quantity, fills, benchmark, None, fee)  # fmt: skip
        assert report["coverage"] == "FULL_SHORTFALL" and report["absences"] == []
        assert (
            D(report["reference_price"]) == benchmark and report["reference_kind"] == "ARRIVAL_LAST"
        )
        assert F(money(report["arrival_slippage"])) == slippage
        assert F(money(report["opportunity_cost"])) == opportunity == 0
        assert F(money(report["implementation_shortfall"])) == total
        assert abs(F(D(report["implementation_shortfall_bps"])) - bps) <= F(1, 20000)
        assert report["cost_source"] == "RECORDED" and report["simulated"] is True
    assert slippage < 0, "the last case is a gain against the benchmark and is reported as one"


@pytest.mark.scenario("AT-22.02")
@pytest.mark.req("V3-28.05", "V3-28.04")
def test_partial_fills_and_orders_that_filled_nothing_match_the_second_calculation(
    platform: Platform,
) -> None:
    """A buy of 100 that filled 60 and was cancelled, and a buy and a sale of 10 that expired with nothing filled: the unfilled part is costed at the price when the order ended, read by the test from the data service, and the result equals the second calculation. The orders that filled nothing are counted in the summary and in its average."""
    simbank = platform.instrument("SIM", "SIMBANK")
    ended_at = ARRIVAL + timedelta(minutes=45)
    benchmark = platform.last_price_before(simbank.instrument_id, ARRIVAL)
    horizon = platform.last_price_before(simbank.instrument_id, ended_at)
    cases = (
        ("BUY", "100", [("25", str(benchmark + D("0.10"))), ("35", str(benchmark + D("0.40")))], "CANCELED", "5.00"),
        ("BUY", "10", [], "EXPIRED", "0"),
        ("SELL", "10", [], "EXPIRED", "0"),
    )  # fmt: skip
    measured = []
    for side, quantity, fills, end, fee in cases:
        report = platform.paper_order(
            simbank, side, quantity, fills, end=end, ended_at=ended_at,
            fees={"brokerage": fee} if fills else None,
        )  # fmt: skip
        slippage, opportunity, total, bps = second_shortfall(side, quantity, fills, benchmark, horizon, fee)  # fmt: skip
        assert report["coverage"] == "FULL_SHORTFALL"
        assert D(report["intended_quantity"]) == D(quantity)
        assert D(report["executed_quantity"]) == sum((D(q) for q, _ in fills), D(0))
        assert D(report["horizon_price"]) == horizon
        assert F(money(report["arrival_slippage"])) == slippage
        assert F(money(report["opportunity_cost"])) == opportunity
        assert F(money(report["implementation_shortfall"])) == total
        assert abs(F(D(report["implementation_shortfall_bps"])) - bps) <= F(1, 20000)
        measured.append(D(report["implementation_shortfall_bps"]))
    assert measured[1] == -measured[2], "the missed buy and the missed sale mirror each other"

    summary = platform.read("/v1/tca/summary", account_id=PAPER)
    assert summary["orders"] == 3 and sum(c["orders"] for c in summary["cohorts"]) == 3
    assert sum(c["orders_with_shortfall"] for c in summary["cohorts"]) == 3
    buys = next(c for c in summary["cohorts"] if " BUY " in c["cohort"] and c["orders"] == 1 and D(c["fill_rate"]) == 0)  # fmt: skip
    assert D(buys["average_shortfall_bps"]) == measured[1]
    assert "filled partly or not at all" in summary["denominator_policy"]


@pytest.mark.scenario("AT-22.03")
@pytest.mark.req("V3-28.10", "V3-28.13")
def test_recorded_fees_and_currency_costs_are_reported_exactly_and_never_mixed(
    platform: Platform,
) -> None:
    """A BTCUSDT paper buy carries recorded fees in USDT, one of them a currency conversion cost; a SIMBANK paper buy carries rupee fees in five components. Each component is reported as recorded, the totals match the second calculation, and the summary keeps rupees and USDT in separate totals. A fill whose fees are in a currency other than its price is held back, because no conversion rate was recorded."""
    btc = platform.instrument("SIM", "BTCUSDT")
    simbank = platform.instrument("SIM", "SIMBANK")
    btc_price = platform.last_price_before(btc.instrument_id, ARRIVAL)
    crypto = platform.paper_order(
        btc, "BUY", "0.25", [("0.25", str(btc_price))], end="FILLED",
        fees={"brokerage": "7.5125", "fx": "4.50", "spread": "1.20"},
    )  # fmt: skip
    assert charges(crypto) == {"brokerage": D("7.5125"), "fx": D("4.50"), "spread": D("1.20"), "total": D("13.2125")}  # fmt: skip
    assert crypto["explicit_costs"]["currency"] == "USDT"
    # Filled exactly at the benchmark, so the shortfall is the recorded costs and nothing else.
    assert money(crypto["implementation_shortfall"]) == D("13.2125")
    assert crypto["implementation_shortfall"]["currency"] == "USDT"
    exact_bps = F("13.2125") / (F("0.25") * F(btc_price)) * 10000
    assert abs(F(D(crypto["explicit_cost_bps"])) - exact_bps) <= F(1, 20000)

    price = platform.last_price_before(simbank.instrument_id, ARRIVAL)
    fees = {"brokerage": "20.00", "exchange_fees": "3.25", "taxes": "15.01", "stamp_duty": "2.25", "regulatory_fees": "0.10"}  # fmt: skip
    rupees = platform.paper_order(simbank, "BUY", "10", [("10", str(price))], end="FILLED", fees=fees)  # fmt: skip
    assert charges(rupees) == {name: D(value) for name, value in fees.items()} | {
        "total": D("40.61")
    }
    assert money(rupees["implementation_shortfall"]) == D("40.61")

    totals = {
        t["currency"]: t for t in platform.read("/v1/tca/summary", account_id=PAPER)["totals"]
    }
    assert set(totals) == {"INR", "USDT"}
    assert D(totals["USDT"]["explicit_costs"]["total"]) == D("13.2125")
    assert D(totals["USDT"]["explicit_costs"]["fx"]) == D("4.50")
    assert D(totals["INR"]["explicit_costs"]["total"]) == D("40.61")
    assert D(totals["INR"]["estimated_costs"]) == 0 and D(totals["USDT"]["estimated_costs"]) == 0

    order_id = new_id("order")
    mixed = platform.fill(order_id, btc, "BUY", "0.1", str(btc_price), 1, brokerage="250")
    mixed = mixed.model_copy(update={"payload": mixed.payload | {"fees": mixed.payload["fees"] | {"currency": "INR"}}})  # fmt: skip
    assert platform.deliver("oms", mixed)["skipped"] == 1
    assert (
        platform.tca.get(f"/v1/tca/orders/{order_id}", headers=platform.user()).status_code == 404
    )


@pytest.mark.scenario("AT-22.04")
@pytest.mark.req("V3-28.05", "V3-28.10")
def test_a_missing_benchmark_is_reported_as_unavailable_and_nothing_is_estimated(
    platform: Platform,
) -> None:
    """A paper order in RELIANCE on NSE, for which the platform holds no licensed prices, is filled completely. Its fees and fill price are reported, but there is no reference price, no slippage and no shortfall: each is absent with its reason, the summary counts the order and leaves it out of the average, and imported trades say the same."""
    reliance = platform.instrument("NSE", "RELIANCE")
    report = platform.paper_order(
        reliance, "BUY", "10", [("10", "2500.00")], end="FILLED", fees={"brokerage": "20.00"}
    )
    assert report["coverage"] == "INSUFFICIENT_DATA"
    assert report["reference_price"] is None and report["reference_kind"] == "NONE"
    for name in ("arrival_slippage", "opportunity_cost", "implementation_shortfall", "implementation_shortfall_bps", "horizon_price"):  # fmt: skip
        assert report[name] is None, name
    assert {"field": "reference_price", "reason": "NOT_YET_AVAILABLE"} in report["absences"]
    assert {"field": "implementation_shortfall", "reason": "NOT_YET_AVAILABLE"} in report[
        "absences"
    ]
    assert D(report["fill_vwap"]) == D("2500") and charges(report)["total"] == D("20.00")
    (cohort,) = platform.read("/v1/tca/summary", account_id=PAPER)["cohorts"]
    assert cohort["orders"] == 1 and cohort["orders_with_shortfall"] == 0
    assert cohort["average_shortfall_bps"] is None

    trades = platform.import_tradebook(TRADEBOOK)
    imported = platform.read(f"/v1/tca/orders/{trades['75123456']['trade_id']}")
    assert imported["reference_price"] is None and imported["implementation_shortfall"] is None
    assert {"field": "reference_price", "reason": "NOT_PROVIDED"} in imported["absences"]


@pytest.mark.scenario("AT-22.05")
@pytest.mark.req("V3-28.04", "V3-28.10")
def test_no_best_execution_claim_is_made(platform: Platform) -> None:
    """With imported trades and paper orders analysed, the summary states in words that it is not a best-execution assessment and that estimated charges are unconfirmed; and no analysis, cohort or total carries any wording or field that rates an execution as best, good, optimal or better than another."""
    simbank = platform.instrument("SIM", "SIMBANK")
    benchmark = platform.last_price_before(simbank.instrument_id, ARRIVAL)
    platform.import_tradebook(TRADEBOOK)
    platform.paper_order(simbank, "SELL", "25", [("25", str(benchmark + D("3")))], end="FILLED")
    documents = []
    for account in (IMPORTED, PAPER):
        summary = platform.read("/v1/tca/summary", account_id=account)
        assert "not a best-execution assessment" in summary["notice"]
        assert "have not been confirmed by the account owner" in summary["notice"]
        assert "do not predict" in summary["notice"]
        documents.append({k: v for k, v in summary.items() if k != "notice"})
        documents += platform.read("/v1/tca/orders", account_id=account, limit=100)["items"]
    assert len(documents) == 8
    banned = ("best", "optimal", "better", "good", "excellent", "outperform", "beat", "saved", "quality", "rating", "score", "profit")  # fmt: skip
    for text in (s.lower() for d in documents for s in strings(d)):
        assert not any(word in text for word in banned), text
