"""Test support for the risk service: the real application on a real PostgreSQL, with the
two things it asks other services for (prices, account value) under the test's control.

Used by this service's tests, by the acceptance tests and by services that call risk (the
order manager tests run against this application, not a stand-in for it). Nothing here is
used outside tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_sdk import canonical, testing, tokens
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id
from fastapi import FastAPI

from aadhi_risk.context import Risk, Settings
from aadhi_risk.main import create_app, migrations_directory
from aadhi_risk.ports import AccountValue, DecisionRecord, Refused, Unavailable
from aadhi_risk.signing import HaltSigner
from aadhi_risk.triggers import Day

__all__ = [
    "FakeMarket",
    "FakePortfolio",
    "FakeRecord",
    "RiskHarness",
    "TestClock",
    "limits",
    "make_intent",
    "migrated_database",
]


class TestClock:
    """The service's clock, movable by the test."""

    __test__ = False

    def __init__(self) -> None:
        self.offset = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, **delta: float) -> None:
        self.offset += timedelta(**delta)


class FakeMarket:
    """Instruments and quotes as the data service would serve them."""

    def __init__(self, clock: TestClock) -> None:
        self.clock = clock
        self.instruments: dict[str, models.Instrument] = {}
        self.prices: dict[str, tuple[Decimal, Decimal]] = {}
        self.stale: set[str] = set()
        self.disputed: set[str] = set()
        self.liquidity: dict[str, dict[str, str]] = {}
        """Per instrument, any of ``bid_size``, ``ask_size`` and ``volume``. A feed that
        gives none of them is the default. ``last`` replaces the last trade, which is the
        middle of bid and ask unless it is given."""
        self.history: dict[str, list[Day]] = {}
        """Finished trading days per instrument. None are the default."""
        self.finals: dict[str, models.FinalSettlement] = {}
        """Final settlement prices of contracts that have ended."""
        self.quote_age = timedelta(0)
        self.down = False

    def add(
        self,
        symbol: str = "TEST",
        *,
        bid: str = "99.95",
        ask: str = "100.05",
        currency: str = "INR",
        tick_size: str = "0.05",
        lot_size: str = "1",
        min_quantity: str = "1",
        min_notional: str | None = None,
        multiplier: str = "1",
        status: str = "ACTIVE",
    ) -> str:
        instrument_id = new_id("instrument")
        self.instruments[instrument_id] = models.Instrument.model_validate(
            {
                "instrument_id": instrument_id,
                "symbol": symbol,
                "venue": "SIM",
                "asset_class": "EQUITY",
                "quote_currency": currency,
                "tick_size": tick_size,
                "lot_size": lot_size,
                "min_quantity": min_quantity,
                "min_notional": {"amount": min_notional, "currency": currency} if min_notional else None,
                "contract_multiplier": multiplier,
                "status": status,
                "data_source": "SYNTHETIC",
            }
        )  # fmt: skip
        self.prices[instrument_id] = (Decimal(bid), Decimal(ask))
        return instrument_id

    def set_price(self, instrument_id: str, bid: str, ask: str) -> None:
        self.prices[instrument_id] = (Decimal(bid), Decimal(ask))

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        if self.down:
            raise Unavailable("data service")
        return self.instruments.get(instrument_id)

    async def days(self, tenant_id: str, instrument_id: str, now: datetime) -> list[Day]:
        if self.down:
            raise Unavailable("data service")
        return self.history.get(instrument_id, [])

    async def final_settlements(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.FinalSettlement] | None:
        if self.down:
            raise Unavailable("data service")
        if any(i not in self.instruments for i in instrument_ids):
            return None  # the data service answers for all that were asked, or for none
        return {i: self.finals[i] for i in instrument_ids if i in self.finals}

    async def quotes(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.Quote]:
        if self.down:
            raise Unavailable("data service")
        as_of = self.clock() - self.quote_age
        found: dict[str, models.Quote] = {}
        for instrument_id in instrument_ids:
            if instrument_id not in self.prices or instrument_id not in self.instruments:
                continue
            bid, ask = self.prices[instrument_id]
            found[instrument_id] = models.Quote.model_validate(
                {
                    "instrument_id": instrument_id,
                    "bid": bid,
                    "ask": ask,
                    "last": (bid + ask) / 2,
                    "currency": self.instruments[instrument_id].quote_currency,
                    "as_of": as_of,
                    "received_at": as_of,
                    "stale": instrument_id in self.stale,
                    "disputed": instrument_id in self.disputed,
                    "data_source": "SYNTHETIC",
                    "sequence": 1,
                }
                | self.liquidity.get(instrument_id, {})
            )
        return found


class FakePortfolio:
    """Account value as the ledger would report it."""

    def __init__(self) -> None:
        self.values: dict[str, AccountValue] = {}
        self.down = False
        self.asked: list[list[str]] = []
        self.refuses: set[str] = set()
        """Accounts that no answer about several accounts can be given with."""

    def set(self, account_id: str, equity: str, currency: str = "INR", *, complete: bool = True) -> None:  # fmt: skip
        self.values[account_id] = AccountValue(currency=currency, equity=Decimal(equity), complete=complete)  # fmt: skip

    async def account_value(self, tenant_id: str, account_id: str) -> AccountValue | None:
        if self.down:
            raise Unavailable("ledger")
        return self.values.get(account_id)

    async def account_values(
        self, tenant_id: str, account_ids: Sequence[str]
    ) -> dict[str, AccountValue]:
        self.asked.append(list(account_ids))
        if self.down or self.refuses & set(account_ids):
            raise Unavailable("ledger")
        return {i: self.values[i] for i in account_ids if i in self.values}


class FakeRecord:
    """Stands in for the Passport: keeps what it was asked to sign, or refuses."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.fail = False

    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_time: datetime,
        events: Sequence[tuple[str, dict[str, Any]]],
        idempotency_key: str,
    ) -> list[dict[str, Any]]:
        if self.fail:
            raise Unavailable("the Passport is not answering")
        signed = []
        for event_type, payload in events:
            event = {
                "decision_id": decision_id, "event_type": event_type, "event_time": event_time,
                "payload": payload, "idempotency_key": idempotency_key,
            }  # fmt: skip
            event_hash = hashlib.sha256(repr(sorted(event.items())).encode()).hexdigest()
            signed.append({"tenant_id": tenant_id, **event, "event_hash": event_hash, "signature": "test"})  # fmt: skip
        self.events.extend(signed)
        return signed

    def of(self, decision_id: str) -> list[tuple[str, dict[str, Any]]]:
        return [(e["event_type"], e["payload"]) for e in self.events if e["decision_id"] == decision_id]  # fmt: skip


class FakeAudit:
    """The audit trail of the control service: keeps what it is given, once per key."""

    def __init__(self) -> None:
        self.records: dict[str, tuple[str, dict[str, Any]]] = {}
        self.down = False
        self.refuse = False
        self.tried: list[str] = []
        """The tenant of every attempt, delivered or not."""

    async def record(self, tenant_id: str, draft: dict[str, Any], *, key: str) -> None:
        self.tried.append(tenant_id)
        if self.down:
            raise Unavailable("control service")
        if self.refuse:
            raise Refused("control service: 422")
        models.AuditEventDraft.model_validate(draft)
        self.records.setdefault(key, (tenant_id, draft))

    def actions(self, tenant_id: str) -> list[str]:
        return [d["action"] for t, d in self.records.values() if t == tenant_id]

    def of(self, tenant_id: str, action: str) -> list[dict[str, Any]]:
        return [d for t, d in self.records.values() if t == tenant_id and d["action"] == action]


def migrated_database() -> testing.TestDatabase:
    """A fresh database with the risk service's tables, on the test run's PostgreSQL."""
    database = testing.postgres().create_database()
    asyncio.run(
        migrate(database.service_dsn("risk"), service="risk", directory=migrations_directory())
    )
    return database


def limits(currency: str = "INR", **changes: Any) -> dict[str, Any]:
    """Wire form of a set of limits generous enough for small orders, with ``changes``."""
    base: dict[str, Any] = {
        "max_order_notional": {"amount": "100000", "currency": currency},
        "max_position_notional": {"amount": "200000", "currency": currency},
        "max_gross_exposure": {"amount": "500000", "currency": currency},
        "max_concentration_pct": "50",
        "max_daily_loss": {"amount": "20000", "currency": currency},
        "max_drawdown_pct": "20",
        "max_leverage": "1",
        "max_orders_per_minute": 600,
    }
    for name, value in changes.items():
        base[name] = {"amount": value, "currency": currency} if name in _AMOUNTS else value
    return {name: value for name, value in base.items() if value is not None}


_AMOUNTS = {"max_order_notional", "max_position_notional", "max_gross_exposure", "max_daily_loss"}


def make_intent(
    *,
    tenant_id: str,
    account_id: str,
    instrument_id: str,
    now: datetime,
    side: str = "BUY",
    type: str = "LIMIT",
    quantity: str = "10",
    limit_price: str | None = "100.00",
    stop_price: str | None = None,
    **fields: Any,
) -> models.OrderIntent:
    """An order intent as the order manager builds it, with its hash."""
    if type == "MARKET":
        limit_price = None
    wire: dict[str, Any] = {
        "intent_id": new_id("intent"),
        "tenant_id": tenant_id,
        "account_id": account_id,
        "instrument_id": instrument_id,
        "side": side,
        "type": type,
        "quantity": quantity,
        "limit_price": limit_price,
        "stop_price": stop_price,
        "time_in_force": "DAY",
        "client_order_id": f"cli-{secrets.token_hex(8)}",
        "source": "MANUAL",
        "mode": "PAPER",
        "decision_id": new_id("decision"),
        "decision_time": now,
        "expires_at": now + timedelta(minutes=5),
        "intent_hash": "0" * 64,
    }
    wire.update(fields)
    draft = models.OrderIntent.model_validate(wire)
    return draft.model_copy(update={"intent_hash": canonical.hash_excluding(draft, "intent_hash")})


class RiskHarness:
    """The risk application with everything around it: build one per test."""

    def __init__(
        self,
        database: testing.TestDatabase,
        *,
        approval_ttl_seconds: int = 30,
        record: DecisionRecord | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.database = database
        self.tokens = testing.TokenFactory()
        self.clock = TestClock()
        self.market = FakeMarket(self.clock)
        self.portfolio = FakePortfolio()
        self.signer = HaltSigner.ephemeral()
        self.record = FakeRecord()
        self.audit = FakeAudit()
        self.db = Database(database.service_dsn("risk"), service="risk", max_size=10)
        self.risk = Risk(
            database=self.db,
            market=self.market,
            portfolio=self.portfolio,
            signer=self.signer,
            verifier=self.tokens.verifier(),
            record=record or self.record,
            audit=self.audit,
            clock=self.clock,
            settings=settings or Settings(approval_ttl_seconds=approval_ttl_seconds),
        )
        self.app: FastAPI = create_app(self.risk)

    @staticmethod
    def key() -> dict[str, str]:
        return {"Idempotency-Key": f"test-{secrets.token_hex(12)}"}

    def user(
        self,
        tenant_id: str,
        *roles: models.Role,
        account_ids: Sequence[str] = (),
        subject: str | None = None,
        mfa: bool = True,
    ) -> dict[str, str]:
        """Headers of a signed-in person."""
        token = self.tokens.token(
            tenant_id=tenant_id, roles=list(roles), account_ids=list(account_ids),
            subject=subject, mfa=mfa,
        )  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    def service(self, tenant_id: str, name: str = "oms") -> dict[str, str]:
        """Headers of a platform service acting for one tenant."""
        token = self.tokens.token(
            tenant_id=tenant_id, subject=tokens.service_subject(name),
            scopes=[tokens.service_scope(name)], actor_type="SERVICE", mfa=False,
        )  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    def intent(self, tenant_id: str, account_id: str, instrument_id: str, **fields: Any) -> models.OrderIntent:  # fmt: skip
        return make_intent(
            tenant_id=tenant_id, account_id=account_id, instrument_id=instrument_id,
            now=self.clock(), **fields,
        )  # fmt: skip
