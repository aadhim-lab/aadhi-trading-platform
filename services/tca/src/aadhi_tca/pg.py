"""PostgreSQL store for cost analysis.

Every transaction is opened through ``aadhi_sdk.db.Database``, which sets the tenant for
that transaction; row-level security on every table then limits it to that tenant's rows
(see ``migrations/``). SQL here passes the tenant for inserts and never filters by it on
its own authority: the database enforces it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

from aadhi_contracts import models
from aadhi_sdk import db
from psycopg.types.json import Jsonb

from aadhi_tca.store import Analysis, ExecutionRecord, OrderRecord, Tx

__all__ = ["MIGRATIONS", "PostgresStore", "migrate"]

SERVICE = "tca"
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def migrate(dsn: str) -> list[str]:
    """Apply the migrations. Run as ``svc_tca`` so the service owns its tables."""
    return await db.migrate(dsn, service=SERVICE, directory=MIGRATIONS)


def _execution(record: ExecutionRecord) -> Jsonb:
    return Jsonb(record.model_dump(mode="json"))


class _PgTx:
    def __init__(self, conn: db.Connection, tenant_id: str) -> None:
        self._c = conn
        self._t = tenant_id

    async def lock_account(self, account_id: str) -> None:
        await self._c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"tca|{self._t}|{account_id}"],
        )

    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        if not event_ids:
            return set()
        rows = await (
            await self._c.execute(
                "SELECT event_id FROM tca.inbox WHERE event_id = ANY(%s)", [list(event_ids)]
            )
        ).fetchall()
        return {row["event_id"] for row in rows}

    async def inbox_add(self, rows: Sequence[tuple[str, str, str]]) -> None:
        if not rows:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO tca.inbox (tenant_id, event_id, event_type, account_id) "
                "VALUES (%s, %s, %s, %s)",
                [(self._t, *row) for row in rows],
            )
        await self._c.execute(
            "DELETE FROM tca.waiting WHERE event_id = ANY(%s)", [[row[0] for row in rows]]
        )

    async def waiting_add(self, account_id: str, envelope: models.EventEnvelope) -> None:
        await self._c.execute(
            "INSERT INTO tca.waiting (tenant_id, event_id, account_id, envelope) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, event_id) DO NOTHING",
            [self._t, envelope.event_id, account_id, Jsonb(envelope.to_wire())],
        )

    async def waiting(self, account_ids: Sequence[str]) -> list[models.EventEnvelope]:
        rows = await (
            await self._c.execute(
                "SELECT envelope FROM tca.waiting WHERE account_id = ANY(%s) ORDER BY seq",
                [list(account_ids)],
            )
        ).fetchall()
        return [models.EventEnvelope.model_validate(row["envelope"]) for row in rows]

    async def get_executions(self, trade_ids: Sequence[str]) -> dict[str, ExecutionRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM tca.executions WHERE trade_id = ANY(%s)", [list(trade_ids)]
            )
        ).fetchall()
        records = [ExecutionRecord.model_validate(row["record"]) for row in rows]
        return {r.trade_id: r for r in records}

    async def insert_executions(self, records: Sequence[ExecutionRecord]) -> None:
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO tca.executions (tenant_id, trade_id, account_id, instrument_id, "
                "trade_day, imported, order_id, record) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (self._t, r.trade_id, r.account_id, r.instrument_id, r.trade_day, r.imported,
                     r.order_id, _execution(r))
                    for r in records
                ],
            )  # fmt: skip

    async def _patch(self, trade_ids: Sequence[str], patch: dict[str, str]) -> None:
        await self._c.execute(
            "UPDATE tca.executions SET record = record || %s WHERE trade_id = ANY(%s)",
            [Jsonb(patch), list(trade_ids)],
        )

    async def mark_superseded(self, trade_id: str, by: str) -> None:
        await self._patch([trade_id], {"superseded_by": by})

    async def set_subject(self, trade_ids: Sequence[str], subject_id: str) -> None:
        await self._patch(trade_ids, {"subject_id": subject_id})

    async def executions_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> list[ExecutionRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM tca.executions WHERE imported AND account_id = %s "
                "AND instrument_id = %s AND trade_day = %s",
                [account_id, instrument_id, trade_day],
            )
        ).fetchall()
        return [ExecutionRecord.model_validate(row["record"]) for row in rows]

    async def executions_of_order(self, order_id: str) -> list[ExecutionRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM tca.executions WHERE order_id = %s", [order_id]
            )
        ).fetchall()
        return [ExecutionRecord.model_validate(row["record"]) for row in rows]

    async def get_order(self, order_id: str) -> OrderRecord | None:
        row = await (
            await self._c.execute("SELECT record FROM tca.orders WHERE order_id = %s", [order_id])
        ).fetchone()
        return OrderRecord.model_validate(row["record"]) if row else None

    async def put_order(self, record: OrderRecord) -> None:
        await self._c.execute(
            "INSERT INTO tca.orders (tenant_id, order_id, record) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, order_id) DO UPDATE SET record = EXCLUDED.record",
            [self._t, record.order.order_id, Jsonb(record.model_dump(mode="json", by_alias=True))],
        )

    async def current_analysis(self, subject_id: str) -> Analysis | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM tca.analyses WHERE subject_id = %s AND is_current",
                [subject_id],
            )
        ).fetchone()
        return Analysis.model_validate(row["record"]) if row else None

    async def retire_analysis(self, subject_id: str) -> None:
        await self._c.execute(
            "UPDATE tca.analyses SET is_current = false WHERE subject_id = %s AND is_current",
            [subject_id],
        )

    async def insert_analysis(self, analysis: Analysis) -> None:
        await self.retire_analysis(analysis.report.subject_id)
        report = analysis.report
        await self._c.execute(
            "INSERT INTO tca.analyses (tenant_id, tca_id, subject_id, account_id, sort_at, record) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [self._t, report.tca_id, report.subject_id, report.account_id,
             report.first_executed_at or report.calculated_at,
             Jsonb(analysis.model_dump(mode="json", by_alias=True))],
        )  # fmt: skip

    async def current_subjects_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> set[str]:
        records = await self.executions_of_day(account_id, instrument_id, trade_day)
        return {r.subject_id for r in records if r.subject_id is not None}

    async def list_current(
        self, account_id: str, start: datetime | None, end: datetime | None,
        *, after: str | None = None, limit: int | None = None,
    ) -> list[Analysis] | None:  # fmt: skip
        last = None
        if after is not None:
            last = await (
                await self._c.execute(
                    "SELECT sort_at, tca_id FROM tca.analyses WHERE account_id = %s AND tca_id = %s",
                    [account_id, after],
                )
            ).fetchone()
            if last is None:
                return None
        rows = await (
            await self._c.execute(
                "SELECT record FROM tca.analyses WHERE is_current AND account_id = %s "
                "AND (%s::timestamptz IS NULL OR sort_at >= %s) "
                "AND (%s::timestamptz IS NULL OR sort_at < %s) "
                "AND (%s::timestamptz IS NULL OR (sort_at, tca_id) < (%s, %s)) "
                "ORDER BY sort_at DESC, tca_id DESC LIMIT %s",
                [account_id, start, start, end, end, last and last["sort_at"],
                 last and last["sort_at"], last and last["tca_id"], limit],
            )
        ).fetchall()  # fmt: skip
        return [Analysis.model_validate(row["record"]) for row in rows]

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        row = await (
            await self._c.execute(
                "INSERT INTO tca.event_sequences (tenant_id, partition_key, last) "
                "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, partition_key) "
                "DO UPDATE SET last = tca.event_sequences.last + %s RETURNING last",
                [self._t, partition_key, count, count],
            )
        ).fetchone()
        assert row is not None
        return int(row["last"]) - count + 1

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None:
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO tca.outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
                [(self._t, e.event_id, Jsonb(e.to_wire())) for e in events],
            )

    async def list_events(self) -> list[models.EventEnvelope]:
        rows = await (
            await self._c.execute("SELECT envelope FROM tca.outbox ORDER BY seq")
        ).fetchall()
        return [models.EventEnvelope.model_validate(row["envelope"]) for row in rows]


class PostgresStore:
    def __init__(self, dsn: str) -> None:
        self._db = db.Database(dsn, service=SERVICE)

    @property
    def database(self) -> db.Database:
        """For the outbox relay, which reads across tenants under its own policy."""
        return self._db

    async def open(self) -> None:
        await self._db.open()

    async def close(self) -> None:
        await self._db.close()

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> AsyncIterator[Tx]:
        async with self._db.tenant(tenant_id) as conn:
            yield _PgTx(conn, tenant_id)

    async def ready(self) -> bool:
        try:
            return await self._db.ping()
        except Exception:
            return False
