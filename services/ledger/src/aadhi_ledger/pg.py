"""PostgreSQL store for the ledger.

Every transaction is opened through ``aadhi_sdk.db.Database``, which sets the tenant for
that transaction; row-level security on every table then limits it to that tenant's rows
(see ``migrations/``). SQL here passes the tenant for inserts and never filters by it on
its own authority: the database enforces it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from aadhi_contracts import models
from aadhi_sdk import db
from psycopg.types.json import Jsonb

from aadhi_ledger.store import (
    AccountRecord,
    ActionRecord,
    BookingRef,
    ExternalRecord,
    FxRecord,
    InboxRow,
    NoteRecord,
    NoteRevision,
    OrderRecord,
    PositionRecord,
    ReportRecord,
    SettlementRecord,
    StatementRecord,
    TradeRecord,
    Tx,
)

__all__ = ["MIGRATIONS", "PostgresStore", "migrate"]

SERVICE = "ledger"
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def migrate(dsn: str) -> list[str]:
    """Apply the ledger's migrations. Run as ``svc_ledger`` so the service owns its tables."""
    return await db.migrate(dsn, service=SERVICE, directory=MIGRATIONS)


class _PgTx:
    def __init__(self, conn: db.Connection, tenant_id: str) -> None:
        self._c = conn
        self._t = tenant_id

    async def lock_account(self, account_id: str) -> None:
        await self._c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"ledger|{self._t}|{account_id}"],
        )

    async def get_account(self, account_id: str) -> AccountRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.accounts WHERE account_id = %s", [account_id]
            )
        ).fetchone()
        return AccountRecord.model_validate(row["record"]) if row else None

    async def put_account(self, account: AccountRecord) -> None:
        await self._c.execute(
            "INSERT INTO ledger.accounts (tenant_id, account_id, record) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, account_id) DO UPDATE SET record = EXCLUDED.record",
            [self._t, account.account_id, Jsonb(account.model_dump(mode="json"))],
        )

    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        if not event_ids:
            return set()
        rows = await (
            await self._c.execute(
                "SELECT event_id FROM ledger.inbox WHERE event_id = ANY(%s) AND status <> 'PARKED'",
                [list(event_ids)],
            )
        ).fetchall()
        return {row["event_id"] for row in rows}

    async def inbox_add(self, rows: Sequence[InboxRow]) -> None:
        if not rows:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO ledger.inbox (tenant_id, event_id, event_type, account_id, status, "
                "reason, envelope, received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, event_id) DO UPDATE SET status = EXCLUDED.status, "
                "reason = EXCLUDED.reason, received_at = EXCLUDED.received_at",
                [
                    (self._t, r.event_id, r.event_type, r.account_id, r.status, r.reason,
                     Jsonb(r.envelope), r.received_at)
                    for r in rows
                ],
            )  # fmt: skip

    async def parked(self, account_ids: Sequence[str]) -> list[InboxRow]:
        rows = await (
            await self._c.execute(
                "SELECT event_id, event_type, account_id, status, reason, envelope, received_at "
                "FROM ledger.inbox WHERE status = 'PARKED' AND account_id = ANY(%s) "
                "ORDER BY received_at, event_id",
                [list(account_ids)],
            )
        ).fetchall()
        return [InboxRow.model_validate(dict(row)) for row in rows]

    async def known_trades(
        self, account_id: str, trade_ids: Sequence[str], natural_keys: Sequence[str]
    ) -> tuple[dict[str, str], set[str]]:
        ids: dict[str, str] = {}
        keys: set[str] = set()
        if trade_ids:
            rows = await (
                await self._c.execute(
                    "SELECT trade_id, instrument_id FROM ledger.trades "
                    "WHERE account_id = %s AND trade_id = ANY(%s)",
                    [account_id, list(trade_ids)],
                )
            ).fetchall()
            ids = {row["trade_id"]: row["instrument_id"] for row in rows}
        if natural_keys:
            rows = await (
                await self._c.execute(
                    "SELECT natural_key FROM ledger.trades "
                    "WHERE account_id = %s AND natural_key = ANY(%s)",
                    [account_id, list(natural_keys)],
                )
            ).fetchall()
            keys = {row["natural_key"] for row in rows}
        return ids, keys

    async def insert_trades(self, trades: Sequence[TradeRecord]) -> None:
        if not trades:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO ledger.trades (tenant_id, trade_id, account_id, instrument_id, "
                "natural_key, executed_at, record) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (self._t, t.trade_id, t.account_id, t.instrument_id, t.natural_key,
                     t.executed_at, Jsonb(t.model_dump(mode="json")))
                    for t in trades
                ],
            )  # fmt: skip

    async def trades(self, account_id: str, instrument_id: str | None = None) -> list[TradeRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.trades WHERE account_id = %s "
                "AND (%s::text IS NULL OR instrument_id = %s) ORDER BY seq",
                [account_id, instrument_id, instrument_id],
            )
        ).fetchall()
        return [TradeRecord.model_validate(row["record"]) for row in rows]

    async def bookings(self, account_id: str, instrument_id: str) -> dict[str, BookingRef]:
        rows = await (
            await self._c.execute(
                "SELECT trade_id, posting_group_id, digest FROM ledger.trade_bookings "
                "WHERE account_id = %s AND instrument_id = %s",
                [account_id, instrument_id],
            )
        ).fetchall()
        return {r["trade_id"]: BookingRef(r["posting_group_id"], r["digest"]) for r in rows}

    async def set_booking(
        self, account_id: str, instrument_id: str, trade_id: str, ref: BookingRef | None
    ) -> None:
        if ref is None:
            await self._c.execute(
                "DELETE FROM ledger.trade_bookings WHERE trade_id = %s", [trade_id]
            )
            return
        await self._c.execute(
            "INSERT INTO ledger.trade_bookings (tenant_id, account_id, instrument_id, trade_id, "
            "posting_group_id, digest) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, trade_id) DO UPDATE SET "
            "posting_group_id = EXCLUDED.posting_group_id, digest = EXCLUDED.digest",
            [self._t, account_id, instrument_id, trade_id, ref.posting_group_id, ref.digest],
        )

    async def insert_groups(self, groups: Sequence[models.PostingGroup]) -> None:
        rows = [
            (self._t, e.entry_id, e.posting_group_id, e.account_id, e.ledger_account,
             e.direction.value, e.amount.amount, e.amount.currency, Jsonb(e.to_wire()))
            for group in groups
            for e in group.entries
        ]  # fmt: skip
        if not rows:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO ledger.ledger_entries (tenant_id, entry_id, posting_group_id, "
                "account_id, ledger_account, direction, amount, currency, entry) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )

    async def group_entries(self, posting_group_id: str) -> list[models.LedgerEntry]:
        rows = await (
            await self._c.execute(
                "SELECT entry FROM ledger.ledger_entries WHERE posting_group_id = %s ORDER BY seq",
                [posting_group_id],
            )
        ).fetchall()
        return [models.LedgerEntry.model_validate(row["entry"]) for row in rows]

    async def list_entries(
        self, account_id: str, before: int | None, limit: int
    ) -> list[tuple[int, models.LedgerEntry]]:
        rows = await (
            await self._c.execute(
                "SELECT seq, entry FROM ledger.ledger_entries WHERE account_id = %s "
                "AND (%s::bigint IS NULL OR seq < %s) ORDER BY seq DESC LIMIT %s",
                [account_id, before, before, limit],
            )
        ).fetchall()
        return [(int(r["seq"]), models.LedgerEntry.model_validate(r["entry"])) for r in rows]

    async def all_entries(self, account_id: str) -> list[models.LedgerEntry]:
        rows = await (
            await self._c.execute(
                "SELECT entry FROM ledger.ledger_entries WHERE account_id = %s ORDER BY seq",
                [account_id],
            )
        ).fetchall()
        return [models.LedgerEntry.model_validate(row["entry"]) for row in rows]

    async def put_position(self, position: PositionRecord) -> None:
        await self._c.execute(
            "INSERT INTO ledger.positions (tenant_id, account_id, instrument_id, record) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, account_id, instrument_id) "
            "DO UPDATE SET record = EXCLUDED.record",
            [self._t, position.account_id, position.instrument_id,
             Jsonb(position.model_dump(mode="json"))],
        )  # fmt: skip

    async def positions(self, account_id: str) -> list[PositionRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.positions WHERE account_id = %s ORDER BY instrument_id",
                [account_id],
            )
        ).fetchall()
        return [PositionRecord.model_validate(row["record"]) for row in rows]

    async def add_case(self, case: models.ReconciliationCase) -> None:
        await self._c.execute(
            "INSERT INTO ledger.reconciliation_cases (tenant_id, case_id, account_id, status, "
            "source_event_id, opened_at, record) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [self._t, case.case_id, case.account_id, case.status.value, case.source_event_id,
             case.opened_at, Jsonb(case.to_wire())],
        )  # fmt: skip

    async def open_cases(self, account_id: str) -> list[models.ReconciliationCase]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.reconciliation_cases "
                "WHERE account_id = %s AND status = 'OPEN' ORDER BY opened_at, case_id",
                [account_id],
            )
        ).fetchall()
        return [models.ReconciliationCase.model_validate(row["record"]) for row in rows]

    async def resolve_cases(
        self, source_event_id: str, now: datetime
    ) -> list[models.ReconciliationCase]:
        rows = await (
            await self._c.execute(
                "UPDATE ledger.reconciliation_cases SET status = 'RESOLVED', "
                "record = record || %s "
                "WHERE source_event_id = %s AND status = 'OPEN' RETURNING record",
                [Jsonb({"status": "RESOLVED", "resolved_at": now.isoformat()}), source_event_id],
            )
        ).fetchall()
        return [models.ReconciliationCase.model_validate(row["record"]) for row in rows]

    async def balances(self, account_id: str) -> dict[str, Decimal]:
        rows = await (
            await self._c.execute(
                "SELECT ledger_account, "
                "sum(CASE WHEN direction = 'DEBIT' THEN amount ELSE -amount END) AS balance "
                "FROM ledger.ledger_entries WHERE account_id = %s GROUP BY ledger_account",
                [account_id],
            )
        ).fetchall()
        return {row["ledger_account"]: Decimal(row["balance"]) for row in rows}

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        if count == 0:
            return 0
        row = await (
            await self._c.execute(
                "INSERT INTO ledger.event_sequences (tenant_id, partition_key, last) "
                "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, partition_key) "
                "DO UPDATE SET last = ledger.event_sequences.last + %s RETURNING last",
                [self._t, partition_key, count, count],
            )
        ).fetchone()
        assert row is not None
        return int(row["last"]) - count + 1

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None:
        if not events:
            return
        async with self._c.cursor() as cur:
            await cur.executemany(
                "INSERT INTO ledger.outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
                [(self._t, e.event_id, Jsonb(e.to_wire())) for e in events],
            )

    async def list_events(self) -> list[models.EventEnvelope]:
        rows = await (
            await self._c.execute("SELECT envelope FROM ledger.outbox ORDER BY seq")
        ).fetchall()
        return [models.EventEnvelope.model_validate(row["envelope"]) for row in rows]

    async def report_by_key(self, idempotency_key: str) -> ReportRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.reports WHERE idempotency_key = %s", [idempotency_key]
            )
        ).fetchone()
        return ReportRecord.model_validate(row["record"]) if row else None

    async def insert_report(self, record: ReportRecord, content: bytes) -> None:
        await self._c.execute(
            "INSERT INTO ledger.reports (tenant_id, report_id, idempotency_key, created_at, "
            "record, content) VALUES (%s, %s, %s, %s, %s, %s)",
            [self._t, record.report.report_id, record.idempotency_key, record.report.created_at,
             Jsonb(record.model_dump(mode="json", by_alias=True)), content],
        )  # fmt: skip

    async def get_report(self, report_id: str) -> tuple[ReportRecord, bytes] | None:
        row = await (
            await self._c.execute(
                "SELECT record, content FROM ledger.reports WHERE report_id = %s", [report_id]
            )
        ).fetchone()
        if row is None:
            return None
        return ReportRecord.model_validate(row["record"]), bytes(row["content"])

    async def list_reports(self) -> list[ReportRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.reports ORDER BY report_id DESC LIMIT 1000"
            )
        ).fetchall()
        return [ReportRecord.model_validate(row["record"]) for row in rows]

    async def get_trade(self, account_id: str, trade_id: str) -> TradeRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.trades WHERE trade_id = %s AND account_id = %s",
                [trade_id, account_id],
            )
        ).fetchone()
        return TradeRecord.model_validate(row["record"]) if row else None

    async def note_by_key(self, idempotency_key: str) -> NoteRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.journal_notes WHERE idempotency_key = %s",
                [idempotency_key],
            )
        ).fetchone()
        return NoteRecord.model_validate(row["record"]) if row else None

    async def get_note(self, note_id: str) -> NoteRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.journal_notes WHERE note_id = %s", [note_id]
            )
        ).fetchone()
        return NoteRecord.model_validate(row["record"]) if row else None

    async def put_note(self, record: NoteRecord) -> None:
        note = record.note
        await self._c.execute(
            "INSERT INTO ledger.journal_notes (tenant_id, note_id, account_id, idempotency_key, "
            "trade_id, order_id, instrument_id, tags, version, deleted, record) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, note_id) DO UPDATE SET tags = EXCLUDED.tags, "
            "version = EXCLUDED.version, deleted = EXCLUDED.deleted, record = EXCLUDED.record",
            [self._t, note.note_id, note.account_id, record.idempotency_key, note.trade_id,
             note.order_id, note.instrument_id, [str(getattr(t, "root", t)) for t in note.tags], note.version,
             record.deleted_at is not None, Jsonb(record.model_dump(mode="json"))],
        )  # fmt: skip

    async def add_note_revision(self, revision: NoteRevision) -> None:
        await self._c.execute(
            "INSERT INTO ledger.journal_note_revisions (tenant_id, note_id, version, action, "
            "actor_id, at, record) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [self._t, revision.note_id, revision.version, revision.action, revision.actor_id,
             revision.at, Jsonb(revision.model_dump(mode="json"))],
        )  # fmt: skip

    async def note_revisions(self, note_id: str) -> list[NoteRevision]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.journal_note_revisions WHERE note_id = %s "
                "ORDER BY version",
                [note_id],
            )
        ).fetchall()
        return [NoteRevision.model_validate(row["record"]) for row in rows]

    async def list_notes(
        self, account_id: str, *, trade_id: str | None, order_id: str | None,
        instrument_id: str | None, tag: str | None, before: str | None, limit: int,
    ) -> list[NoteRecord]:  # fmt: skip
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.journal_notes WHERE NOT deleted AND account_id = %s "
                "AND (%s::text IS NULL OR trade_id = %s) "
                "AND (%s::text IS NULL OR order_id = %s) "
                "AND (%s::text IS NULL OR instrument_id = %s) "
                "AND (%s::text IS NULL OR tags @> ARRAY[%s::text]) "
                "AND (%s::text IS NULL OR note_id < %s) ORDER BY note_id DESC LIMIT %s",
                [account_id, trade_id, trade_id, order_id, order_id, instrument_id,
                 instrument_id, tag, tag, before, before, limit],
            )
        ).fetchall()  # fmt: skip
        return [NoteRecord.model_validate(row["record"]) for row in rows]

    async def get_action(self, action_id: str) -> ActionRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.corporate_actions WHERE corporate_action_id = %s "
                "FOR UPDATE",
                [action_id],
            )
        ).fetchone()
        return ActionRecord.model_validate(row["record"]) if row else None

    async def put_action(self, record: ActionRecord) -> None:
        await self._c.execute(
            "INSERT INTO ledger.corporate_actions (tenant_id, corporate_action_id, "
            "instrument_id, removed, record) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, corporate_action_id) DO UPDATE SET "
            "removed = EXCLUDED.removed, record = EXCLUDED.record",
            [self._t, record.action.corporate_action_id, record.action.instrument_id,
             record.removed, Jsonb(record.model_dump(mode="json"))],
        )  # fmt: skip

    async def actions(self, instrument_id: str) -> list[ActionRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.corporate_actions WHERE instrument_id = %s "
                "AND NOT removed ORDER BY corporate_action_id",
                [instrument_id],
            )
        ).fetchall()
        return [ActionRecord.model_validate(row["record"]) for row in rows]

    async def settlement_prices(self, instrument_id: str) -> list[SettlementRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.settlement_prices WHERE instrument_id = %s "
                "ORDER BY trading_date",
                [instrument_id],
            )
        ).fetchall()
        return [SettlementRecord.model_validate(row["record"]) for row in rows]

    async def add_settlement_prices(self, records: Sequence[SettlementRecord]) -> None:
        for record in records:
            await self._c.execute(
                "INSERT INTO ledger.settlement_prices (tenant_id, instrument_id, trading_date, "
                "kind, record) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, instrument_id, trading_date) DO NOTHING",
                [self._t, record.instrument_id, record.trading_date, record.kind,
                 Jsonb(record.model_dump(mode="json"))],
            )  # fmt: skip

    async def accounts_trading(self, instrument_id: str) -> list[str]:
        rows = await (
            await self._c.execute(
                "SELECT DISTINCT account_id FROM ledger.trades WHERE instrument_id = %s "
                "ORDER BY account_id",
                [instrument_id],
            )
        ).fetchall()
        return [row["account_id"] for row in rows]

    async def get_order(self, order_id: str) -> OrderRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.orders WHERE order_id = %s FOR UPDATE", [order_id]
            )
        ).fetchone()
        return OrderRecord.model_validate(row["record"]) if row else None

    async def put_order(self, order: OrderRecord) -> None:
        await self._c.execute(
            "INSERT INTO ledger.orders (tenant_id, order_id, account_id, decision_id, final, "
            "outcome, record) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, order_id) DO UPDATE SET final = EXCLUDED.final, "
            "outcome = EXCLUDED.outcome, record = EXCLUDED.record",
            [self._t, order.order_id, order.account_id, order.decision_id,
             order.final_since is not None, order.outcome, Jsonb(order.model_dump(mode="json"))],
        )  # fmt: skip

    async def unreconciled_orders(self, account_id: str) -> list[OrderRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.orders WHERE account_id = %s AND final "
                "AND decision_id IS NOT NULL AND outcome IS DISTINCT FROM 'RECONCILED' "
                "ORDER BY order_id",
                [account_id],
            )
        ).fetchall()
        return [OrderRecord.model_validate(row["record"]) for row in rows]

    async def statement_by_key(self, idempotency_key: str) -> StatementRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.statement_reconciliations WHERE idempotency_key = %s",
                [idempotency_key],
            )
        ).fetchone()
        return StatementRecord.model_validate(row["record"]) if row else None

    async def add_statement(self, record: StatementRecord) -> None:
        result = record.result
        await self._c.execute(
            "INSERT INTO ledger.statement_reconciliations (tenant_id, "
            "statement_reconciliation_id, account_id, idempotency_key, status, record) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [self._t, result.statement_reconciliation_id, result.account_id,
             record.idempotency_key, result.status.value,
             Jsonb(record.model_dump(mode="json", by_alias=True))],
        )  # fmt: skip

    async def get_statement(self, statement_reconciliation_id: str) -> StatementRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.statement_reconciliations "
                "WHERE statement_reconciliation_id = %s",
                [statement_reconciliation_id],
            )
        ).fetchone()
        return StatementRecord.model_validate(row["record"]) if row else None

    async def list_statements(
        self, account_id: str, *, before: str | None, limit: int
    ) -> list[StatementRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.statement_reconciliations WHERE account_id = %s "
                "AND (%s::text IS NULL OR statement_reconciliation_id < %s) "
                "ORDER BY statement_reconciliation_id DESC LIMIT %s",
                [account_id, before, before, limit],
            )
        ).fetchall()
        return [StatementRecord.model_validate(row["record"]) for row in rows]

    async def resolve_case(self, case_id: str, now: datetime) -> models.ReconciliationCase | None:
        row = await (
            await self._c.execute(
                "UPDATE ledger.reconciliation_cases SET status = 'RESOLVED', "
                "record = record || %s WHERE case_id = %s AND status = 'OPEN' RETURNING record",
                [Jsonb({"status": "RESOLVED", "resolved_at": now.isoformat()}), case_id],
            )
        ).fetchone()
        return models.ReconciliationCase.model_validate(row["record"]) if row else None

    async def external_by_key(self, account_id: str, key: str) -> ExternalRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.external_activity "
                "WHERE account_id = %s AND activity_key = %s",
                [account_id, key],
            )
        ).fetchone()
        return ExternalRecord.model_validate(row["record"]) if row else None

    async def put_external(self, record: ExternalRecord) -> None:
        item = record.item
        await self._c.execute(
            "INSERT INTO ledger.external_activity (tenant_id, external_activity_id, account_id, "
            "activity_key, status, record) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, external_activity_id) DO UPDATE "
            "SET status = EXCLUDED.status, record = EXCLUDED.record",
            [self._t, item.external_activity_id, item.account_id, record.key,
             item.status.value, Jsonb(record.model_dump(mode="json", by_alias=True))],
        )  # fmt: skip

    async def list_external(
        self, account_id: str, *, status: str | None, before: str | None, limit: int | None
    ) -> list[ExternalRecord]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.external_activity WHERE account_id = %s "
                "AND (%s::text IS NULL OR status = %s) "
                "AND (%s::text IS NULL OR external_activity_id < %s) "
                "ORDER BY external_activity_id DESC LIMIT %s",
                [account_id, status, status, before, before, limit],
            )
        ).fetchall()
        return [ExternalRecord.model_validate(row["record"]) for row in rows]

    async def fx_by_key(self, idempotency_key: str) -> FxRecord | None:
        row = await (
            await self._c.execute(
                "SELECT record FROM ledger.fx_rates WHERE idempotency_key = %s",
                [idempotency_key],
            )
        ).fetchone()
        return FxRecord.model_validate(row["record"]) if row else None

    async def add_fx_rate(self, record: FxRecord) -> None:
        rate = record.rate
        await self._c.execute(
            "INSERT INTO ledger.fx_rates (tenant_id, fx_rate_id, account_id, from_currency, "
            "to_currency, as_of, idempotency_key, record) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            [self._t, rate.fx_rate_id, rate.account_id, rate.from_currency, rate.to_currency,
             rate.as_of, record.idempotency_key,
             Jsonb(record.model_dump(mode="json", by_alias=True))],
        )  # fmt: skip

    async def fx_rates(
        self, account_id: str, *, before: str | None = None, limit: int | None = None
    ) -> list[models.FxRate]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.fx_rates WHERE account_id = %s "
                "AND (%s::text IS NULL OR fx_rate_id < %s) ORDER BY fx_rate_id DESC LIMIT %s",
                [account_id, before, before, limit],
            )
        ).fetchall()
        return [FxRecord.model_validate(row["record"]).rate for row in rows]

    async def add_reconciliation(self, result: models.OrderReconciliation) -> None:
        await self._c.execute(
            "INSERT INTO ledger.order_reconciliations (tenant_id, reconciliation_id, account_id, "
            "order_id, status, record) VALUES (%s, %s, %s, %s, %s, %s)",
            [self._t, result.reconciliation_id, result.account_id, result.order_id,
             result.status.value, Jsonb(result.to_wire())],
        )  # fmt: skip

    async def list_reconciliations(
        self, account_id: str, *, order_id: str | None, before: str | None, limit: int
    ) -> list[models.OrderReconciliation]:
        rows = await (
            await self._c.execute(
                "SELECT record FROM ledger.order_reconciliations WHERE account_id = %s "
                "AND (%s::text IS NULL OR order_id = %s) "
                "AND (%s::text IS NULL OR reconciliation_id < %s) "
                "ORDER BY reconciliation_id DESC LIMIT %s",
                [account_id, order_id, order_id, before, before, limit],
            )
        ).fetchall()
        return [models.OrderReconciliation.model_validate(row["record"]) for row in rows]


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
