"""PostgreSQL store for the ingress service.

Each transaction starts by setting ``app.tenant_id`` for that transaction only. Row-level
security on every table then limits it to that tenant's rows (see ``migrations/``). SQL here
never filters by tenant on its own authority: it passes the tenant for inserts, and the
database enforces it for everything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
from aadhi_contracts import models
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from aadhi_ingress.store import StagedRow, Tx

__all__ = ["PostgresStore", "migrate"]

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def migrate(conninfo: str, folder: Path = MIGRATIONS) -> list[str]:
    """Apply migration files that have not been applied yet, in name order."""
    applied: list[str] = []
    async with await psycopg.AsyncConnection.connect(conninfo) as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        await conn.commit()
        for path in sorted(folder.glob("*.sql")):
            async with conn.transaction():
                done = await conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = %s", (path.name,)
                )
                if await done.fetchone():
                    continue
                await conn.execute(path.read_text("utf-8").encode())
                await conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
    return applied


class _PgTx:
    def __init__(self, conn: psycopg.AsyncConnection[Any], tenant_id: str) -> None:
        self._c = conn
        self._t = tenant_id

    async def idempotency_get(self, key: str) -> tuple[str, str] | None:
        cur = await self._c.execute(
            "SELECT fingerprint, import_id FROM idempotency_keys WHERE key = %s", (key,)
        )
        row = await cur.fetchone()
        return (row[0], row[1]) if row else None

    async def idempotency_put(self, key: str, fingerprint: str, import_id: str) -> None:
        await self._c.execute(
            "INSERT INTO idempotency_keys (tenant_id, key, fingerprint, import_id) VALUES (%s, %s, %s, %s)",
            (self._t, key, fingerprint, import_id),
        )

    async def insert_import(
        self, job: models.ImportJob, rows: Sequence[StagedRow], created_by: str
    ) -> None:
        await self._c.execute(
            "INSERT INTO imports (tenant_id, import_id, account_id, source_sha256, status, "
            "created_by, created_at, job) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                self._t,
                job.import_id,
                job.account_id,
                job.source_sha256,
                job.status.value,
                created_by,
                job.created_at,
                Jsonb(job.to_wire()),
            ),
        )
        if rows:
            async with self._c.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO import_rows (tenant_id, import_id, source_row, payload) VALUES (%s, %s, %s, %s)",
                    [
                        (self._t, job.import_id, r.row, Jsonb(r.model_dump(mode="json")))
                        for r in rows
                    ],
                )

    async def get_import(self, import_id: str) -> models.ImportJob | None:
        cur = await self._c.execute(
            "SELECT job FROM imports WHERE import_id = %s FOR UPDATE", (import_id,)
        )
        row = await cur.fetchone()
        return models.ImportJob.model_validate(row[0]) if row else None

    async def update_import(self, job: models.ImportJob) -> None:
        await self._c.execute(
            "UPDATE imports SET status = %s, job = %s WHERE import_id = %s",
            (job.status.value, Jsonb(job.to_wire()), job.import_id),
        )

    async def earliest_import_with_hash(self, account_id: str, sha256: str) -> str | None:
        cur = await self._c.execute(
            "SELECT import_id FROM imports WHERE account_id = %s AND source_sha256 = %s "
            "ORDER BY created_at, import_id LIMIT 1",
            (account_id, sha256),
        )
        row = await cur.fetchone()
        return row[0] if row else None

    async def staged_rows(self, import_id: str) -> list[StagedRow]:
        cur = await self._c.execute(
            "SELECT payload FROM import_rows WHERE import_id = %s ORDER BY source_row", (import_id,)
        )
        return [StagedRow.model_validate(row[0]) for row in await cur.fetchall()]

    async def lock_account(self, account_id: str) -> None:
        await self._c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self._t}|{account_id}",)
        )

    async def current_trades(
        self, account_id: str, keys: Sequence[str]
    ) -> dict[str, tuple[str, str]]:
        if not keys:
            return {}
        cur = await self._c.execute(
            "SELECT DISTINCT ON (business_key) business_key, trade_id, row_sha256 FROM trades "
            "WHERE account_id = %s AND business_key = ANY(%s) ORDER BY business_key, seq DESC",
            (account_id, list(keys)),
        )
        return {row[0]: (row[1], row[2]) for row in await cur.fetchall()}

    async def insert_trades(self, trades: Sequence[tuple[str, models.ImportedTrade]]) -> None:
        if not trades:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO trades (tenant_id, trade_id, account_id, business_key, row_sha256, trade) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (self._t, t.trade_id, t.account_id, key, t.row_sha256, Jsonb(t.to_wire()))
                    for key, t in trades
                ],
            )

    async def list_trades(self, account_id: str) -> list[models.ImportedTrade]:
        cur = await self._c.execute(
            "SELECT trade FROM trades WHERE account_id = %s ORDER BY seq", (account_id,)
        )
        return [models.ImportedTrade.model_validate(row[0]) for row in await cur.fetchall()]

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        cur = await self._c.execute(
            "INSERT INTO event_sequences (tenant_id, partition_key, last) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, partition_key) DO UPDATE SET last = event_sequences.last + %s "
            "RETURNING last",
            (self._t, partition_key, count, count),
        )
        row = await cur.fetchone()
        assert row is not None
        return int(row[0]) - count + 1

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None:
        if not events:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
                [(self._t, e.event_id, Jsonb(e.to_wire())) for e in events],
            )

    async def list_events(self) -> list[models.EventEnvelope]:
        cur = await self._c.execute("SELECT envelope FROM outbox ORDER BY seq")
        return [models.EventEnvelope.model_validate(row[0]) for row in await cur.fetchall()]


class PostgresStore:
    def __init__(self, conninfo: str, *, max_size: int = 10) -> None:
        self._pool = AsyncConnectionPool(conninfo, min_size=1, max_size=max_size, open=False)

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=10)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> AsyncIterator[Tx]:
        if not tenant_id:
            raise ValueError("a transaction needs a tenant")
        async with self._pool.connection() as conn, conn.transaction():
            # Third argument true: the setting lasts for this transaction only.
            await conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            yield _PgTx(conn, tenant_id)

    async def ready(self) -> bool:
        try:
            async with self._pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
            return True
        except Exception:
            return False
