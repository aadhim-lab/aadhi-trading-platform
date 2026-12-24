"""The ledger on its own, with a clock and prices that a test sets, for sums worked out by hand."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from aadhi_contracts import models, topics
from aadhi_data.main import create_app as create_data_app
from aadhi_ledger.main import create_app as create_ledger_app
from aadhi_ledger.ports import DataServiceMarket, Price
from aadhi_ledger.service import LedgerService
from aadhi_ledger.store import MemoryStore
from aadhi_sdk import testing
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

D = Decimal


class _StatedPrices(DataServiceMarket):
    def __init__(self, client: httpx.AsyncClient, stated: dict[str, Price]) -> None:
        super().__init__(client)
        self._stated = stated

    async def prices(self, instrument_ids: set[str], *, authorization: str) -> dict[str, Price]:
        found = await super().prices(instrument_ids, authorization=authorization)
        return found | {i: p for i, p in self._stated.items() if i in instrument_ids}


class Books:
    """The ledger with a clock that can be moved, reading instruments from the data service.
    ``prices`` holds the prices a test states itself, in place of the simulated ones."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.prices: dict[str, Price] = {}
        self.tenant, self.account = new_id("tenant"), new_id("account")
        self.tokens = testing.TokenFactory()
        verifier = self.tokens.verifier()
        data = create_data_app(token_verifier=verifier)
        market = _StatedPrices(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=data), base_url="http://data"),
            self.prices,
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
                "starting_cash": {"amount": "1000000", "currency": "INR"}, "opened_at": now,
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

    def trade(self, symbol: str, side: str, quantity: str, price: str, fee: str,
              currency: str = "INR") -> None:  # fmt: skip
        fill = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": new_id("order"), "account_id": self.account,
                "instrument_id": self.instrument(symbol), "venue": "PAPER",
                "venue_execution_id": f"AT07-S{self._n}", "side": side, "quantity": quantity,
                "price": {"amount": price, "currency": currency},
                "fees": {"currency": currency, "total": fee, "brokerage": fee},
                "executed_at": self.now, "simulated": True,
            }
        )  # fmt: skip
        self._deliver("oms", topics.TRADE_FILL_V1, fill, fill.order_id)

    def read(self, what: str) -> Any:
        answer = self.api.get(f"/v1/accounts/{self.account}/{what}", headers=self._headers())
        assert answer.status_code == 200, answer.text
        return answer.json()

    def price(self, symbol: str, value: str, currency: str) -> None:
        found = self.instrument(symbol)
        self.prices[found] = Price(found, D(value), currency, self.now, False, True, None)

    def rate(self, value: str, currency: str = "USDT") -> None:
        """Record what one unit of a currency is worth in rupees from now on."""
        self._n += 1
        answer = self.api.post(
            f"/v1/accounts/{self.account}/fx-rates",
            json={"from_currency": currency, "rate": value, "as_of": self.now.isoformat(),
                  "origin": "SIMULATED"},
            headers=self._headers() | {"Idempotency-Key": f"at07-rate-{self._n:08d}"},
        )  # fmt: skip
        assert answer.status_code == 201, answer.text

    def cash(self) -> tuple[Decimal, Decimal, datetime | None]:
        """Settled, pending, and when the next part settles; the two always make the balance."""
        portfolio = self.read("portfolio")
        [balance], [split] = portfolio["cash"], portfolio["cash_settlement"]
        settled, pending = D(split["settled"]["amount"]), D(split["unsettled"]["amount"])
        assert settled + pending == D(balance["amount"])
        return settled, pending, _time(split["next_settlement_at"])

    def holding(self, symbol: str) -> tuple[Decimal, Decimal]:
        wanted = self.instrument(symbol)
        [row] = [r for r in self.read("positions")["items"] if r["instrument_id"] == wanted]
        settled, pending = D(row["settled_quantity"]), D(row["unsettled_quantity"])
        assert settled + pending == D(row["quantity"])
        return settled, pending

    def settlements(self) -> list[tuple[str, str, str, str]]:
        """Trade date, settlement date, cash moved and status of each trade, oldest first."""
        rows = self.read("settlements")["items"]
        assert all(row["simulated"] is True for row in rows)
        found = [
            (r["trade_date"], r["settlement_date"], f"{D(r['cash']['amount']):.2f}", r["status"])
            for r in rows
        ]
        return sorted(found)


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None
