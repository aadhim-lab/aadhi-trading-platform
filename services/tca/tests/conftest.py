"""Fixtures for the cost analysis tests.

Every behaviour test runs twice: on the in-memory store and on a real PostgreSQL with the
service's migrations and row-level security, connected as the service's own role. Tokens
are really signed and really verified (``aadhi_sdk.testing.TokenFactory``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models, topics
from aadhi_sdk import testing
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_tca.main import create_app
from aadhi_tca.pg import PostgresStore, migrate
from aadhi_tca.ports import InstrumentTerms
from aadhi_tca.store import MemoryStore
from fastapi.testclient import TestClient

# 09:30 in Mumbai on 23 December 2026.
T0 = datetime(2026, 12, 23, 4, 0, tzinfo=UTC)
TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
ACCOUNT, OTHER_ACCOUNT = new_id("account"), new_id("account")
RELIANCE, TCS, SENSEXETF, SIMBANK, NIFTYFUT, BTCUSDT, DCXBTC = (
    new_id("instrument") for _ in range(7)
)
TABLES = ("inbox", "waiting", "executions", "orders", "analyses", "event_sequences", "outbox")


class FakeMarket:
    """Stands in for the data service: instrument terms and the prices the test sets."""

    def __init__(self) -> None:
        self.instruments = {
            RELIANCE: InstrumentTerms(RELIANCE, "INR", Decimal(1), "EQUITY", "NSE", "RELIANCE"),
            TCS: InstrumentTerms(TCS, "INR", Decimal(1), "EQUITY", "NSE", "TCS"),
            SENSEXETF: InstrumentTerms(SENSEXETF, "INR", Decimal(1), "ETF", "BSE", "SENSEXETF"),
            SIMBANK: InstrumentTerms(SIMBANK, "INR", Decimal(1), "EQUITY", "SIM", "SIMBANK"),
            NIFTYFUT: InstrumentTerms(NIFTYFUT, "INR", Decimal(50), "FUTURE", "SIM", "SIMNIFTYFUT"),
            BTCUSDT: InstrumentTerms(BTCUSDT, "USDT", Decimal(1), "CRYPTO_SPOT", "SIM", "BTCUSDT"),
            # Prices from an exchange whose terms forbid passing them on.
            DCXBTC: InstrumentTerms(
                DCXBTC, "INR", Decimal(1), "CRYPTO_SPOT", "COINDCX", "BTCINR", "COINDCX"
            ),
        }
        self.prices: dict[tuple[str, datetime], Decimal] = {}
        self.asked: list[tuple[str, datetime]] = []

    def set_price(self, instrument_id: str, at: datetime, price: str) -> None:
        self.prices[instrument_id, at] = Decimal(price)

    async def terms(
        self, instrument_ids: set[str], *, authorization: str
    ) -> dict[str, InstrumentTerms]:
        assert authorization.startswith("Bearer ")
        return {i: self.instruments[i] for i in instrument_ids if i in self.instruments}

    async def last_price_before(
        self, instrument_id: str, moment: datetime, *, authorization: str
    ) -> Decimal | None:
        assert authorization.startswith("Bearer ")
        self.asked.append((instrument_id, moment))
        return self.prices.get((instrument_id, moment))


@pytest.fixture(scope="session")
def tca_database() -> testing.TestDatabase:
    database = testing.postgres().create_database()
    asyncio.run(migrate(database.service_dsn("tca")))
    return database


@dataclass
class World:
    client: TestClient
    store: Any
    kind: str
    market: FakeMarket
    tokens: testing.TokenFactory
    _sequence: dict[str, int] = field(default_factory=dict)
    _key: int = 0

    # -- callers ----------------------------------------------------------------------

    def user(
        self, tenant: str = TENANT_A, accounts: tuple[str, ...] = (ACCOUNT,)
    ) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=tenant, roles=[models.Role.RETAIL_TRADER], account_ids=list(accounts)
        )
        return {"Authorization": f"Bearer {token}"}

    def service_caller(self, name: str, tenant: str = TENANT_A) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=tenant, actor_type="SERVICE", scopes=[f"service:{name}"]
        )
        return {"Authorization": f"Bearer {token}"}

    def key(self) -> dict[str, str]:
        self._key += 1
        return {"Idempotency-Key": f"tca-test-key-{self._key:08d}"}

    # -- events -----------------------------------------------------------------------

    def _next(self, account: str) -> int:
        self._sequence[account] = self._sequence.get(account, 0) + 1
        return self._sequence[account]

    def imported(
        self, instrument: str, side: str, quantity: str, price: str, *, at: datetime | None = None,
        account: str = ACCOUNT, tenant: str = TENANT_A, order: str | None = None,
        supersedes: str | None = None, currency: str = "INR",
    ) -> models.EventEnvelope:  # fmt: skip
        sequence = self._next(account)
        trade = models.ImportedTrade(
            trade_id=new_id("trade"), account_id=account, import_id=new_id("import"),
            source_row=sequence, row_sha256="a" * 64, broker_trade_id=f"T{sequence}",
            broker_order_id=order or f"O{sequence}", instrument_id=instrument,
            side=models.Side(side), quantity=Decimal(quantity),
            price=models.Money(amount=Decimal(price), currency=currency),
            executed_at=at or T0 + timedelta(minutes=sequence),
            source_confidence=models.SourceConfidence.USER_IMPORTED, supersedes=supersedes,
        )  # fmt: skip
        return new_event(
            topics.IMPORT_TRADE_V1, trade, producer="ingress", tenant_id=tenant,
            correlation_id=trade.import_id, sequence=sequence, simulated=False,
        )  # fmt: skip

    def order(
        self, instrument: str, side: str, quantity: str, *, state: str = "WORKING",
        filled: str = "0", sequence: int = 1, order_id: str | None = None,
        created: datetime = T0, updated: datetime | None = None, account: str = ACCOUNT,
    ) -> models.EventEnvelope:  # fmt: skip
        order_id = order_id or new_id("order")
        payload = models.Order.model_validate(
            {
                "order_id": order_id, "account_id": account,
                "intent": {
                    "intent_id": new_id("intent"), "tenant_id": TENANT_A, "account_id": account,
                    "instrument_id": instrument, "side": side, "type": "MARKET",
                    "quantity": quantity, "time_in_force": "DAY", "client_order_id": order_id,
                    "source": "MANUAL", "mode": "PAPER", "decision_time": created,
                    "expires_at": created + timedelta(hours=6), "intent_hash": "b" * 64,
                },
                "state": state, "filled_quantity": filled,
                "remaining_quantity": str(Decimal(quantity) - Decimal(filled)),
                "venue": "PAPER", "created_at": created, "updated_at": updated or created,
                "state_sequence": sequence, "mode": "PAPER", "simulated": True,
            }
        )  # fmt: skip
        return new_event(
            topics.ORDER_STATE_V1, payload, producer="oms", tenant_id=TENANT_A,
            correlation_id=order_id, sequence=self._next(account),
        )  # fmt: skip

    def fill(
        self, order_id: str, instrument: str, side: str, quantity: str, price: str, *,
        at: datetime | None = None, account: str = ACCOUNT, fees: dict[str, str] | None = None,
        currency: str = "INR", fee_currency: str | None = None,
    ) -> models.EventEnvelope:  # fmt: skip
        sequence = self._next(account)
        costs = {
            "currency": fee_currency or currency,
            "total": str(sum(map(Decimal, (fees or {}).values()), Decimal(0))),
        }
        payload = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": order_id, "account_id": account,
                "instrument_id": instrument, "venue": "PAPER", "venue_execution_id": f"X{sequence}",
                "side": side, "quantity": quantity,
                "price": {"amount": price, "currency": currency}, "fees": costs | (fees or {}),
                "executed_at": at or T0 + timedelta(minutes=sequence), "simulated": True,
            }
        )  # fmt: skip
        return new_event(
            topics.TRADE_FILL_V1, payload, producer="oms", tenant_id=TENANT_A,
            correlation_id=order_id, sequence=sequence,
        )  # fmt: skip

    def deliver(
        self, *events: models.EventEnvelope, by: str | None = None, tenant: str = TENANT_A
    ) -> Any:
        owner = by or ("ingress" if events[0].event_type.startswith("import.") else "oms")
        return self.client.post(
            "/internal/v1/tca/events",
            json={"events": [e.to_wire() for e in events]},
            headers=self.service_caller(owner, tenant) | self.key(),
        )

    def apply(self, *events: models.EventEnvelope) -> dict[str, int]:
        response = self.deliver(*events)
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    # -- reading ----------------------------------------------------------------------

    def get(self, path: str, **kwargs: Any) -> Any:
        response = self.client.get(
            path, headers=kwargs.pop("headers", None) or self.user(), **kwargs
        )
        assert response.status_code == 200, response.text
        return response.json()

    def tca(self, subject_id: str) -> dict[str, Any]:
        return self.get(f"/v1/tca/orders/{subject_id}")  # type: ignore[no-any-return]

    def listed(self, account: str = ACCOUNT, **params: Any) -> list[dict[str, Any]]:
        return self.get("/v1/tca/orders", params={"account_id": account, "limit": 500} | params)[  # type: ignore[no-any-return]
            "items"
        ]

    def summary(self, account: str = ACCOUNT, **params: Any) -> dict[str, Any]:
        return self.get("/v1/tca/summary", params={"account_id": account} | params)  # type: ignore[no-any-return]

    def outbox(self, tenant: str = TENANT_A) -> list[models.EventEnvelope]:
        async def read() -> list[models.EventEnvelope]:
            async with self.store.transaction(tenant) as tx:
                return await tx.list_events()  # type: ignore[no-any-return]

        return self.client.portal.call(read)  # type: ignore[union-attr,no-any-return]


def build_world(kind: str, database: testing.TestDatabase | None) -> Iterator[World]:
    store: Any
    if kind == "postgres":
        assert database is not None
        with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
            # The history of analyses cannot be cleared by the service; only a superuser
            # clearing a test database may switch the triggers off.
            conn.execute("SET session_replication_role = replica")
            conn.execute("TRUNCATE " + ", ".join(f"tca.{t}" for t in TABLES))
        store = PostgresStore(database.service_dsn("tca"))
    else:
        store = MemoryStore()
    market, tokens = FakeMarket(), testing.TokenFactory()
    app = create_app(token_verifier=tokens.verifier(), store=store, market=market)
    with TestClient(app) as client:
        yield World(client, store, kind, market, tokens)


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest) -> Iterator[World]:
    database = request.getfixturevalue("tca_database") if request.param == "postgres" else None
    yield from build_world(request.param, database)


@pytest.fixture
def pg_world(tca_database: testing.TestDatabase) -> Iterator[World]:
    yield from build_world("postgres", tca_database)
