"""VORO's permanent store: PostgreSQL, following ``migrations/0001_voro.sql``.

Every statement runs in a transaction scoped to the caller's tenant (``aadhi_sdk.db``), so
row-level security covers every read and write. The finished evidence, the mark on its
request and its events are written in one transaction.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Final

import psycopg
from aadhi_sdk.canonical import canonical_json
from aadhi_sdk.db import Database
from psycopg.types.json import Jsonb

from aadhi_research.voro.intake import ADMITTED, Count
from aadhi_research.voro.ports import (
    SIGNAL_OWNER,
    IdempotencyMismatch,
    _decode_cursor,
    _encode_cursor,
)

__all__ = ["PostgresCandidateStore"]

Record = dict[str, Any]
_COUNT: Final = (
    "INSERT INTO voro_intake AS i (tenant_id, day, outcome, reason, inputs) "
    "VALUES (%s, %s, %s, %s, 1) "
    "ON CONFLICT (tenant_id, day, outcome, reason) DO UPDATE SET inputs = i.inputs + 1"
)


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class PostgresCandidateStore:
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

    async def begin(
        self,
        tenant_id: str,
        idempotency_key: str,
        request_hash: str,
        draft: Record,
        *,
        signal_key: str | None = None,
        frozen: Mapping[str, Record] | None = None,
    ) -> Record:
        async with self._db.tenant(tenant_id) as conn:
            if signal_key is not None:
                # Waits for a concurrent first submission of the same signal to commit.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    [f"{tenant_id}:{signal_key}"],
                )
                owner = await (
                    await conn.execute(
                        "SELECT s.idempotency_key, r.draft FROM voro_signals s "
                        "JOIN voro_requests r USING (tenant_id, idempotency_key) "
                        "WHERE s.tenant_id = %s AND s.signal_key = %s",
                        [tenant_id, signal_key],
                    )
                ).fetchone()
                if owner is not None and owner["idempotency_key"] != idempotency_key:
                    theirs: Record = json.loads(owner["draft"])
                    return {**theirs, SIGNAL_OWNER: owner["idempotency_key"]}
            # The first writer's draft wins; everyone else reads it back.
            first = await conn.execute(
                "INSERT INTO voro_requests (tenant_id, idempotency_key, request_hash, draft) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [tenant_id, idempotency_key, request_hash, _text(draft)],
            )
            if first.rowcount == 1:
                for content_hash, content in sorted((frozen or {}).items()):
                    # Equal contents are one row: the trades of a strategy serve many signals.
                    await conn.execute(
                        "INSERT INTO voro_frozen (tenant_id, content_hash, content) "
                        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        [tenant_id, content_hash, canonical_json(content)],
                    )
            if signal_key is not None:
                await conn.execute(
                    "INSERT INTO voro_signals (tenant_id, signal_key, idempotency_key) "
                    "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    [tenant_id, signal_key, idempotency_key],
                )
            row = await (
                await conn.execute(
                    "SELECT request_hash, draft FROM voro_requests "
                    "WHERE tenant_id = %s AND idempotency_key = %s",
                    [tenant_id, idempotency_key],
                )
            ).fetchone()
        if row is None:
            raise psycopg.DatabaseError("the request was not stored")
        if row["request_hash"] != request_hash:
            raise IdempotencyMismatch
        stored: Record = json.loads(row["draft"])
        return stored

    async def frozen(self, tenant_id: str, content_hash: str) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT content FROM voro_frozen WHERE tenant_id = %s AND content_hash = %s",
                    [tenant_id, content_hash],
                )
            ).fetchone()
        return None if row is None else json.loads(row["content"])

    async def complete(
        self, tenant_id: str, idempotency_key: str, record: Record, envelopes: list[Record],
        *, day: date | None = None,
    ) -> bool:  # fmt: skip
        candidate = record["candidate"]
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT draft, completed FROM voro_requests "
                    "WHERE tenant_id = %s AND idempotency_key = %s FOR UPDATE",
                    [tenant_id, idempotency_key],
                )
            ).fetchone()
            if row is None:
                raise KeyError(idempotency_key)
            if row["completed"]:
                # Two retries finished together; the first one's evidence stands.
                return False
            await conn.execute(
                "UPDATE voro_requests SET draft = %s, completed = true "
                "WHERE tenant_id = %s AND idempotency_key = %s",
                [_text({**json.loads(row["draft"]), "record": record}), tenant_id, idempotency_key],
            )
            await conn.execute(
                "INSERT INTO voro_candidates "
                "(tenant_id, candidate_id, decision_id, account_scope, decision_code, record, "
                "counted) VALUES (%s, %s, %s, %s, %s, %s, true)",
                [
                    tenant_id,
                    candidate["candidate_id"],
                    candidate["decision_id"],
                    candidate["account_scope"],
                    candidate["decision_code"],
                    _text(record),
                ],
            )
            for envelope in envelopes:
                await conn.execute(
                    "INSERT INTO outbox (event_id, tenant_id, topic, envelope) "
                    "VALUES (%s, %s, %s, %s)",
                    [envelope["event_id"], tenant_id, envelope["event_type"], Jsonb(envelope)],
                )
            # Last: other inputs of this tenant wait for the day's count.
            await conn.execute(_COUNT, [tenant_id, day or datetime.now(UTC).date(), ADMITTED, ""])
        return True

    async def count(self, tenant_id: str, day: date, outcome: str, reason: str = "") -> None:
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(_COUNT, [tenant_id, day, outcome, reason])

    async def counts(self, tenant_id: str) -> tuple[list[Count], int]:
        async with self._db.tenant(tenant_id) as conn:
            # A candidate stored by a release that did not count was received and admitted once.
            await conn.execute(
                "WITH missed AS (UPDATE voro_candidates SET counted = true "
                "WHERE tenant_id = %s AND NOT counted RETURNING created_at) "
                "INSERT INTO voro_intake AS i (tenant_id, day, outcome, inputs) "
                "SELECT %s, (created_at AT TIME ZONE 'UTC')::date, outcome, count(*) "
                "FROM missed CROSS JOIN (VALUES ('RECEIVED'), ('ADMITTED')) AS o (outcome) "
                "GROUP BY 2, 3 ORDER BY 2, 3 "
                "ON CONFLICT (tenant_id, day, outcome, reason) "
                "DO UPDATE SET inputs = i.inputs + excluded.inputs",
                [tenant_id, tenant_id],
            )
            # One statement, so both numbers are of the same moment.
            rows = await (
                await conn.execute(
                    "SELECT i.day, i.outcome, i.reason, i.inputs, c.stored FROM "
                    "(SELECT count(*) AS stored FROM voro_candidates WHERE tenant_id = %s) c "
                    "LEFT JOIN voro_intake i ON i.tenant_id = %s",
                    [tenant_id, tenant_id],
                )
            ).fetchall()
        counts = [
            Count(row["day"], row["outcome"], row["reason"], int(row["inputs"]))
            for row in rows
            if row["day"] is not None
        ]
        return counts, int(rows[0]["stored"])

    async def get(self, tenant_id: str, candidate_id: str) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM voro_candidates WHERE tenant_id = %s AND candidate_id = %s",
                    [tenant_id, candidate_id],
                )
            ).fetchone()
        return None if row is None else json.loads(row["record"])

    async def page(
        self,
        tenant_id: str,
        *,
        account_ids: frozenset[str] | None,
        decision_code: str | None,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[Record], str | None]:
        before = _decode_cursor(cursor) if cursor else None
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT candidate_id, record FROM voro_candidates WHERE tenant_id = %s "
                    "AND (%s::text IS NULL OR candidate_id < %s) "
                    "AND (%s::text[] IS NULL OR account_scope = ANY(%s)) "
                    "AND (%s::text IS NULL OR decision_code = %s) "
                    "ORDER BY candidate_id DESC LIMIT %s",
                    [
                        tenant_id,
                        before,
                        before,
                        None if account_ids is None else sorted(account_ids),
                        None if account_ids is None else sorted(account_ids),
                        decision_code,
                        decision_code,
                        limit + 1,
                    ],
                )
            ).fetchall()
        items = rows[:limit]
        more = len(rows) > limit
        return (
            [json.loads(row["record"]) for row in items],
            _encode_cursor(items[-1]["candidate_id"]) if more else None,
        )

    async def outbox(self, tenant_id: str) -> list[Record]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT envelope FROM outbox WHERE tenant_id = %s AND published_at IS NULL "
                    "ORDER BY created_at, (envelope->>'sequence')::int, event_id",
                    [tenant_id],
                )
            ).fetchall()
        return [row["envelope"] for row in rows]
