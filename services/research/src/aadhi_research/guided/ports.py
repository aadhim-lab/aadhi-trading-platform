"""What a guided start needs from outside: the instrument of a market, as the caller may
see it, and a place to keep plans.

Both are this package's own. The instrument is asked of the data service with the caller's
token, so a person is only ever offered what they are entitled to see.
"""

from __future__ import annotations

import threading
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError

__all__ = [
    "GuidedStore", "HttpInstrumentFinder", "InMemoryGuidedStore", "InstrumentFinder",
    "PostgresGuidedStore", "UnavailableFinder", "UnavailableGuidedStore",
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


class GuidedStore(Protocol):
    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None: ...

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None: ...


class UnavailableGuidedStore:
    """A deployed service without a database keeps nothing and refuses."""

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        raise ApiError.dependency_unavailable("The database")

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        raise ApiError.dependency_unavailable("The database")


class InMemoryGuidedStore:
    """For tests and local development only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._plans: dict[tuple[str, str], models.GuidedStartPlan] = {}

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        with self._lock:
            self._plans[(tenant_id, plan.guided_start_id)] = plan.model_copy(deep=True)

    async def get(self, tenant_id: str, guided_start_id: str) -> models.GuidedStartPlan | None:
        found = self._plans.get((tenant_id, guided_start_id))
        return found.model_copy(deep=True) if found is not None else None


class PostgresGuidedStore:
    """Follows ``migrations/0008_guided_starts.sql``. Every statement is scoped to the
    caller's tenant, so row-level security covers it."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def put(self, tenant_id: str, plan: models.GuidedStartPlan) -> None:
        record: Any = plan.model_dump_json(by_alias=True)
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO guided_starts (tenant_id, guided_start_id, created_by, status, record) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, guided_start_id) "
                "DO UPDATE SET status = EXCLUDED.status, record = EXCLUDED.record, updated_at = now()",
                [tenant_id, plan.guided_start_id, plan.created_by, str(plan.status.value), record],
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
