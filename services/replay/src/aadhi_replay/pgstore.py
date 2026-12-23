"""Replay's permanent store: PostgreSQL, following ``migrations/0001_replay.sql``.

Every statement runs in a transaction scoped to the caller's tenant (``aadhi_sdk.db``). A
job and its event are written in one transaction.
"""

from __future__ import annotations

import json
from typing import Any

from aadhi_sdk.db import Database
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb

from aadhi_replay.ports import IdempotencyMismatch

__all__ = ["PostgresReplayStore"]

Job = dict[str, Any]


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class PostgresReplayStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    async def close(self) -> None:
        await self._db.close()

    async def ping(self) -> bool:
        try:
            return await self._db.ping()
        except Exception:
            return False

    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Job | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT request_hash, job FROM replay_jobs "
                    "WHERE tenant_id = %s AND idempotency_key = %s",
                    [tenant_id, idempotency_key],
                )
            ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyMismatch
        job: Job = json.loads(row["job"])
        return job

    async def save(
        self, tenant_id: str, idempotency_key: str, request_hash: str, job: Job, envelope: Job
    ) -> Job:
        """Store the job and its event. If the same request was stored a moment ago, that
        job is returned and this one is dropped."""
        try:
            async with self._db.tenant(tenant_id) as conn:
                await conn.execute(
                    "INSERT INTO replay_jobs (tenant_id, replay_id, decision_id, "
                    "idempotency_key, request_hash, job) VALUES (%s, %s, %s, %s, %s, %s)",
                    [
                        tenant_id,
                        job["replay_id"],
                        job["decision_id"],
                        idempotency_key,
                        request_hash,
                        _text(job),
                    ],
                )
                await conn.execute(
                    "INSERT INTO outbox (event_id, tenant_id, topic, envelope) "
                    "VALUES (%s, %s, %s, %s)",
                    [envelope["event_id"], tenant_id, envelope["event_type"], Jsonb(envelope)],
                )
        except pg_errors.UniqueViolation:
            kept = await self.find(tenant_id, idempotency_key, request_hash)
            if kept is None:
                raise
            return kept
        return job

    async def get(self, tenant_id: str, replay_id: str) -> Job | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT job FROM replay_jobs WHERE tenant_id = %s AND replay_id = %s",
                    [tenant_id, replay_id],
                )
            ).fetchone()
        return None if row is None else json.loads(row["job"])

    async def outbox(self, tenant_id: str) -> list[Job]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT envelope FROM outbox WHERE tenant_id = %s AND published_at IS NULL "
                    "ORDER BY created_at, event_id",
                    [tenant_id],
                )
            ).fetchall()
        return [row["envelope"] for row in rows]
