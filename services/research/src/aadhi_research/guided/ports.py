"""What a guided start needs from outside: the instrument of a market, as the caller may
see it, and a place to keep plans.

Both are this package's own. The instrument is asked of the data service with the caller's
token, so a person is only ever offered what they are entitled to see.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_contracts.base import ContractModel
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError

__all__ = [
    "GuidedStore", "HttpInstrumentFinder", "InMemoryGuidedStore", "InstrumentFinder",
    "PostgresGuidedStore", "UnavailableFinder", "UnavailableGuidedStore",
]  # fmt: skip

Change = Callable[[models.GuidedStartPlan], models.GuidedStartPlan | None]
"""What a plan becomes, or None to leave it as it is."""
NextCheck = Callable[[models.GuidedStartPlan], datetime | None]

_NAME = "The market data service"


class InstrumentFinder(Protocol):
    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        """The instrument with exactly this symbol on this venue, or None when the caller
        cannot see one or nothing serves its daily prices."""
        ...


class UnavailableFinder:
    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        raise ApiError.dependency_unavailable(_NAME)


class HttpInstrumentFinder:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        page = await self._get(
            models.InstrumentPage, token, "/v1/markets/instruments",
            {"venue": venue, "q": symbol, "limit": 100},
        )  # fmt: skip
        for instrument in page.items:
            if instrument.venue == venue and instrument.symbol == symbol:
                known = await self._get(models.ConnectorList, token, "/v1/markets/connectors")
                priced = any(
                    c.venue == venue and models.CandleInterval.field_1d in c.candle_intervals
                    for c in known.items
                )
                return instrument if priced else None
        return None

    async def _get[T: ContractModel](
        self, model: type[T], token: str, path: str, params: dict[str, Any] | None = None
    ) -> T:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, timeout=10.0
            ) as client:
                response = await client.get(
                    path, params=params, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable(_NAME) from None
        if response.status_code in (401, 403):
            raise ApiError.forbidden("You do not have access to this market data.")
        if response.status_code != 200:
            raise ApiError.dependency_unavailable(_NAME)
        try:
            return model.model_validate(response.json())
        except ValueError:
            raise ApiError.dependency_unavailable(_NAME) from None


class GuidedStore(Protocol):
    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None: ...

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None: ...

    async def newest(
        self, tenant_id: str, created_by: str, limit: int
    ) -> list[models.GuidedStartPlan]:
        """The plans one person made, newest first."""

    async def change(
        self, tenant_id: str, guided_start_id: str, change: Change
    ) -> models.GuidedStartPlan | None:
        """Change a plan while nobody else can. Returns it as it then is, None when unknown."""

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        """Tenant and ID of the plans whose autopilot is due, the longest waiting first."""


class UnavailableGuidedStore:
    """A deployed service without a database keeps nothing and refuses."""

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        raise ApiError.dependency_unavailable("The database")

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        raise ApiError.dependency_unavailable("The database")

    async def newest(
        self, tenant_id: str, created_by: str, limit: int
    ) -> list[models.GuidedStartPlan]:
        raise ApiError.dependency_unavailable("The database")

    async def change(
        self, tenant_id: str, guided_start_id: str, change: Change
    ) -> models.GuidedStartPlan | None:
        raise ApiError.dependency_unavailable("The database")

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        return []


class InMemoryGuidedStore:
    """For tests and local development only."""

    def __init__(self, next_check: NextCheck) -> None:
        self._next_check = next_check
        self._lock = threading.Lock()
        self._plans: dict[tuple[str, str], models.GuidedStartPlan] = {}

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        with self._lock:
            self._plans[(tenant_id, plan.guided_start_id)] = plan.model_copy(deep=True)

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        found = self._plans.get((tenant_id, guided_start_id))
        return found.model_copy(deep=True) if found is not None else None

    async def newest(
        self, tenant_id: str, created_by: str, limit: int
    ) -> list[models.GuidedStartPlan]:
        with self._lock:
            mine = [
                plan.model_copy(deep=True) for (tenant, _), plan in self._plans.items()
                if tenant == tenant_id and plan.created_by == created_by
            ]  # fmt: skip
        return sorted(mine, key=lambda plan: plan.created_at, reverse=True)[:limit]

    async def change(
        self, tenant_id: str, guided_start_id: str, change: Change
    ) -> models.GuidedStartPlan | None:
        with self._lock:
            found = self._plans.get((tenant_id, guided_start_id))
            if found is None:
                return None
            changed = change(found.model_copy(deep=True)) or found
            self._plans[(tenant_id, guided_start_id)] = changed.model_copy(deep=True)
            return changed.model_copy(deep=True)

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        with self._lock:
            waiting = [
                (when, key) for key, plan in self._plans.items()
                if (when := self._next_check(plan)) is not None and when <= now
            ]  # fmt: skip
        return [key for _, key in sorted(waiting)[:limit]]


class PostgresGuidedStore:
    """Follows ``migrations/0008_guided_starts.sql`` and ``0009_guided_autopilot.sql``. Every
    statement but ``due`` is scoped to the caller's tenant, so row-level security covers it.
    ``due`` has no tenant and may read only which plans are due (policy ``worker_read``)."""

    def __init__(self, database: Database, next_check: NextCheck) -> None:
        self._db, self._next_check = database, next_check

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        async with self._db.tenant(tenant_id) as conn:
            await self._store(conn, tenant_id, plan)

    async def _store(self, conn: Connection, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        record: Any = plan.model_dump_json(by_alias=True)
        await conn.execute(
            "INSERT INTO guided_starts (tenant_id, guided_start_id, created_by, status, record, autopilot_due_at) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, guided_start_id) "
            "DO UPDATE SET status = EXCLUDED.status, record = EXCLUDED.record, "
            "autopilot_due_at = EXCLUDED.autopilot_due_at, updated_at = now()",
            [tenant_id, plan.guided_start_id, plan.created_by, str(plan.status.value), record,
             self._next_check(plan)],
        )  # fmt: skip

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

    async def newest(
        self, tenant_id: str, created_by: str, limit: int
    ) -> list[models.GuidedStartPlan]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT record FROM guided_starts WHERE tenant_id = %s AND created_by = %s "
                    "ORDER BY created_at DESC LIMIT %s",
                    [tenant_id, created_by, limit],
                )
            ).fetchall()
        return [models.GuidedStartPlan.model_validate_json(row["record"]) for row in rows]

    async def change(
        self, tenant_id: str, guided_start_id: str, change: Change
    ) -> models.GuidedStartPlan | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM guided_starts WHERE tenant_id = %s AND guided_start_id = %s FOR UPDATE",
                    [tenant_id, guided_start_id],
                )
            ).fetchone()
            if row is None:
                return None
            kept = models.GuidedStartPlan.model_validate_json(row["record"])
            changed = change(kept)
            if changed is None:
                return kept
            await self._store(conn, tenant_id, changed)
            return changed

    async def due(self, now: datetime, limit: int) -> list[tuple[str, str]]:
        async with self._db.no_tenant() as conn:
            await conn.execute("SELECT set_config('app.research_guided_worker', 'on', true)")
            cursor = await conn.execute(
                "SELECT tenant_id, guided_start_id FROM guided_starts "
                "WHERE autopilot_due_at IS NOT NULL AND autopilot_due_at <= %s "
                "ORDER BY autopilot_due_at LIMIT %s",
                [now, limit],
            )
            return [(r["tenant_id"], r["guided_start_id"]) for r in await cursor.fetchall()]
