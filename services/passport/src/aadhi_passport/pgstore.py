"""The permanent Passport store: PostgreSQL, following ``migrations/0001_passport.sql``.

Every statement runs in a transaction scoped to the caller's tenant with the shared helper
(``aadhi_sdk.db``, ADR 0005), so row-level security applies to every read and write.

An append locks the decision's row in ``decision_heads`` first. The event, the record of
its idempotency key and its bus envelope are then written in that one transaction: all
three are kept, or none is. If anything fails, including the signing itself, the
transaction is rolled back and no signed event exists.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, Final

import psycopg
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from psycopg import errors as pg_errors

from aadhi_passport.store import (
    BuildEvent,
    Event,
    IdempotencyMismatch,
    SigningKeyNotActive,
    StoredExport,
    StoreUnavailable,
    build_in_order,
)

__all__ = ["PostgresPassportStore"]


_CHAIN: Final = (
    "SELECT event FROM passport.passport_events "
    "WHERE tenant_id = %s AND decision_id = %s ORDER BY sequence"
)


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@contextmanager
def _store_errors() -> Iterator[None]:
    """Report every database fault as ``StoreUnavailable``; let everything else through,
    including data the database refuses."""
    try:
        yield
    except psycopg.DataError:
        # Text the database cannot hold, such as a NUL character in an ID, is the caller's
        # mistake and not a fault of the store. The shared service answers it with 422.
        raise
    except psycopg.Error as exc:
        raise StoreUnavailable(type(exc).__name__) from exc
    except ApiError as exc:
        # The shared helper reports a lost or exhausted connection this way.
        if isinstance(exc.__cause__, psycopg.Error | TimeoutError):
            raise StoreUnavailable(type(exc.__cause__).__name__) from exc
        raise


class PostgresPassportStore:
    """Keeps events, exports and the outbox in the service's own PostgreSQL schema."""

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

    # -- events ----------------------------------------------------------------------

    @staticmethod
    async def _chain(conn: Connection, tenant_id: str, decision_id: str) -> list[Event]:
        rows = await (await conn.execute(_CHAIN, [tenant_id, decision_id])).fetchall()
        return [json.loads(row["event"]) for row in rows]

    async def events(self, tenant_id: str, decision_id: str) -> list[Event]:
        with _store_errors():
            async with self._db.tenant(tenant_id) as conn:
                return await self._chain(conn, tenant_id, decision_id)

    async def append_all(
        self,
        tenant_id: str,
        decision_id: str,
        *,
        idempotency_key: str,
        request_hash: str,
        builds: Sequence[BuildEvent],
    ) -> list[Event]:
        # The statements go to the database in two groups, each answered at once. A trading
        # decision waits for several of these records, and going back and forth for every
        # statement took most of the time. Inside a group they still run one after the other.
        with _store_errors():
            async with self._db.tenant(tenant_id) as conn:
                async with conn.pipeline():
                    # Take the decision's lock, making its row if it is new. Every other
                    # writer to this decision waits here, so the chain read below is the
                    # chain these events are appended to.
                    locked = await conn.execute(
                        "INSERT INTO passport.decision_heads AS h "
                        "(tenant_id, decision_id, next_sequence) VALUES (%s, %s, 0) "
                        "ON CONFLICT (tenant_id, decision_id) "
                        "DO UPDATE SET next_sequence = h.next_sequence RETURNING next_sequence",
                        [tenant_id, decision_id],
                    )
                    # The request is remembered with its last event.
                    earlier = await conn.execute(
                        "SELECT r.request_hash, e.event FROM passport.append_requests r "
                        "JOIN passport.passport_events e ON e.tenant_id = r.tenant_id "
                        "AND e.decision_id = r.decision_id "
                        "AND e.sequence > r.sequence - %s AND e.sequence <= r.sequence "
                        "WHERE r.tenant_id = %s AND r.idempotency_key = %s ORDER BY e.sequence",
                        [len(builds), tenant_id, idempotency_key],
                    )
                    stored = await conn.execute(_CHAIN, [tenant_id, decision_id])
                    head = await locked.fetchone()
                    seen = await earlier.fetchall()
                    chain = [json.loads(row["event"]) for row in await stored.fetchall()]
                if seen:
                    if seen[0]["request_hash"] != request_hash:
                        raise IdempotencyMismatch
                    return [json.loads(row["event"]) for row in seen]
                if head is None or head["next_sequence"] != len(chain):
                    raise StoreUnavailable("the decision's head does not match its events")

                built = build_in_order(chain, builds)
                events = [event for event, _ in built]
                last = events[-1]
                async with conn.pipeline():
                    keys = [
                        await self._hold_key(conn, key_id)
                        for key_id in sorted({event["signing_key_id"] for event in events})
                    ]
                    for event in events:
                        await conn.execute(
                            "INSERT INTO passport.passport_events (tenant_id, decision_id, "
                            "sequence, event_type, event_time, knowledge_time, event_hash, "
                            "previous_hash, signing_key_id, event) "
                            "VALUES (%s, %s, %s, %s, %s::timestamptz, %s::timestamptz, %s, %s, "
                            "%s, %s)",
                            [
                                tenant_id,
                                decision_id,
                                event["sequence"],
                                event["event_type"],
                                event["event_time"],
                                event["knowledge_time"],
                                event["event_hash"],
                                event["previous_hash"],
                                event["signing_key_id"],
                                _text(event),
                            ],
                        )
                    await conn.execute(
                        "UPDATE passport.decision_heads SET next_sequence = %s, head_hash = %s "
                        "WHERE tenant_id = %s AND decision_id = %s",
                        [last["sequence"] + 1, last["event_hash"], tenant_id, decision_id],
                    )
                    kept = await conn.execute(
                        "INSERT INTO passport.append_requests "
                        "(tenant_id, idempotency_key, request_hash, decision_id, sequence) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        [tenant_id, idempotency_key, request_hash, decision_id, last["sequence"]],
                    )
                    for event, envelope in built:
                        await conn.execute(
                            "INSERT INTO passport.outbox "
                            "(tenant_id, decision_id, sequence, envelope) VALUES (%s, %s, %s, %s)",
                            [tenant_id, decision_id, event["sequence"], _text(envelope)],
                        )
                for key in keys:
                    await self._require_active(key)
                if kept.rowcount != 1:
                    # The key was used at the same moment for another decision, which is a
                    # different request. Nothing of this one is kept.
                    raise IdempotencyMismatch
                return events

    @staticmethod
    async def _hold_key(conn: Connection, key_id: str) -> Any:
        """Read the signing key's state, so that no event is kept that was signed with a key
        the stored history has ended (``_require_active``).

        The row stays share-locked until this transaction ends, so a rotation that retires
        the key waits for this event and sets the key's end after it. A key the history
        does not list (a store used without the service's start-up) is not checked.
        """
        return await conn.execute(
            "SELECT key_id, status FROM passport.signing_keys WHERE key_id = %s FOR SHARE",
            [key_id],
        )

    @staticmethod
    async def _require_active(found: Any) -> None:
        row = await found.fetchone()
        if row is not None and row["status"] != "ACTIVE":
            raise SigningKeyNotActive(f"signing key {row['key_id']} is {row['status']}")

    async def signing_key_usable(self, key_id: str) -> bool:
        """False once the stored key history has retired or revoked the key."""
        with _store_errors():
            async with self._db.no_tenant() as conn:
                row = await (
                    await conn.execute(
                        "SELECT status FROM passport.signing_keys WHERE key_id = %s", [key_id]
                    )
                ).fetchone()
        return row is None or row["status"] == "ACTIVE"

    async def outbox(self, tenant_id: str) -> list[dict[str, Any]]:
        with _store_errors():
            async with self._db.tenant(tenant_id) as conn:
                rows = await (
                    await conn.execute(
                        "SELECT envelope FROM passport.outbox "
                        "WHERE tenant_id = %s AND published_at IS NULL ORDER BY outbox_id",
                        [tenant_id],
                    )
                ).fetchall()
                return [json.loads(row["envelope"]) for row in rows]

    # -- exports ---------------------------------------------------------------------

    @staticmethod
    async def _load_export(conn: Connection, tenant_id: str, row: dict[str, Any]) -> StoredExport:
        files = await (
            await conn.execute(
                "SELECT export_format, media_type, content FROM passport.export_files "
                "WHERE tenant_id = %s AND export_id = %s",
                [tenant_id, row["export_id"]],
            )
        ).fetchall()
        return StoredExport(
            tenant_id=tenant_id,
            record=json.loads(row["record"]),
            files={f["export_format"]: bytes(f["content"]) for f in files},
            media_types={f["export_format"]: f["media_type"] for f in files},
        )

    @classmethod
    async def _find_export(
        cls, conn: Connection, tenant_id: str, idempotency_key: str, request_hash: str
    ) -> StoredExport | None:
        row = await (
            await conn.execute(
                "SELECT export_id, request_hash, record FROM passport.exports "
                "WHERE tenant_id = %s AND idempotency_key = %s",
                [tenant_id, idempotency_key],
            )
        ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyMismatch
        return await cls._load_export(conn, tenant_id, row)

    async def save_export(
        self, export: StoredExport, *, idempotency_key: str, request_hash: str
    ) -> StoredExport:
        record = export.record
        with _store_errors():
            async with self._db.tenant(export.tenant_id) as conn:
                try:
                    async with conn.transaction():
                        await conn.execute(
                            "INSERT INTO passport.exports (tenant_id, export_id, decision_id, "
                            "idempotency_key, request_hash, record, created_by, created_at, "
                            "expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::timestamptz, "
                            "%s::timestamptz)",
                            [
                                export.tenant_id,
                                record["export_id"],
                                record["decision_id"],
                                idempotency_key,
                                request_hash,
                                _text(record),
                                record["created_by"],
                                record["created_at"],
                                record.get("expires_at"),
                            ],
                        )
                except pg_errors.UniqueViolation:
                    # The same key was saved a moment ago: that export is the answer.
                    existing = await self._find_export(
                        conn, export.tenant_id, idempotency_key, request_hash
                    )
                    if existing is None:
                        raise StoreUnavailable("export identifier already in use") from None
                    return existing
                for name, content in export.files.items():
                    await conn.execute(
                        "INSERT INTO passport.export_files "
                        "(tenant_id, export_id, export_format, media_type, content) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        [
                            export.tenant_id,
                            record["export_id"],
                            name,
                            export.media_types[name],
                            content,
                        ],
                    )
                return export

    async def find_export(
        self, tenant_id: str, *, idempotency_key: str, request_hash: str
    ) -> StoredExport | None:
        with _store_errors():
            async with self._db.tenant(tenant_id) as conn:
                return await self._find_export(conn, tenant_id, idempotency_key, request_hash)

    async def get_export(self, tenant_id: str, export_id: str) -> StoredExport | None:
        with _store_errors():
            async with self._db.tenant(tenant_id) as conn:
                row = await (
                    await conn.execute(
                        "SELECT export_id, record FROM passport.exports "
                        "WHERE tenant_id = %s AND export_id = %s",
                        [tenant_id, export_id],
                    )
                ).fetchone()
                return None if row is None else await self._load_export(conn, tenant_id, row)
