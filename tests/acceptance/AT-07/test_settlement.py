"""AT-07, settlement: what is settled and what is still pending, against a calendar and sums
worked out by hand.

The simulated exchange trades on weekdays and settles shares on the next trading day, from
midnight in India (18:30 UTC the day before). Crypto settles with the trade. These are the
platform's own rules for simulated trading; no broker has confirmed them for real products.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models, topics
from aadhi_data.main import create_app as create_data_app
from aadhi_ledger.main import create_app as create_ledger_app
from aadhi_ledger.ports import DataServiceMarket
from aadhi_ledger.service import LedgerService
from aadhi_ledger.store import MemoryStore
from aadhi_sdk import testing
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = pytest.mark.at("AT-07")
D = Decimal

# December 2026: the 4th is a Friday, the 7th a Monday.
FRIDAY = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)  # 10:30 in India
MONDAY_STARTS = datetime(2026, 12, 6, 18, 30, tzinfo=UTC)
MONDAY = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
TUESDAY_STARTS = datetime(2026, 12, 7, 18, 30, tzinfo=UTC)


class Books:
    """The ledger with a clock that can be moved, reading instruments from the data service."""

    def __init__(self) -> None:
        self.now = FRIDAY
        self.tenant, self.account = new_id("tenant"), new_id("account")
        self.tokens = testing.TokenFactory()
        verifier = self.tokens.verifier()
        data = create_data_app(token_verifier=verifier)
        market = DataServiceMarket(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=data), base_url="http://data")
        )
        store = MemoryStore()
        service = LedgerService(store, market, clock=lambda: self.now)
        self.api = TestClient(
            create_ledger_app(token_verifier=verifier, store=store, market=market, service=service)
        )
        self.market = TestClient(data)
        self._n = 0
        opened = models.AccountOpened.model_validate(
            {
                "account_id": self.account, "tenant_id": self.tenant, "kind": "PAPER",
                "base_currency": "INR", "mode": "PAPER", "simulated": True,
                "starting_cash": {"amount": "1000000", "currency": "INR"}, "opened_at": FRIDAY,
            }
        )  # fmt: skip
        self._deliver("control", topics.ACCOUNT_OPENED_V1, opened, self.account)

    def _headers(self) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=self.tenant, roles=[models.Role.RETAIL_TRADER], account_ids=[self.account]
        )
        return {"Authorization": f"Bearer {token}"}

    def _deliver(self, owner: str, topic: Any, payload: Any, about: str) -> None:
        self._n += 1
        event = new_event(topic, payload, producer=owner, tenant_id=self.tenant,
                          correlation_id=about, sequence=1)  # fmt: skip
        token = self.tokens.token(
            tenant_id=self.tenant, actor_type="SERVICE", scopes=[f"service:{owner}"]
        )
        answer = self.api.post(
            "/internal/v1/ledger/events", json={"events": [event.to_wire()]},
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"at07-settle-{self._n:08d}"},
        )  # fmt: skip
        assert answer.status_code == 200, answer.text
        assert answer.json()["applied"] == 1, answer.text

    def instrument(self, symbol: str) -> str:
        found = self.market.get(
            "/v1/markets/instruments", params={"venue": "SIM", "q": symbol}, headers=self._headers()
        ).json()["items"]
        return next(str(i["instrument_id"]) for i in found if i["symbol"] == symbol)

    def trade(self, symbol: str, side: str, quantity: str, price: str, fee: str) -> None:
        fill = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": new_id("order"), "account_id": self.account,
                "instrument_id": self.instrument(symbol), "venue": "PAPER",
                "venue_execution_id": f"AT07-S{self._n}", "side": side, "quantity": quantity,
                "price": {"amount": price, "currency": "INR"},
                "fees": {"currency": "INR", "total": fee, "brokerage": fee},
                "executed_at": self.now, "simulated": True,
            }
        )  # fmt: skip
        self._deliver("oms", topics.TRADE_FILL_V1, fill, fill.order_id)

    def _read(self, what: str) -> Any:
        answer = self.api.get(f"/v1/accounts/{self.account}/{what}", headers=self._headers())
        assert answer.status_code == 200, answer.text
        return answer.json()

    def cash(self) -> tuple[Decimal, Decimal, datetime | None]:
        """Settled, pending, and when the next part settles; the two always make the balance."""
        portfolio = self._read("portfolio")
        [balance], [split] = portfolio["cash"], portfolio["cash_settlement"]
        settled, pending = D(split["settled"]["amount"]), D(split["unsettled"]["amount"])
        assert settled + pending == D(balance["amount"])
        return settled, pending, _time(split["next_settlement_at"])

    def holding(self, symbol: str) -> tuple[Decimal, Decimal]:
        wanted = self.instrument(symbol)
        [row] = [r for r in self._read("positions")["items"] if r["instrument_id"] == wanted]
        settled, pending = D(row["settled_quantity"]), D(row["unsettled_quantity"])
        assert settled + pending == D(row["quantity"])
        return settled, pending

    def settlements(self) -> list[tuple[str, str, str, str]]:
        """Trade date, settlement date, cash moved and status of each trade, oldest first."""
        rows = self._read("settlements")["items"]
        assert all(row["simulated"] is True for row in rows)
        found = [
            (r["trade_date"], r["settlement_date"], f"{D(r['cash']['amount']):.2f}", r["status"])
            for r in rows
        ]
        return sorted(found)


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


@pytest.mark.scenario("AT-07.06")
@pytest.mark.req("V3-12.01")
def test_cash_and_holdings_settle_on_the_dates_and_amounts_of_the_hand_calculation() -> None:
    """Shares bought on a Friday settle when Monday starts in India and not a second earlier; shares sold on Monday settle on Tuesday; crypto settles with its trade. At each moment the settled and pending cash and quantities equal the sums worked out by hand and add up to the balance."""
    books = Books()
    books.trade("SIMBANK", "BUY", "10", "1500", fee="20")  # 15,000 + 20 to pay on Monday
    books.trade("BTCINR", "BUY", "0.001", "8000000", fee="8")  # 8,000 + 8 paid at once
    assert books.cash() == (D("991992"), D("-15020"), MONDAY_STARTS)
    assert books.holding("SIMBANK") == (D(0), D(10))
    assert books.holding("BTCINR") == (D("0.001"), D(0))

    books.now = MONDAY_STARTS - timedelta(seconds=1)
    assert books.cash() == (D("991992"), D("-15020"), MONDAY_STARTS)
    books.now = MONDAY_STARTS
    assert books.cash() == (D("976972"), D(0), None)
    assert books.holding("SIMBANK") == (D(10), D(0))

    books.now = MONDAY
    books.trade("SIMBANK", "SELL", "4", "1520", fee="5")  # 6,080 - 5 to receive on Tuesday
    assert books.cash() == (D("976972"), D("6075"), TUESDAY_STARTS)
    assert books.holding("SIMBANK") == (D(10), D(-4))
    assert books.settlements() == [
        ("2026-12-04", "2026-12-04", "-8008.00", "SETTLED"),
        ("2026-12-04", "2026-12-07", "-15020.00", "SETTLED"),
        ("2026-12-07", "2026-12-08", "6075.00", "PENDING"),
    ]
    books.now = TUESDAY_STARTS
    assert books.cash() == (D("983047"), D(0), None)
    assert books.holding("SIMBANK") == (D(6), D(0))
    assert {status for *_, status in books.settlements()} == {"SETTLED"}
