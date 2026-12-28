"""Test support: the real order manager, the real risk service and the real Passport wired
together in one process, on a real PostgreSQL, with the simulated venue.

Only prices and account value are stand-ins (``aadhi_risk.testing``). Calls between the
services go over HTTP through an in-process transport with real signed service tokens, so
identity, scopes and tenant isolation are exercised as deployed. Nothing here is imported by
the running service.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
from aadhi_adapter_paper.venue import ContractTerms, PaperVenue
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport
from aadhi_passport.store import InMemoryPassportStore
from aadhi_risk.main import migrations_directory as risk_migrations
from aadhi_risk.ports import HttpDecisionRecord
from aadhi_risk.testing import RiskHarness, limits
from aadhi_sdk import testing, tokens
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

from aadhi_oms.main import create_app, migrations_directory
from aadhi_oms.orders import worker
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.ports import HttpPassport, HttpRisk, Unavailable, contract_terms
from aadhi_oms.rebalance.core import Rebalancer
from aadhi_oms.rebalance.ports import HttpMandates

__all__ = ["OmsHarness", "migrated_database"]

R = models.Role


def migrated_database() -> testing.TestDatabase:
    """A fresh database with the risk and order manager tables."""
    database = testing.postgres().create_database()
    asyncio.run(migrate(database.service_dsn("risk"), service="risk", directory=risk_migrations()))
    asyncio.run(migrate(database.service_dsn("oms"), service="oms", directory=migrations_directory()))  # fmt: skip
    return database


class _Tokens:
    """Issues the service's own token for a tenant, as the control service would."""

    def __init__(self, factory: testing.TokenFactory, service: str) -> None:
        self._factory, self._service = factory, service

    async def token_for(self, tenant_id: str) -> str:
        return self._factory.token(
            tenant_id=tenant_id, subject=tokens.service_subject(self._service),
            scopes=[tokens.service_scope(self._service)], actor_type="SERVICE", mfa=False,
        )  # fmt: skip


class _Switch(httpx.AsyncBaseTransport):
    """An in-process route to another service that a test can cut."""

    def __init__(self, app: Any) -> None:
        self._inner = httpx.ASGITransport(app=app)
        self.down = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("the service is not reachable")
        return await self._inner.handle_async_request(request)


class FakeBooks:
    """What the ledger says an account holds."""

    def __init__(self) -> None:
        self.held: dict[str, dict[str, Decimal]] = {}
        self.down = False

    def set(self, account_id: str, instrument_id: str, quantity: str) -> None:
        self.held.setdefault(account_id, {})[instrument_id] = Decimal(quantity)

    async def holdings(self, account_id: str, *, authorization: str) -> dict[str, Decimal]:
        assert authorization.startswith("Bearer ")
        if self.down:
            raise Unavailable("ledger")
        return dict(self.held.get(account_id, {}))


class _Quotes:
    """The quotes the simulated venue fills on, for a proposal to price with."""

    def __init__(self, harness: OmsHarness) -> None:
        self._harness = harness

    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        return await self._harness._quote(tenant_id, instrument_id)

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        try:
            return await self._harness.market.instrument(tenant_id, instrument_id)
        except Exception as exc:
            raise Unavailable("the data service") from exc


class OmsHarness:
    """Build one per test, then ``open()`` an account."""

    def __init__(self, database: testing.TestDatabase) -> None:
        self.risk = RiskHarness(database)
        self._factory = self.risk.tokens
        self.clock = self.risk.clock
        self.market = self.risk.market
        self.passport_store = InMemoryPassportStore()
        key = generate_signing_key(self.clock() - timedelta(days=1))
        self.passport_app = create_passport(
            store=self.passport_store, signing_key=key, keys=KeyRing([key.public_record()]),
            token_verifier=self._factory.verifier(), clock=self.clock,
        )  # fmt: skip
        self.to_passport = _Switch(self.passport_app)
        # The risk service signs its decisions into the real Passport, with its own token.
        self.risk.risk.record = HttpDecisionRecord("http://passport", _Tokens(self._factory, "risk"), transport=self.to_passport)  # type: ignore[arg-type]  # fmt: skip
        self.depth: str | None = None
        self.to_risk = _Switch(self.risk.app)
        oms_tokens = _Tokens(self._factory, "oms")
        self.venue = PaperVenue(self._quote, clock=self.clock, terms=self._terms)
        self.db = Database(database.service_dsn("oms"), service="oms", max_size=10)
        self.oms = Oms(
            database=self.db,
            venue=self.venue,
            risk=HttpRisk("http://risk", oms_tokens, transport=self.to_risk),
            passport=HttpPassport("http://passport", oms_tokens, transport=self.to_passport),
            verifier=self._factory.verifier(),
            clock=self.clock,
            market=self.venue_quotes(),
        )
        self.books = FakeBooks()
        self.rebalancer = Rebalancer(
            self.oms,
            mandates=HttpMandates("http://risk", oms_tokens, transport=self.to_risk),
            books=self.books,
            terms=self.market,
            market=self.venue_quotes(),
        )
        self.app = create_app(self.oms, rebalancer=self.rebalancer)
        self.client = TestClient(self.app)
        self.passport = TestClient(self.passport_app)
        self.risk_client = TestClient(self.risk.app)

    def venue_quotes(self) -> _Quotes:
        return _Quotes(self)

    async def _quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        try:
            quote = (await self.market.quotes(tenant_id, [instrument_id])).get(instrument_id)
        except Exception:
            return None
        if quote is not None and self.depth is not None:
            quote = models.Quote.model_validate({**quote.to_wire(), "bid_size": self.depth, "ask_size": self.depth})  # fmt: skip
        return quote

    async def _terms(self, tenant_id: str, instrument_id: str) -> ContractTerms | None:
        """As main.py wires it: the venue reads the instrument's terms from the market."""
        found = await self.market.instrument(tenant_id, instrument_id)
        return None if found is None else contract_terms(found)

    # Setting up ------------------------------------------------------------------------

    def open(self, *, equity: str = "1000000", **limit_changes: Any) -> tuple[str, str, str]:
        """A tenant with one funded account, one instrument and a risk policy.
        Returns (tenant_id, account_id, instrument_id)."""
        tenant, account = new_id("tenant"), new_id("account")
        instrument = self.market.add()
        self.risk.portfolio.set(account, equity)
        officer = self.user(tenant, R.RISK_OFFICER, account=account)
        response = self.risk_client.put(
            f"/v1/risk/policies/{account}", headers=officer | self.key() | {"If-Match": '"0"'},
            json=limits(**limit_changes),
        )  # fmt: skip
        assert response.status_code in (200, 201), response.text
        return tenant, account, instrument

    def user(self, tenant_id: str, *roles: models.Role, account: str | None = None) -> dict[str, str]:  # fmt: skip
        token = self._factory.token(
            tenant_id=tenant_id, roles=list(roles or (R.RETAIL_TRADER,)),
            account_ids=[account] if account else [], mfa=True,
        )  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def key() -> dict[str, str]:
        return {"Idempotency-Key": f"test-{secrets.token_hex(12)}"}

    @staticmethod
    def request(account: str, instrument: str, **fields: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "account_id": account, "instrument_id": instrument, "side": "BUY", "type": "LIMIT",
            "quantity": "10", "limit_price": "100.05", "time_in_force": "DAY",
            "client_order_id": f"cli-{secrets.token_hex(8)}",
        }  # fmt: skip
        body.update(fields)
        if body["type"] == "MARKET":
            body.pop("limit_price", None)
        return body

    # Driving ---------------------------------------------------------------------------

    def pump(self) -> None:
        asyncio.run(worker.pump(self.oms))

    def run(self, coro: Any) -> Any:
        return asyncio.run(coro)

    def rows(self, tenant_id: str, query: str, *args: Any) -> list[dict[str, Any]]:
        async def read() -> list[dict[str, Any]]:
            async with self.db.tenant(tenant_id) as conn:
                return list(await (await conn.execute(query, list(args))).fetchall())

        return asyncio.run(read())

    def timeline(self, tenant_id: str, decision_id: str) -> list[tuple[str, dict[str, Any]]]:
        events = asyncio.run(self.passport_store.events(tenant_id, decision_id))
        return [(str(e["event_type"]), dict(e["payload"])) for e in events]

    def close(self) -> None:
        asyncio.run(self.db.close())
        asyncio.run(self.risk.db.close())
