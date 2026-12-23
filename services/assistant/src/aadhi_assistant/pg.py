"""The permanent store: PostgreSQL, following ``migrations/0001_assistant.sql``.

Every statement runs in a transaction scoped to the caller's tenant (``aadhi_sdk.db``).
The two budget checks are single conditional updates, so two calls at once cannot both
take the last of a budget.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from aadhi_sdk import db
from aadhi_sdk.db import Database
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb

from aadhi_assistant.store import IdempotencyMismatch, Reservation, Spent, Usage

__all__ = ["PostgresStore", "migrate"]

SERVICE = "assistant"
Run = dict[str, Any]


async def migrate(dsn: str) -> list[str]:
    directory = db.migrations_directory(SERVICE) or Path(__file__).parents[2] / "migrations"
    return await db.migrate(dsn, service=SERVICE, directory=directory)


def _with_scope(row: dict[str, Any]) -> Run:
    return {**row["run"], "account_scope": row["account_scope"]}


class PostgresStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    async def ping(self) -> bool:
        return await self._db.ping()

    async def close(self) -> None:
        await self._db.close()

    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Run | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT request_hash, run, account_scope FROM runs "
                    "WHERE tenant_id = %s AND idempotency_key = %s",
                    [tenant_id, idempotency_key],
                )
            ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyMismatch
        return _with_scope(row)

    async def recent(self, tenant_id: str, user_id: str, since: datetime) -> int:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM runs "
                    "WHERE tenant_id = %s AND requested_by = %s AND created_at >= %s",
                    [tenant_id, user_id, since],
                )
            ).fetchone()
        return int(row["n"]) if row else 0

    async def reserve(
        self, tenant_id: str, reservation: Reservation, *, token_limit: int, budget: Decimal
    ) -> str | None:
        month = reservation.month
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO tenant_usage (tenant_id, month) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [tenant_id, month],
            )
            taken = await (
                await conn.execute(
                    "UPDATE tenant_usage SET reserved_tokens = reserved_tokens + %s "
                    "WHERE tenant_id = %s AND month = %s "
                    "AND input_tokens + output_tokens + reserved_tokens + %s <= %s RETURNING 1",
                    [reservation.tokens, tenant_id, month, reservation.tokens, token_limit],
                )
            ).fetchone()
            if taken is None:
                return "WORKSPACE"
            await conn.execute(
                "INSERT INTO platform_spend (month) VALUES (%s) ON CONFLICT DO NOTHING", [month]
            )
            taken = await (
                await conn.execute(
                    "UPDATE platform_spend SET reserved = reserved + %s "
                    "WHERE month = %s AND spent + reserved + %s <= %s RETURNING 1",
                    [reservation.cost, month, reservation.cost, budget],
                )
            ).fetchone()
            if taken is None:
                await conn.execute(
                    "UPDATE tenant_usage SET reserved_tokens = reserved_tokens - %s "
                    "WHERE tenant_id = %s AND month = %s",
                    [reservation.tokens, tenant_id, month],
                )
                return "PLATFORM"
        return None

    async def _settle(
        self, conn: db.Connection, tenant_id: str, reservation: Reservation, spent: Spent, runs: int
    ) -> None:
        await conn.execute(
            "INSERT INTO tenant_usage (tenant_id, month) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [tenant_id, reservation.month],
        )
        await conn.execute(
            "UPDATE tenant_usage SET runs = runs + %s, input_tokens = input_tokens + %s, "
            "output_tokens = output_tokens + %s, "
            "reserved_tokens = greatest(reserved_tokens - %s, 0), cost = cost + %s "
            "WHERE tenant_id = %s AND month = %s",
            [runs, spent.input_tokens, spent.output_tokens, reservation.tokens, spent.cost,
             tenant_id, reservation.month],
        )  # fmt: skip
        if reservation.cost or spent.cost:
            await conn.execute(
                "INSERT INTO platform_spend (month) VALUES (%s) ON CONFLICT DO NOTHING",
                [reservation.month],
            )
            await conn.execute(
                "UPDATE platform_spend SET spent = spent + %s, "
                "reserved = greatest(reserved - %s, 0) WHERE month = %s",
                [spent.cost, reservation.cost, reservation.month],
            )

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
        try:
            async with self._db.tenant(tenant_id) as conn:
                await conn.execute(
                    "INSERT INTO runs (tenant_id, run_id, idempotency_key, request_hash, "
                    "requested_by, account_scope, created_at, run) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [tenant_id, run["run_id"], idempotency_key, request_hash,
                     run["requested_by"], account_scope, created_at, Jsonb(run)],
                )  # fmt: skip
                await self._settle(conn, tenant_id, reservation, spent, 1)
        except pg_errors.UniqueViolation:
            # The same request finished a moment ago. Its run stands; what this one cost
            # was still spent.
            async with self._db.tenant(tenant_id) as conn:
                await self._settle(conn, tenant_id, reservation, spent, 0)
            kept = await self.find(tenant_id, idempotency_key, request_hash)
            if kept is None:
                raise
            return kept
        return {**run, "account_scope": account_scope}

    async def get(self, tenant_id: str, run_id: str) -> Run | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT run, account_scope FROM runs WHERE tenant_id = %s AND run_id = %s",
                    [tenant_id, run_id],
                )
            ).fetchone()
        return None if row is None else _with_scope(row)

    async def usage(self, tenant_id: str, month: str) -> Usage:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT runs, input_tokens, output_tokens, reserved_tokens, cost "
                    "FROM tenant_usage WHERE tenant_id = %s AND month = %s",
                    [tenant_id, month],
                )
            ).fetchone()
        if row is None:
            return Usage()
        return Usage(
            int(row["runs"]), int(row["input_tokens"]), int(row["output_tokens"]),
            int(row["reserved_tokens"]), Decimal(row["cost"]),
        )  # fmt: skip

    async def platform(self, month: str) -> tuple[Decimal, Decimal]:
        async with self._db.no_tenant() as conn:
            row = await (
                await conn.execute(
                    "SELECT spent, reserved FROM platform_spend WHERE month = %s", [month]
                )
            ).fetchone()
        return (
            (Decimal(0), Decimal(0))
            if row is None
            else (Decimal(row["spent"]), Decimal(row["reserved"]))
        )
