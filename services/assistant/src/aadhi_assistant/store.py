"""Where runs and usage are kept: the interface, and the store used in development.

A model call is paid for whether or not this service survives it, so the budget is taken
before the call (``reserve``) and settled with the run (``save``). A reservation that is
never settled stays counted until the month ends: the budget errs towards refusing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

__all__ = ["IdempotencyMismatch", "MemoryStore", "Reservation", "Spent", "Store", "Usage"]

Run = dict[str, Any]


class IdempotencyMismatch(Exception):
    """The key was used for a different request."""


@dataclass(frozen=True, slots=True)
class Reservation:
    """What a call may cost at most. Zero for a run that calls no outside model."""

    month: str
    tokens: int = 0
    cost: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class Spent:
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class Usage:
    runs: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reserved_tokens: int = 0
    cost: Decimal = Decimal(0)


class Store(Protocol):
    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Run | None:
        """The run stored for this key. Raises ``IdempotencyMismatch`` for another request."""

    async def recent(self, tenant_id: str, user_id: str, since: datetime) -> int:
        """How many runs the person started since ``since``."""

    async def reserve(
        self, tenant_id: str, reservation: Reservation, *, token_limit: int, budget: Decimal
    ) -> str | None:
        """Set the reservation aside, or name the limit that does not allow it:
        ``WORKSPACE`` (the workspace's monthly tokens) or ``PLATFORM`` (the monthly budget)."""

    async def save(
        self,
        tenant_id: str,
        idempotency_key: str,
        request_hash: str,
        run: Run,
        *,
        account_scope: str | None,
        created_at: datetime,
        reservation: Reservation,
        spent: Spent,
    ) -> Run:
        """Keep the run, release the reservation and count what was spent. If the same
        request was stored a moment ago, that run is returned and only the money counts."""

    async def get(self, tenant_id: str, run_id: str) -> Run | None: ...

    async def usage(self, tenant_id: str, month: str) -> Usage: ...

    async def platform(self, month: str) -> tuple[Decimal, Decimal]:
        """(spent, reserved) of the whole platform in ``month``."""


class MemoryStore:
    """Everything in memory: for development and tests. Lost at restart."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], Run] = {}
        self._keys: dict[tuple[str, str], tuple[str, str]] = {}
        self._usage: dict[tuple[str, str], Usage] = {}
        self._platform: dict[str, tuple[Decimal, Decimal]] = {}
        self._lock = asyncio.Lock()

    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Run | None:
        kept = self._keys.get((tenant_id, idempotency_key))
        if kept is None:
            return None
        if kept[0] != request_hash:
            raise IdempotencyMismatch
        return self._runs[tenant_id, kept[1]]

    async def recent(self, tenant_id: str, user_id: str, since: datetime) -> int:
        return sum(
            1
            for (tenant, _), run in self._runs.items()
            if tenant == tenant_id
            and run["requested_by"] == user_id
            and datetime.fromisoformat(run["created_at"]) >= since
        )

    async def reserve(
        self, tenant_id: str, reservation: Reservation, *, token_limit: int, budget: Decimal
    ) -> str | None:
        async with self._lock:
            used = self._usage.get((tenant_id, reservation.month), Usage())
            total = used.input_tokens + used.output_tokens + used.reserved_tokens
            if total + reservation.tokens > token_limit:
                return "WORKSPACE"
            spent, reserved = self._platform.get(reservation.month, (Decimal(0), Decimal(0)))
            if spent + reserved + reservation.cost > budget:
                return "PLATFORM"
            self._usage[tenant_id, reservation.month] = Usage(
                used.runs, used.input_tokens, used.output_tokens,
                used.reserved_tokens + reservation.tokens, used.cost,
            )  # fmt: skip
            self._platform[reservation.month] = (spent, reserved + reservation.cost)
            return None

    async def save(
        self,
        tenant_id: str,
        idempotency_key: str,
        request_hash: str,
        run: Run,
        *,
        account_scope: str | None,
        created_at: datetime,
        reservation: Reservation,
        spent: Spent,
    ) -> Run:
        async with self._lock:
            used = self._usage.get((tenant_id, reservation.month), Usage())
            kept = self._keys.get((tenant_id, idempotency_key))
            self._usage[tenant_id, reservation.month] = Usage(
                used.runs + (kept is None),
                used.input_tokens + spent.input_tokens,
                used.output_tokens + spent.output_tokens,
                max(used.reserved_tokens - reservation.tokens, 0),
                used.cost + spent.cost,
            )
            total, reserved = self._platform.get(reservation.month, (Decimal(0), Decimal(0)))
            self._platform[reservation.month] = (
                total + spent.cost,
                max(reserved - reservation.cost, Decimal(0)),
            )
            if kept is not None:
                return self._runs[tenant_id, kept[1]]
            self._runs[tenant_id, run["run_id"]] = {**run, "account_scope": account_scope}
            self._keys[tenant_id, idempotency_key] = (request_hash, run["run_id"])
            return self._runs[tenant_id, run["run_id"]]

    async def get(self, tenant_id: str, run_id: str) -> Run | None:
        return self._runs.get((tenant_id, run_id))

    async def usage(self, tenant_id: str, month: str) -> Usage:
        return self._usage.get((tenant_id, month), Usage())

    async def platform(self, month: str) -> tuple[Decimal, Decimal]:
        return self._platform.get(month, (Decimal(0), Decimal(0)))
