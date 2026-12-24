"""What a guided start needs from outside: the instrument of a market, as the caller may
see it, and a place to keep plans.

Both are this package's own. The instrument is asked of the data service with the caller's
token, so a person is only ever offered what they are entitled to see.
"""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from psycopg.types.json import Jsonb

from aadhi_research.guided import rules

__all__ = [
    "CannotMonitor", "GuidedStore", "HttpInstrumentFinder", "InMemoryGuidedStore",
    "InstrumentFinder", "Monitor", "PostgresGuidedStore", "Repeat", "UnavailableFinder",
    "UnavailableGuidedStore",
]  # fmt: skip

_NAME = "The market data service"


class InstrumentFinder(Protocol):
    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        """The instrument with exactly this symbol on this venue, or None when the caller
        cannot see one."""
        ...


class UnavailableFinder:
    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        raise ApiError.dependency_unavailable(_NAME)


class HttpInstrumentFinder:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, timeout=10.0
            ) as client:
                response = await client.get(
                    "/v1/markets/instruments",
                    params={"venue": venue, "q": symbol, "limit": 100},
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable(_NAME) from None
        if response.status_code in (401, 403):
            raise ApiError.forbidden("You do not have access to this market data.")
        if response.status_code != 200:
            raise ApiError.dependency_unavailable(_NAME)
        try:
            page = models.InstrumentPage.model_validate(response.json())
        except ValueError:
            raise ApiError.dependency_unavailable(_NAME) from None
        for instrument in page.items:
            if instrument.venue == venue and instrument.symbol == symbol:
                return instrument
        return None


class CannotMonitor(Exception):
    """The repeat of a test gave no verdict: it could not be run, or it is not the test of
    the rules the bot runs. Nobody's pass and nobody's failure."""


class Repeat(Protocol):
    """What a check reads of a repeated test (``aadhi_research.backtest.service.MonitoringRun``)."""

    @property
    def strategy_version_id(self) -> str: ...
    @property
    def spec_hash(self) -> str: ...
    @property
    def tested_to(self) -> datetime: ...
    @property
    def assessment(self) -> models.BacktestAssessment: ...
    @property
    def out_of_sample(self) -> models.BacktestMetrics | None: ...
    @property
    def result_hash(self) -> str: ...


class Monitor(Protocol):
    """Repeats a finished backtest on the newest prices, with nobody signed in.

    The backtest service does it: same strategy version, instruments, mode, folds, seed,
    cost model and length of period. The repeat is stored nowhere, so it is no attempt at
    the strategy and no evidence for an approval. Raises ``ApiError`` when it cannot be run.
    """

    async def monitor(self, tenant_id: str, backtest_id: str) -> Repeat: ...


class GuidedStore(Protocol):
    async def put(
        self, tenant_id: str, plan: models.GuidedStartPlan,
        event: models.EventEnvelope | None = None,
    ) -> None:  # fmt: skip
        """Store the plan and, in the same step, the event that announces a change of it."""

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None: ...

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        """Tenant and ID of the plans whose bot is due for a check, the longest waiting first."""


class UnavailableGuidedStore:
    """A deployed service without a database keeps nothing and refuses."""

    async def put(
        self, tenant_id: str, plan: models.GuidedStartPlan,
        event: models.EventEnvelope | None = None,
    ) -> None:  # fmt: skip
        raise ApiError.dependency_unavailable("The database")

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        raise ApiError.dependency_unavailable("The database")

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        return []


class InMemoryGuidedStore:
    """For tests and local development only. Events go to ``sink``, which is the research
    store's outbox when there is one."""

    def __init__(
        self, sink: Callable[[models.EventEnvelope], Awaitable[None]] | None = None
    ) -> None:
        self._lock = threading.Lock()
        self._plans: dict[tuple[str, str], models.GuidedStartPlan] = {}
        self._sink = sink
        self.events: list[models.EventEnvelope] = []

    async def put(
        self, tenant_id: str, plan: models.GuidedStartPlan,
        event: models.EventEnvelope | None = None,
    ) -> None:  # fmt: skip
        with self._lock:
            self._plans[(tenant_id, plan.guided_start_id)] = plan.model_copy(deep=True)
            if event is not None:
                self.events.append(event)
        if event is not None and self._sink is not None:
            await self._sink(event)

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        found = self._plans.get((tenant_id, guided_start_id))
        return found.model_copy(deep=True) if found is not None else None

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        with self._lock:
            waiting = [
                (when, key) for key, plan in self._plans.items()
                if (when := rules.next_check(plan.watch)) is not None and when <= now
            ]  # fmt: skip
        return [key for _, key in sorted(waiting)[:limit]]


class PostgresGuidedStore:
    """Follows ``migrations/0008_guided_starts.sql`` and ``0009_guided_watch.sql``. Every
    statement but ``due`` is scoped to the caller's tenant, so row-level security covers it.
    ``due`` has no tenant and may read only which plans are due (policy ``worker_read``)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def put(
        self, tenant_id: str, plan: models.GuidedStartPlan,
        event: models.EventEnvelope | None = None,
    ) -> None:  # fmt: skip
        record: Any = plan.model_dump_json(by_alias=True)
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO guided_starts (tenant_id, guided_start_id, created_by, status, record, watch_due_at) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, guided_start_id) "
                "DO UPDATE SET status = EXCLUDED.status, record = EXCLUDED.record, "
                "watch_due_at = EXCLUDED.watch_due_at, updated_at = now()",
                [tenant_id, plan.guided_start_id, plan.created_by, str(plan.status.value), record,
                 rules.next_check(plan.watch)],
            )  # fmt: skip
            if event is not None:
                # The change and the event that announces it are stored together.
                data = event.model_dump(mode="json", by_alias=True)
                await conn.execute(
                    "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (event_id) DO NOTHING",
                    [data["event_id"], tenant_id, data["event_type"], Jsonb(data)],
                )

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM guided_starts WHERE tenant_id = %s AND guided_start_id = %s",
                    [tenant_id, guided_start_id],
                )
            ).fetchone()
        return (
            models.GuidedStartPlan.model_validate_json(row["record"]) if row is not None else None
        )

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        async with self._db.no_tenant() as conn:
            await conn.execute("SELECT set_config('app.research_guided_worker', 'on', true)")
            cursor = await conn.execute(
                "SELECT tenant_id, guided_start_id FROM guided_starts "
                "WHERE watch_due_at IS NOT NULL AND watch_due_at <= %s ORDER BY watch_due_at LIMIT %s",
                [now, limit],
            )
            return [(r["tenant_id"], r["guided_start_id"]) for r in await cursor.fetchall()]
