"""PostgreSQL store for the ingress service, on the shared ``aadhi_sdk.db.Database``.

Every transaction is opened for one tenant; the shared helper sets ``app.tenant_id`` for
that transaction and row-level security on every table limits it to that tenant's rows (see
``migrations/``). SQL here never filters by tenant on its own authority: it passes the
tenant for inserts, and the database enforces it for everything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Connection, Database
from psycopg.types.json import Jsonb

from aadhi_ingress.store import AnnouncedFile, Claim, StagedRow, TradeName, Tx

__all__ = ["MIGRATIONS", "PostgresStore"]

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def _claim(row: Mapping[str, Any]) -> Claim:
    name = TradeName(row["instrument_id"], row["trade_day"], row["trade_number"])
    return Claim(row["business_key"], name)


class _PgTx:
    def __init__(self, conn: Connection, tenant_id: str) -> None:
        self._c = conn
        self._t = tenant_id

    async def idempotency_get(self, key: str) -> tuple[str, str] | None:
        cur = await self._c.execute(
            "SELECT request_hash, response_body FROM idempotency_keys WHERE idempotency_key = %s",
            (key,),
        )
        row = await cur.fetchone()
        return (row["request_hash"], row["response_body"]["import_id"]) if row else None

    async def idempotency_put(self, key: str, fingerprint: str, import_id: str) -> None:
        await self._c.execute(
            "INSERT INTO idempotency_keys (tenant_id, idempotency_key, operation, request_hash, "
            "response_body) VALUES (%s, %s, 'import', %s, %s)",
            (self._t, key, fingerprint, Jsonb({"import_id": import_id})),
        )

    async def put_upload_session(self, token_hash: str, file: AnnouncedFile) -> None:
        await self._c.execute(
            "INSERT INTO upload_sessions (tenant_id, token_sha256, account_id, source, "
            "file_sha256, file_bytes, created_by, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (self._t, token_hash, file.account_id, file.source, file.sha256, file.size,
             file.created_by, file.expires_at),
        )  # fmt: skip

    async def upload_session(self, token_hash: str) -> AnnouncedFile | None:
        cur = await self._c.execute(
            "SELECT account_id, source, file_sha256 AS sha256, file_bytes AS size, created_by, "
            "expires_at FROM upload_sessions WHERE token_sha256 = %s",
            (token_hash,),
        )
        row = await cur.fetchone()
        return AnnouncedFile(**row) if row else None

    async def use_upload_session(self, token_hash: str) -> bool:
        cur = await self._c.execute(
            "DELETE FROM upload_sessions WHERE token_sha256 = %s", (token_hash,)
        )
        return cur.rowcount == 1

    async def drop_upload_sessions(self, before: datetime) -> None:
        await self._c.execute("DELETE FROM upload_sessions WHERE expires_at <= %s", (before,))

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
        return models.ImportJob.model_validate(row["job"]) if row else None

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
        return str(row["import_id"]) if row else None

    async def applied_import_with_hash(
        self, account_id: str, sha256: str
    ) -> models.ImportJob | None:
        cur = await self._c.execute(
            "SELECT job FROM imports WHERE account_id = %s AND source_sha256 = %s "
            "AND status = 'APPLIED' ORDER BY created_at DESC, import_id DESC LIMIT 1",
            (account_id, sha256),
        )
        row = await cur.fetchone()
        return models.ImportJob.model_validate(row["job"]) if row else None

    async def staged_rows(self, import_id: str) -> list[StagedRow]:
        cur = await self._c.execute(
            "SELECT payload FROM import_rows WHERE import_id = %s ORDER BY source_row", (import_id,)
        )
        return [StagedRow.model_validate(row["payload"]) for row in await cur.fetchall()]

    async def lock_account(self, account_id: str) -> None:
        await self._c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self._t}|{account_id}",)
        )

    async def current_trades(
        self, account_id: str, keys: Sequence[str]
    ) -> dict[str, models.ImportedTrade]:
        if not keys:
            return {}
        cur = await self._c.execute(
            "SELECT DISTINCT ON (business_key) business_key, trade FROM trades "
            "WHERE account_id = %s AND business_key = ANY(%s) ORDER BY business_key, seq DESC",
            (account_id, list(keys)),
        )
        return {
            row["business_key"]: models.ImportedTrade.model_validate(row["trade"])
            for row in await cur.fetchall()
        }

    async def claims(self, account_id: str, row_keys: Sequence[str]) -> dict[str, Claim]:
        if not row_keys:
            return {}
        cur = await self._c.execute(
            "SELECT row_key, business_key, instrument_id, trade_day, trade_number "
            "FROM row_trades WHERE account_id = %s AND row_key = ANY(%s)",
            (account_id, list(row_keys)),
        )
        return {row["row_key"]: _claim(row) for row in await cur.fetchall()}

    async def claims_on(
        self, account_id: str, business_keys: Sequence[str]
    ) -> list[tuple[str, Claim]]:
        if not business_keys:
            return []
        cur = await self._c.execute(
            "SELECT row_key, business_key, instrument_id, trade_day, trade_number "
            "FROM row_trades WHERE account_id = %s AND business_key = ANY(%s)",
            (account_id, list(business_keys)),
        )
        return [(row["row_key"], _claim(row)) for row in await cur.fetchall()]

    async def put_claims(self, account_id: str, claims: Mapping[str, Claim]) -> None:
        if not claims:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO row_trades (tenant_id, account_id, row_key, business_key, "
                "instrument_id, trade_day, trade_number) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, account_id, row_key) DO UPDATE SET "
                "business_key = excluded.business_key, instrument_id = excluded.instrument_id, "
                "trade_day = excluded.trade_day, trade_number = excluded.trade_number",
                [(self._t, account_id, row, c.business_key, *c.name) for row, c in claims.items()],
            )

    async def trades_by_number(
        self, account_id: str, numbers: Sequence[str]
    ) -> list[tuple[str, models.ImportedTrade]]:
        if not numbers:
            return []
        cur = await self._c.execute(
            "SELECT business_key, trade FROM (SELECT DISTINCT ON (business_key) business_key, trade "
            "FROM trades WHERE account_id = %s ORDER BY business_key, seq DESC) AS newest "
            "WHERE trade->>'broker_trade_id' = ANY(%s)",
            (account_id, list(numbers)),
        )
        return [
            (row["business_key"], models.ImportedTrade.model_validate(row["trade"]))
            for row in await cur.fetchall()
        ]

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
        return [models.ImportedTrade.model_validate(row["trade"]) for row in await cur.fetchall()]

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        cur = await self._c.execute(
            "INSERT INTO event_sequences (tenant_id, partition_key, last) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, partition_key) DO UPDATE SET last = event_sequences.last + %s "
            "RETURNING last",
            (self._t, partition_key, count, count),
        )
        row = await cur.fetchone()
        assert row is not None
        return int(row["last"]) - count + 1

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
        return [
            models.EventEnvelope.model_validate(row["envelope"]) for row in await cur.fetchall()
        ]


class PostgresStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def close(self) -> None:
        await self._db.close()

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> AsyncIterator[Tx]:
        async with self._db.tenant(tenant_id) as conn:
            yield _PgTx(conn, tenant_id)

    async def ready(self) -> bool:
        return await self._db.ping()
