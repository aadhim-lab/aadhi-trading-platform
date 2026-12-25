"""AT-07, financial accuracy: the ledger's lots, P&L, fees and balance against hand calculations.

The real ingress, data and ledger applications run together, with really signed tokens.
A Zerodha tradebook is uploaded and confirmed through the import service; its events are
handed to the ledger as the outbox relay will hand them; and the portfolio is read back as
the web and mobile apps read it. The stores are in memory here; the same behaviour on
PostgreSQL, with row-level security and the append-only triggers, is in ``services/ledger/tests``.
"""

from __future__ import annotations

import asyncio
import io
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models, topics
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress.main import create_app as create_ingress_app
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.store import MemoryStore as ImportStore
from aadhi_ledger.main import create_app as create_ledger_app
from aadhi_ledger.ports import DataServiceMarket
from aadhi_sdk import testing
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

D = Decimal
TENANT, IMPORTED, PAPER = new_id("tenant"), new_id("account"), new_id("account")
HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
# RELIANCE: buy 10 at 2331.50, buy 5 at 2400.00, sell 12 at 2450.25.
#   FIFO: 10 * (2450.25 - 2331.50) + 2 * (2450.25 - 2400.00) = 1187.50 + 100.50 = 1288.00
#   3 remain at 2400.00, cost 7200.00.
# TCS: buy 4 at 3890.05, sell 4 at 3850.00: 4 * -40.05 = -160.20, nothing remains.
# INFY: buy 7 at 1502.35, cost 10516.45.
TRADEBOOK = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-05,NSE,EQ,EQ,buy,false,5,2400,75123999,1100000012345999,2026-11-05T10:01:02
TCS,INE467B01029,2026-11-04,NSE,EQ,EQ,buy,false,4,3890.05,2200431,1730707200000000123,2026-11-04T11:29:59
INFY,INE009A01021,2026-11-06,NSE,EQ,EQ,buy,false,7,1502.35,3300111,1730707200000000456,2026-11-06T09:45:00
RELIANCE,INE002A01018,2026-11-20,NSE,EQ,EQ,sell,false,12,2450.25,75200001,1100000012399999,2026-11-20T14:15:00
TCS,INE467B01029,2026-11-21,NSE,EQ,EQ,sell,false,4,3850,2200999,1730707200000000789,2026-11-21T12:00:00
""".encode()


def money(value: dict[str, str] | None) -> Decimal:
    assert value is not None
    return D(value["amount"])


class Platform:
    """The import, data and ledger services wired together as they are deployed."""

    def __init__(self) -> None:
        self.tokens = testing.TokenFactory()
        verifier = self.tokens.verifier()
        self.prices_stand_at: datetime | None = None
        self.data = create_data_app(
            token_verifier=verifier, clock=lambda: self.prices_stand_at or datetime.now(UTC)
        )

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
        self.ledger = TestClient(
            create_ledger_app(token_verifier=verifier, market=DataServiceMarket(data_client()))
        )
        self.market = TestClient(self.data)
        self._n = 0
        self._relayed = 0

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
        return {"Idempotency-Key": f"at07-key-{self._n:012d}"}

    def import_tradebook(self, data: bytes) -> dict[str, Any]:
        uploaded = self.ingress.post(
            "/v1/imports", data={"account_id": IMPORTED, "source": "ZERODHA_TRADEBOOK_CSV"},
            files={"file": ("tradebook.csv", io.BytesIO(data))}, headers=self.user() | self.key(),
        )  # fmt: skip
        assert uploaded.status_code == 201, uploaded.text
        confirmed = self.ingress.post(
            f"/v1/imports/{uploaded.json()['import_id']}/confirm", headers=self.user() | self.key()
        )
        assert confirmed.status_code == 200, confirmed.text
        return self.relay()

    def relay(self, *, again: bool = False) -> dict[str, Any]:
        """Hand the import service's outbox to the ledger, as the relay does."""

        async def read() -> list[models.EventEnvelope]:
            async with self.import_store.transaction(TENANT) as tx:
                return await tx.list_events()

        events = asyncio.run(read())
        if not again:
            events, self._relayed = events[self._relayed :], len(events)
        return self.deliver("ingress", events)

    def deliver(self, owner: str, events: list[models.EventEnvelope]) -> dict[str, Any]:
        response = self.ledger.post(
            "/internal/v1/ledger/events", json={"events": [e.to_wire() for e in events]},
            headers=self.service(owner) | self.key(),
        )  # fmt: skip
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    def read(self, path: str, **params: Any) -> Any:
        response = self.ledger.get(path, params=params, headers=self.user())
        assert response.status_code == 200, response.text
        return response.json()

    def entries(self, account: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.read(
                f"/v1/accounts/{account}/ledger",
                limit=500,
                **({"cursor": cursor} if cursor else {}),
            )
            items += page["items"]
            cursor = page.get("next_cursor")
            if not cursor:
                return items

    def instrument(self, venue: str, symbol: str) -> models.Instrument:
        page = self.market.get(
            "/v1/markets/instruments", params={"venue": venue, "q": symbol}, headers=self.user()
        ).json()
        return next(
            models.Instrument.model_validate(i) for i in page["items"] if i["symbol"] == symbol
        )

    def open_paper_account(self, cash: str) -> None:
        opened = models.AccountOpened.model_validate(
            {
                "account_id": PAPER, "tenant_id": TENANT, "kind": "PAPER", "base_currency": "INR",
                "mode": "PAPER", "simulated": True, "starting_cash": {"amount": cash, "currency": "INR"},
                "opened_at": datetime(2026, 12, 1, tzinfo=UTC),
            }
        )  # fmt: skip
        event = new_event(topics.ACCOUNT_OPENED_V1, opened, producer="control", tenant_id=TENANT,
                          correlation_id=PAPER, sequence=1)  # fmt: skip
        assert self.deliver("control", [event])["applied"] == 1

    def fill(
        self, instrument_id: str, side: str, quantity: str, price: str, n: int, **fees: str
    ) -> models.EventEnvelope:
        payload = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": new_id("order"), "account_id": PAPER,
                "instrument_id": instrument_id, "venue": "PAPER", "venue_execution_id": f"AT07-{n}",
                "side": side, "quantity": quantity, "price": {"amount": price, "currency": "INR"},
                "fees": {"currency": "INR", "total": str(sum(map(D, fees.values()), D(0)))} | fees,
                "executed_at": datetime(2026, 12, 1, 4, 0, tzinfo=UTC) + timedelta(minutes=n),
                "simulated": True,
            }
        )  # fmt: skip
        return new_event(topics.TRADE_FILL_V1, payload, producer="oms", tenant_id=TENANT,
                         correlation_id=payload.order_id, sequence=n + 1)  # fmt: skip


@pytest.fixture
def platform() -> Platform:
    return Platform()


def assert_ledger_balances(entries: list[dict[str, Any]]) -> dict[str, Decimal]:
    """Every posting group has equal debits and credits in each currency. Returns the
    balance of each ledger account."""
    groups: dict[tuple[str, str], Decimal] = {}
    accounts: dict[str, Decimal] = {}
    for entry in entries:
        amount = D(entry["amount"]["amount"])
        assert amount > 0
        signed = amount if entry["direction"] == "DEBIT" else -amount
        key = (entry["posting_group_id"], entry["amount"]["currency"])
        groups[key] = groups.get(key, D(0)) + signed
        accounts[entry["ledger_account"]] = accounts.get(entry["ledger_account"], D(0)) + signed
    assert groups and all(total == 0 for total in groups.values())
    assert sum(accounts.values()) == 0
    return accounts


@pytest.mark.scenario("AT-07.03")
@pytest.mark.req("V3-12.01", "V3-13.04", "V3-01.06")
def test_an_uploaded_tradebook_gives_the_lots_and_realized_pnl_of_the_hand_calculation(
    platform: Platform,
) -> None:
    """Six rows of a Zerodha tradebook, uploaded and confirmed, give exactly the FIFO result worked out by hand: realized 1288.00 on RELIANCE and -160.20 on TCS, 3 RELIANCE left at 2400.00 and 7 INFY at 1502.35; uploading the file again changes nothing; no market value is shown for a real symbol."""
    assert platform.import_tradebook(TRADEBOOK)["applied"] == 7  # six trades and the import itself
    positions = {
        platform.instrument("NSE", symbol).instrument_id: symbol
        for symbol in ("RELIANCE", "TCS", "INFY")
    }
    listed = platform.read(f"/v1/accounts/{IMPORTED}/positions", include_closed="true")["items"]
    by_symbol = {positions[p["instrument_id"]]: p for p in listed}
    assert by_symbol["RELIANCE"]["quantity"] == "3"
    assert money(by_symbol["RELIANCE"]["average_cost"]) == D("2400")
    assert money(by_symbol["RELIANCE"]["cost_basis"]) == D("7200")
    assert money(by_symbol["RELIANCE"]["realized_pnl"]) == D("1288.00")
    assert by_symbol["TCS"]["quantity"] == "0" and money(by_symbol["TCS"]["realized_pnl"]) == D(
        "-160.20"
    )
    assert by_symbol["INFY"]["quantity"] == "7" and money(by_symbol["INFY"]["cost_basis"]) == D(
        "10516.45"
    )
    assert all(p["market_value"] is None and p["simulated"] is False for p in listed)

    portfolio = platform.read(f"/v1/accounts/{IMPORTED}/portfolio")
    assert money(portfolio["realized_pnl"]) == D("1127.80")
    assert money(portfolio["positions_cost"]) == D("17716.45")
    assert portfolio["open_positions"] == 2 and portfolio["valuation_complete"] is False
    assert {"field": "equity", "reason": "NOT_LICENSED"} in portfolio["absences"]
    assert portfolio["simulated"] is False and portfolio["source_confidence"] == "USER_IMPORTED"

    before = platform.entries(IMPORTED)
    assert platform.relay(again=True) == {
        "received": 7,
        "applied": 0,
        "duplicates": 7,
        "parked": 0,
        "posting_groups": 0,
    }
    assert platform.import_tradebook(TRADEBOOK)["posting_groups"] == 0, (
        "the same file again books nothing"
    )
    assert platform.entries(IMPORTED) == before


@pytest.mark.scenario("AT-07.03")
@pytest.mark.req("V3-12.01", "V3-12.03")
def test_unrealized_pnl_is_the_served_price_against_cost(platform: Platform) -> None:
    """A paper position in a simulated instrument is marked at the price the data service serves: market value is quantity times that price and unrealized P&L is value less cost, to the last decimal, and both are labelled simulated."""
    simbank = platform.instrument("SIM", "SIMBANK")
    platform.open_paper_account("1000000")
    platform.deliver("oms", [platform.fill(simbank.instrument_id, "BUY", "40", "1498.35", 1)])
    # A generated price may change with every second, and the account is read twice.
    platform.prices_stand_at = datetime.now(UTC)
    position = platform.read(f"/v1/accounts/{PAPER}/positions")["items"][0]
    price = money(position["market_price"])
    assert price > 0 and position["simulated"] is True
    assert money(position["market_value"]) == 40 * price
    assert money(position["unrealized_pnl"]) == 40 * price - D("59934.00")
    portfolio = platform.read(f"/v1/accounts/{PAPER}/portfolio")
    assert money(portfolio["equity"]) == D(1000000) - D("59934.00") + 40 * price
    assert portfolio["valuation_complete"] is True and portfolio["simulated"] is True


@pytest.mark.scenario("AT-07.05")
@pytest.mark.req("V3-12.01")
def test_recorded_fees_are_booked_to_the_paisa(platform: Platform) -> None:
    """Fees reported on fills (brokerage 20.00, exchange 3.25, tax 15.01, stamp duty 2.25, regulatory 0.10, then brokerage 20.00 and tax 15.20) are each booked to their own account, reduce cash by exactly 75.81 and leave cost basis and gross P&L untouched."""
    simbank = platform.instrument("SIM", "SIMBANK")
    platform.open_paper_account("100000")
    platform.deliver(
        "oms",
        [
            platform.fill(simbank.instrument_id, "BUY", "10", "1500", 1, brokerage="20.00", exchange_fees="3.25",
                          taxes="15.01", stamp_duty="2.25", regulatory_fees="0.10"),
            platform.fill(simbank.instrument_id, "SELL", "10", "1520", 2, brokerage="20.00", taxes="15.20"),
        ],
    )  # fmt: skip
    portfolio = platform.read(f"/v1/accounts/{PAPER}/portfolio")
    assert money(portfolio["realized_pnl"]) == D(200)
    assert money(portfolio["fees_paid"]) == D("75.81")
    assert money(portfolio["net_pnl"]) == D("124.19")
    assert portfolio["cash"] == [{"amount": "100124.19", "currency": "INR"}]
    accounts = assert_ledger_balances(platform.entries(PAPER))
    assert {name: value for name, value in accounts.items() if name.startswith("fees:")} == {
        "fees:brokerage:INR": D("40.00"), "fees:exchange_fees:INR": D("3.25"), "fees:taxes:INR": D("30.21"),
        "fees:stamp_duty:INR": D("2.25"), "fees:regulatory_fees:INR": D("0.10"),
    }  # fmt: skip


@pytest.mark.scenario("AT-07.07")
@pytest.mark.req("V3-12.01", "V3-13.13")
def test_the_ledger_balances_after_any_mix_of_trades_late_arrivals_and_corrections(
    platform: Platform,
) -> None:
    """Four hundred paper fills in three instruments, delivered out of order in uneven batches with repeats: every posting group balances, the ledger's accounts sum to zero, each position account equals the position's open cost, and cash equals the opening balance plus everything sold less everything bought and paid in fees."""
    rng = random.Random(7)
    instruments = [
        platform.instrument("SIM", s).instrument_id for s in ("SIMBANK", "SIMAUTO", "SIMPHARMA")
    ]
    platform.open_paper_account("50000000")
    fills = []
    flow = D(0)
    for n in range(400):
        side = rng.choice(["BUY", "SELL"])
        quantity = D(rng.randint(1, 500))
        price = D(rng.randint(10000, 300000)) / 100
        fee = D(rng.randint(0, 5000)) / 100
        fills.append(
            platform.fill(
                rng.choice(instruments), side, str(quantity), str(price), n, brokerage=str(fee)
            )
        )
        flow += (quantity * price if side == "SELL" else -quantity * price) - fee
    rng.shuffle(fills)
    start = 0
    while start < len(fills):
        size = rng.randint(1, 60)
        batch = fills[start : start + size] + rng.sample(fills[: start + 1], k=min(3, start + 1))
        platform.deliver("oms", batch)
        start += size

    accounts = assert_ledger_balances(platform.entries(PAPER))
    assert accounts["cash:INR"] == D(50000000) + flow
    positions = platform.read(f"/v1/accounts/{PAPER}/positions", include_closed="true", limit=500)[
        "items"
    ]
    assert len(positions) == 3
    for position in positions:
        cost = money(position["cost_basis"])
        expected = cost if D(position["quantity"]) >= 0 else -cost
        assert accounts.get(f"position:{position['instrument_id']}", D(0)) == expected
    portfolio = platform.read(f"/v1/accounts/{PAPER}/portfolio")
    assert -accounts["realized_pnl:INR"] == money(portfolio["realized_pnl"])
    assert accounts["cash:INR"] == money(portfolio["cash"][0])


@pytest.mark.scenario("AT-07.03")
@pytest.mark.req("V3-12.01", "V3-13.04")
def test_a_share_outside_the_instrument_list_is_booked_at_cost_with_no_price(
    platform: Platform,
) -> None:
    """A tradebook row for a share that is not in the instrument list (IRCTC, identified by its ISIN) is booked like any other: 6 bought at 780.40 and 2 sold at 801.15 leave 4 at a cost of 3121.60 with 41.50 realized; no market value is shown, the result is not labelled simulated, and another customer who quotes the same instrument ID gets nothing booked."""
    book = f"""{HEADER}
IRCTC,INE335Y01020,2026-11-10,NSE,EQ,EQ,buy,false,6,780.4,81000001,1100000012400001,2026-11-10T09:31:00
IRCTC,INE335Y01020,2026-11-12,NSE,EQ,EQ,sell,false,2,801.15,81000002,1100000012400002,2026-11-12T13:05:00
""".encode()
    assert platform.import_tradebook(book)["applied"] == 3
    (position,) = platform.read(f"/v1/accounts/{IMPORTED}/positions")["items"]
    assert position["quantity"] == "4"
    assert money(position["cost_basis"]) == D("3121.60")
    assert money(position["realized_pnl"]) == D("41.50")
    assert position["market_value"] is None and position["unrealized_pnl"] is None
    assert position["simulated"] is False and position["source_confidence"] == "USER_IMPORTED"
    portfolio = platform.read(f"/v1/accounts/{IMPORTED}/portfolio")
    assert portfolio["valuation_complete"] is False and portfolio["simulated"] is False
    assert money(portfolio["positions_cost"]) == D("3121.60")

    # The record belongs to the customer who uploaded it. The same events delivered under
    # another customer's identity find no such instrument: nothing is booked for them.
    async def read() -> list[models.EventEnvelope]:
        async with platform.import_store.transaction(TENANT) as tx:
            return await tx.list_events()

    other = new_id("tenant")
    trades = [
        new_event(
            topics.IMPORT_TRADE_V1, models.ImportedTrade.model_validate(e.payload),
            producer="ingress", tenant_id=other, correlation_id=e.correlation_id, sequence=n + 1,
        )
        for n, e in enumerate(x for x in asyncio.run(read()) if x.event_type == "import.trade/v1")
    ]  # fmt: skip
    token = platform.tokens.token(tenant_id=other, actor_type="SERVICE", scopes=["service:ingress"])
    response = platform.ledger.post(
        "/internal/v1/ledger/events", json={"events": [e.to_wire() for e in trades]},
        headers={"Authorization": f"Bearer {token}"} | platform.key(),
    )  # fmt: skip
    assert response.status_code == 200, response.text
    assert response.json()["parked"] == 2 and response.json()["posting_groups"] == 0
