"""Fixtures for the ledger tests.

Every behaviour test runs twice: on the in-memory store and on a real PostgreSQL with the
ledger's migrations and row-level security, connected as the service's own role. Tokens are
really signed and really verified (``aadhi_sdk.testing.TokenFactory``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models, topics
from aadhi_ledger import book
from aadhi_ledger.main import create_app
from aadhi_ledger.pg import PostgresStore, migrate
from aadhi_ledger.ports import InstrumentTerms, Price
from aadhi_ledger.service import LedgerService
from aadhi_ledger.store import MemoryStore
from aadhi_sdk import testing
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
ACCOUNT, OTHER_ACCOUNT, ACCOUNT_B = new_id("account"), new_id("account"), new_id("account")
RELIANCE, TCS, SIMBANK, NIFTYFUT, BTCUSDT, DCXBTC = (new_id("instrument") for _ in range(6))
SIMFUT, SIMCALL, SIMPUT = (new_id("instrument") for _ in range(3))
EXPIRY = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
"""The close of the last Thursday of the month, when the simulated contracts end."""
TABLES = (
    "accounts, inbox, trades, ledger_entries, trade_bookings, positions, reconciliation_cases, "
    "event_sequences, outbox, reports, journal_notes, journal_note_revisions, orders, "
    "order_reconciliations, corporate_actions, statement_reconciliations, external_activity, fx_rates, "
    "settlement_prices"
)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeMarket:
    """Stands in for the data service: instrument terms and prices the test sets."""

    def __init__(self) -> None:
        self.instruments = {
            RELIANCE: InstrumentTerms(
                RELIANCE, "INR", Decimal(1), "EQUITY", "NSE", "RELIANCE", "XNSE"
            ),
            TCS: InstrumentTerms(TCS, "INR", Decimal(1), "EQUITY", "NSE", "TCS", "XNSE"),
            SIMBANK: InstrumentTerms(
                SIMBANK, "INR", Decimal(1), "EQUITY", "SIM", "SIMBANK", "XSIM"
            ),
            NIFTYFUT: InstrumentTerms(
                NIFTYFUT, "INR", Decimal(50), "FUTURE", "SIM", "SIMNIFTYFUT", "XSIM"
            ),
            BTCUSDT: InstrumentTerms(
                BTCUSDT, "USDT", Decimal(1), "CRYPTO_SPOT", "SIM", "BTCUSDT", "24x7"
            ),
            # Listed contracts on a simulated underlying: quantity in units, a lot of 500.
            SIMFUT: InstrumentTerms(
                SIMFUT,
                "INR",
                Decimal(1),
                "FUTURE",
                "SIM",
                "SIMINDEX26DECFUT",
                "XSIM",
                expiry=EXPIRY,
                settles=True,
            ),
            SIMCALL: InstrumentTerms(
                SIMCALL,
                "INR",
                Decimal(1),
                "OPTION",
                "SIM",
                "SIMINDEX26DEC310CE",
                "XSIM",
                expiry=EXPIRY,
                settles=True,
            ),
            SIMPUT: InstrumentTerms(
                SIMPUT,
                "INR",
                Decimal(1),
                "OPTION",
                "SIM",
                "SIMINDEX26DEC310PE",
                "XSIM",
                expiry=EXPIRY,
                settles=True,
            ),
            # Prices from an exchange whose terms forbid passing them on.
            DCXBTC: InstrumentTerms(
                DCXBTC, "INR", Decimal(1), "CRYPTO_SPOT", "COINDCX", "BTCINR", "24x7", "COINDCX"
            ),
        }
        self.quotes: dict[str, Price] = {}
        self.down = False
        self.settlements: dict[str, list[models.SettlementPrice]] = {}
        self.settlement_calls: list[tuple[str, date, date]] = []

    def set_price(
        self, instrument_id: str, price: str, *, stale: bool = False, synthetic: bool = True,
        as_of: datetime = T0, restricted: bool = False,
    ) -> None:  # fmt: skip
        currency = self.instruments[instrument_id].currency
        self.quotes[instrument_id] = Price(
            instrument_id, Decimal(price), currency, as_of, stale, synthetic, None, restricted
        )

    def settle(
        self, instrument_id: str, day: date, price: str, *, final: bool = False,
        currency: str = "INR", stated_for: str | None = None,
    ) -> None:  # fmt: skip
        """The data service states what the contract was settled at on ``day``."""
        self.settlements.setdefault(instrument_id, []).append(
            models.SettlementPrice.model_validate(
                {
                    "instrument_id": stated_for or instrument_id, "trading_date": day,
                    "settled_at": datetime.combine(day, EXPIRY.timetz()),
                    "kind": "FINAL" if final else "DAILY",
                    "price": price, "currency": currency,
                    "data_source": "SYNTHETIC",
                }
            )
        )  # fmt: skip

    async def terms(
        self, instrument_ids: set[str], *, authorization: str
    ) -> dict[str, InstrumentTerms]:
        assert authorization.startswith("Bearer ")
        return {i: self.instruments[i] for i in instrument_ids if i in self.instruments}

    async def settlement_prices(
        self, instrument_id: str, first: date, last: date, *, authorization: str
    ) -> list[models.SettlementPrice] | None:
        assert authorization.startswith("Bearer ")
        self.settlement_calls.append((instrument_id, first, last))
        if self.down:
            return None
        return [
            p for p in self.settlements.get(instrument_id, []) if first <= p.trading_date <= last
        ]

    async def prices(self, instrument_ids: set[str], *, authorization: str) -> dict[str, Price]:
        result = {}
        for i in instrument_ids:
            licensed = i in (RELIANCE, TCS)
            reason = (
                models.AbsenceReason.NOT_LICENSED
                if licensed
                else models.AbsenceReason.NOT_YET_AVAILABLE
            )
            missing = Price(i, None, None, None, False, False, reason)
            result[i] = missing if self.down else self.quotes.get(i, missing)
        return result


class FakeCharges:
    """Stands in for cost analysis: the charge a test sets for a trade's order."""

    def __init__(self) -> None:
        self.reports: list[models.TcaReport] = []
        self.down = False
        self.asked: list[str] = []

    def set(self, trade: models.EventEnvelope, total: str, *, known: bool = True) -> None:
        payload = trade.payload
        self.reports.append(
            models.TcaReport.model_validate(
                {
                    "tca_id": new_id("tca"), "subject_id": payload["trade_id"],
                    "account_id": payload["account_id"], "stage": "EXECUTION_OBSERVED",
                    "coverage": "FILL_ONLY", "side": payload["side"],
                    "intended_quantity": payload["quantity"],
                    "executed_quantity": payload["quantity"],
                    "explicit_costs": {"currency": "INR", "total": total},
                    "turnover": {
                        "amount": Decimal(payload["quantity"]) * Decimal(payload["price"]["amount"]),
                        "currency": "INR",
                    },
                    "cost_source": "SCHEDULE_ESTIMATE" if known else "NONE",
                    "fee_schedule": {"version": "test@1", "basis": "ASSUMED", "description": "Test."}
                    if known else None,
                    "calculated_at": T0, "model_version": "tca-1", "simulated": False,
                }
            )
        )  # fmt: skip

    async def of_account(
        self, account_id: str, *, authorization: str
    ) -> list[models.TcaReport] | None:
        assert authorization.startswith("Bearer ")
        self.asked.append(account_id)
        return None if self.down else [r for r in self.reports if r.account_id == account_id]


class FakeAudit:
    """Stands in for the control service's audit trail."""

    def __init__(self) -> None:
        self.records: list[tuple[str, models.AuditEventDraft]] = []
        self.down = False

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        if self.down:
            raise ApiError.dependency_unavailable("The audit trail")
        self.records.append((tenant_id, draft))


@pytest.fixture(scope="session")
def ledger_database() -> testing.TestDatabase:
    database = testing.postgres().create_database()
    asyncio.run(migrate(database.service_dsn("ledger")))
    return database


@dataclass
class World:
    client: TestClient
    store: Any
    kind: str
    market: FakeMarket
    clock: Clock
    tokens: testing.TokenFactory
    service: LedgerService
    audit: FakeAudit
    charges: FakeCharges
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

    def person(
        self, subject: str, tenant: str = TENANT_A, accounts: tuple[str, ...] = (ACCOUNT,)
    ) -> dict[str, str]:
        """A named user: notes belong to the person who wrote them."""
        token = self.tokens.token(
            subject=subject, tenant_id=tenant, roles=[models.Role.RETAIL_TRADER],
            account_ids=list(accounts),
        )  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    def service_caller(self, name: str, tenant: str = TENANT_A) -> dict[str, str]:
        token = self.tokens.token(
            tenant_id=tenant, actor_type="SERVICE", scopes=[f"service:{name}"]
        )
        return {"Authorization": f"Bearer {token}"}

    def key(self) -> dict[str, str]:
        self._key += 1
        return {"Idempotency-Key": f"ledger-test-key-{self._key:08d}"}

    # -- events -----------------------------------------------------------------------

    def _next(self, account: str) -> int:
        self._sequence[account] = self._sequence.get(account, 0) + 1
        return self._sequence[account]

    def imported(
        self, instrument: str, side: str, quantity: str, price: str, *, at: datetime | None = None,
        account: str = ACCOUNT, tenant: str = TENANT_A, row: int | None = None,
        supersedes: str | None = None, currency: str = "INR",
    ) -> models.EventEnvelope:  # fmt: skip
        sequence = self._next(account)
        trade = models.ImportedTrade(
            trade_id=new_id("trade"), account_id=account, import_id=new_id("import"),
            source_row=row if row is not None else sequence, row_sha256="a" * 64,
            broker_trade_id=f"T{sequence}", broker_order_id=f"O{sequence}",
            instrument_id=instrument, side=models.Side(side), quantity=Decimal(quantity),
            price=models.Money(amount=Decimal(price), currency=currency),
            executed_at=at or T0 + timedelta(minutes=sequence),
            source_confidence=models.SourceConfidence.USER_IMPORTED, supersedes=supersedes,
        )  # fmt: skip
        return new_event(
            topics.IMPORT_TRADE_V1, trade, producer="ingress", tenant_id=tenant,
            correlation_id=trade.import_id, sequence=sequence, simulated=False,
        )  # fmt: skip

    def fill(
        self, instrument: str, side: str, quantity: str, price: str, *, at: datetime | None = None,
        account: str = ACCOUNT, fees: dict[str, str] | None = None, execution: str | None = None,
        currency: str = "INR", order: str | None = None,
    ) -> models.EventEnvelope:  # fmt: skip
        sequence = self._next(account)
        costs = {
            "currency": currency,
            "total": str(sum(map(Decimal, (fees or {}).values()), Decimal(0))),
        }
        payload = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": order or new_id("order"), "account_id": account,
                "instrument_id": instrument, "venue": "PAPER",
                "venue_execution_id": execution or f"X{sequence}", "side": side,
                "quantity": quantity, "price": {"amount": price, "currency": currency},
                "fees": costs | (fees or {}), "executed_at": at or T0 + timedelta(minutes=sequence),
                "simulated": True,
            }
        )  # fmt: skip
        return new_event(
            topics.TRADE_FILL_V1, payload, producer="oms", tenant_id=TENANT_A,
            correlation_id=payload.order_id, sequence=sequence,
        )  # fmt: skip

    def order(
        self, order_id: str, instrument: str, side: str, quantity: str, *, state: str,
        filled: str, decision: str | None = "", state_sequence: int = 5, account: str = ACCOUNT,
    ) -> models.EventEnvelope:  # fmt: skip
        """The order manager's ``order.state/v1``. ``decision`` defaults to a new decision
        ID; None is an order that came from no recorded decision."""
        stamp = T0.isoformat()
        payload = models.Order.model_validate(
            {
                "order_id": order_id, "account_id": account, "state": state,
                "filled_quantity": filled, "remaining_quantity": str(Decimal(quantity) - Decimal(filled)),
                "venue": "PAPER", "created_at": stamp, "updated_at": stamp,
                "state_sequence": state_sequence, "mode": "PAPER", "simulated": True,
                "intent": {
                    "intent_id": new_id("intent"), "tenant_id": TENANT_A, "account_id": account,
                    "instrument_id": instrument, "side": side, "type": "MARKET",
                    "quantity": quantity, "time_in_force": "DAY",
                    "client_order_id": f"c-{order_id}", "source": "AI_ASSISTED", "mode": "PAPER",
                    "decision_id": new_id("decision") if decision == "" else decision,
                    "decision_time": stamp, "expires_at": stamp, "intent_hash": "a" * 64,
                },
            }
        )  # fmt: skip
        return new_event(
            topics.ORDER_STATE_V1, payload, producer="oms", tenant_id=TENANT_A,
            correlation_id=order_id, sequence=self._next(account),
        )  # fmt: skip

    def action(
        self, instrument: str, kind: str, ex_date: str, *, new: int = 1, old: int = 1,
        cash: str | None = None, action_id: str | None = None, removed: bool = False,
        tenant: str = TENANT_A,
    ) -> models.EventEnvelope:  # fmt: skip
        """The data service's corporate action event, with the factor ``new`` over ``old``:
        a 1 into 5 split is new=5; one bonus share for two held is new=3, old=2."""
        payload = models.CorporateAction.model_validate(
            {
                "corporate_action_id": action_id or new_id("corporate_action"),
                "instrument_id": instrument, "type": kind, "ex_date": ex_date,
                "factor_numerator": new, "factor_denominator": old, "cash_per_share": cash,
                "currency": "INR", "origin": "USER_RECORDED", "data_source": "USER_HISTORY",
                "simulated": False,
            }
        )  # fmt: skip
        topic = (
            topics.MARKET_CORPORATE_ACTION_REMOVED_V1
            if removed
            else topics.MARKET_CORPORATE_ACTION_RECORDED_V1
        )
        return new_event(
            topic, payload, producer="data", tenant_id=tenant,
            correlation_id=payload.corporate_action_id, sequence=self._next(instrument),
            simulated=False,
        )  # fmt: skip

    def deliver(
        self, *events: models.EventEnvelope, by: str | None = None, tenant: str = TENANT_A
    ) -> Any:
        kind = events[0].event_type
        owner = by or (
            "oms" if kind in ("trade.fill/v1", "order.state/v1")
            else "data" if kind.startswith("market.") else "ingress"
        )  # fmt: skip
        return self.client.post(
            "/internal/v1/ledger/events",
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

    def portfolio(self, account: str = ACCOUNT) -> dict[str, Any]:
        return self.get(f"/v1/accounts/{account}/portfolio", headers=self.user(accounts=(account,)))  # type: ignore[no-any-return]

    def positions(self, account: str = ACCOUNT, **params: Any) -> list[dict[str, Any]]:
        return self.get(f"/v1/accounts/{account}/positions", params=params)["items"]  # type: ignore[no-any-return]

    def entries(self, account: str = ACCOUNT) -> list[dict[str, Any]]:
        """Every ledger entry of the account, oldest first."""
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.get(
                f"/v1/accounts/{account}/ledger",
                params={"limit": 500} | ({"cursor": cursor} if cursor else {}),
            )
            items += page["items"]
            cursor = page.get("next_cursor")
            if not cursor:
                return list(reversed(items))

    def outbox(self, tenant: str = TENANT_A) -> list[models.EventEnvelope]:
        async def read() -> list[models.EventEnvelope]:
            async with self.store.transaction(tenant) as tx:
                return await tx.list_events()  # type: ignore[no-any-return]

        return self.client.portal.call(read)  # type: ignore[union-attr,no-any-return]


def build_world(
    kind: str, database: testing.TestDatabase | None, method: book.CostBasis = book.CostBasis.FIFO
) -> Iterator[World]:
    store: Any
    if kind == "postgres":
        assert database is not None
        with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
            # Facts are append-only for the service; only a superuser clearing a test
            # database may switch the triggers off.
            conn.execute("SET session_replication_role = replica")
            conn.execute("TRUNCATE " + ", ".join(f"ledger.{t.strip()}" for t in TABLES.split(",")))
        store = PostgresStore(database.service_dsn("ledger"))
    else:
        store = MemoryStore()
    market, clock, tokens = FakeMarket(), Clock(), testing.TokenFactory()
    charges = FakeCharges()
    service = LedgerService(store, market, charges=charges, cost_basis=method, clock=clock)
    audit = FakeAudit()
    app = create_app(
        token_verifier=tokens.verifier(), store=store, market=market, service=service, audit=audit
    )
    with TestClient(app) as client:
        yield World(client, store, kind, market, clock, tokens, service, audit, charges)


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest) -> Iterator[World]:
    database = request.getfixturevalue("ledger_database") if request.param == "postgres" else None
    yield from build_world(request.param, database)
