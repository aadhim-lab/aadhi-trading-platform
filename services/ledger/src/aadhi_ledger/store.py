"""What the ledger stores, and the in-memory store.

All access goes through a transaction opened for one tenant. The service logic is written
once against ``Tx``; ``MemoryStore`` (here) and ``PostgresStore`` (``pg.py``) implement it.
The memory store is for tests and local development: it keeps nothing across a restart.

Three kinds of data, kept apart on purpose:

- **Facts, append-only.** Delivered events (``inbox``), trades, and ledger entries. Nothing
  here is ever changed or removed; PostgreSQL refuses it with a trigger.
- **Read models, rebuilt from the facts.** A position per instrument, and for each trade
  the posting group that currently books it. These are replaced when a late or corrected
  trade changes them, and could be thrown away and rebuilt from the trades.
- **Work in progress.** The outbox of events to publish, reports and reconciliation cases.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from aadhi_contracts import models
from aadhi_contracts.base import DecimalStr
from pydantic import BaseModel

__all__ = [
    "AccountRecord",
    "BookingRef",
    "ExternalRecord",
    "FxRecord",
    "InboxRow",
    "LedgerStore",
    "LotRecord",
    "MemoryStore",
    "PendingRecord",
    "PositionRecord",
    "ReportRecord",
    "SettlementRecord",
    "StatementRecord",
    "TradeRecord",
    "Tx",
]


class TradeRecord(BaseModel):
    """One execution as the ledger keeps it. Never changed after it is written."""

    trade_id: str
    account_id: str
    instrument_id: str
    side: models.Side
    quantity: DecimalStr
    price: DecimalStr
    currency: str
    multiplier: DecimalStr
    executed_at: datetime
    source_type: str  # IMPORTED_TRADE or FILL
    source_event_id: str
    source_confidence: models.SourceConfidence
    simulated: bool
    ordinal: int = 0
    fees: list[tuple[str, DecimalStr]] = []
    supersedes: str | None = None
    order_id: str | None = None
    broker_trade_id: str | None = None
    broker_order_id: str | None = None
    import_id: str | None = None
    venue: str | None = None
    natural_key: str | None = None
    """What makes a fill unique at its venue: venue, account and execution ID."""
    recorded_at: datetime
    trade_date: date | None = None
    """The trading day in the market's time zone. None, like the four fields below, for a
    trade recorded before settlement dates were kept; such a trade counts as settled."""
    settlement_date: date | None = None
    settles_at: datetime | None = None
    settlement_cycle: str | None = None
    settlement_basis: str | None = None
    holidays_considered: bool = False
    price_source: str | None = None
    """Code of the provider whose terms forbid passing on the figures of this instrument,
    as the instrument's record said when the trade was written. None when there is none."""
    margined: bool = False
    """True for a future: its value is not paid, only the differences in its price."""
    expiry: datetime | None = None
    """When the contract ends. None for anything that is not a future or an option."""
    settles: bool = False
    """True when the data service states settlement prices for the instrument."""


class SettlementRecord(BaseModel):
    """What a contract was settled at on one day, as the data service stated it. Kept for
    the workspace and never changed: the ledger books against it and never against a quote."""

    instrument_id: str
    trading_date: date
    settled_at: datetime
    kind: str  # DAILY or FINAL
    price: DecimalStr
    currency: str
    underlying_price: DecimalStr | None = None
    data_source: str
    recorded_at: datetime
    fee_schedule: str | None = None
    """Version of the charges schedule (``aadhi_sdk.fees.CONTRACT_SCHEDULES``) applied when
    the contract ended, fixed when the price was recorded. None: no charges are booked."""

    @property
    def settlement_id(self) -> str:
        """Names the fact in a booking: the same on every booking of the same day."""
        return f"{self.kind.lower()}:{self.instrument_id}:{self.trading_date.isoformat()}"


class LotRecord(BaseModel):
    trade_id: str
    opened_at: datetime
    quantity: DecimalStr
    cost: DecimalStr


class ActionRecord(BaseModel):
    """A corporate action as the data service announced it, for the whole workspace."""

    action: models.CorporateAction
    removed: bool = False
    """Removed by the person who recorded it. Kept, so that a late copy of the recording
    does not bring it back."""


class AdjustmentRecord(BaseModel):
    corporate_action_id: str
    type: str
    ex_date: date
    quantity_before: DecimalStr
    quantity_after: DecimalStr
    fraction_not_carried: DecimalStr
    cash: DecimalStr | None = None


class PendingRecord(BaseModel):
    """A trade that had not settled when its instrument was last booked."""

    trade_id: str
    settles_at: datetime
    quantity: DecimalStr
    """Signed, and already scaled by any split or bonus since the trade."""
    cash: DecimalStr | None = None
    """Signed. None when the account's cash is held at a broker and not tracked."""


class PositionRecord(BaseModel):
    """Read model: one instrument in one account after all its trades."""

    account_id: str
    instrument_id: str
    currency: str
    multiplier: DecimalStr
    quantity: DecimalStr
    cost_basis: DecimalStr
    average_cost: DecimalStr
    realized_pnl: DecimalStr
    fees: DecimalStr
    lots: list[LotRecord]
    trade_count: int
    source_confidence: models.SourceConfidence
    simulated: bool
    imported_only: bool
    last_trade_at: datetime
    updated_at: datetime
    adjustments: list[AdjustmentRecord] = []
    dividends: DecimalStr = Decimal(0)
    next_action_at: datetime | None = None
    price_source: str | None = None
    pending: list[PendingRecord] = []
    """Trades not settled when the position was booked. A reader leaves out those whose
    time has since come."""
    """When the next recorded corporate action takes effect; the position is booked again
    when it is read on or after that time."""
    margined: bool = False
    expiry: datetime | None = None
    settles: bool = False
    first_trade_at: datetime | None = None
    """When the first trade in force executed. None on a record written before it was kept."""
    settled_through: date | None = None
    """The last day whose settlement price this position was booked with."""
    settlements_booked: list[str] = []
    """The settlement prices this position was booked with, by ``settlement_id``. A price
    recorded later for an earlier day is not in it, and is booked at the next read."""
    settlement_checked_at: datetime | None = None
    """When the data service was last asked for settlement prices of this position."""
    final_settlement: SettlementRecord | None = None
    """The settlement that ended the contract, once it was booked."""


class AccountRecord(BaseModel):
    account_id: str
    base_currency: str
    cost_basis_method: str
    opened_at: datetime
    kind: str | None = None
    """PAPER or IMPORTED once the control service has announced the account; None while
    the ledger has only seen its trades."""


class InboxRow(BaseModel):
    event_id: str
    event_type: str
    account_id: str
    status: str  # APPLIED, IGNORED or PARKED
    reason: str | None = None
    envelope: dict[str, object]
    received_at: datetime


class ReportRecord(BaseModel):
    report: models.Report
    idempotency_key: str
    request_hash: str
    created_by: str
    media_type: str


class NoteRecord(BaseModel):
    """A journal note as stored. A removed note is kept, with the time it was removed."""

    note: models.JournalNote
    idempotency_key: str
    request_hash: str
    deleted_at: datetime | None = None


class NoteRevision(BaseModel):
    """What a note said after one change, and who made it. Never changed afterwards."""

    note_id: str
    account_id: str
    version: int
    action: str  # created, updated or deleted
    actor_id: str
    at: datetime
    text: str
    tags: list[str]


class OrderRecord(BaseModel):
    """What the ledger keeps of an order, to compare it with the books once it is final."""

    order_id: str
    account_id: str
    decision_id: str | None
    instrument_id: str
    side: models.Side
    state: str
    state_sequence: int
    filled_quantity: DecimalStr
    simulated: bool
    final_since: datetime | None = None
    """When the ledger learned of the final state; None while the order is still open."""
    outcome: str | None = None
    """RECONCILED or EXCEPTION as last found; None before the first comparison."""
    outcome_digest: str | None = None


class StatementRecord(BaseModel):
    """One comparison with a venue statement, with the statement as it was given."""

    result: models.StatementReconciliation
    idempotency_key: str
    request_hash: str
    created_by: str
    statement: dict[str, Any]


class FxRecord(BaseModel):
    rate: models.FxRate
    idempotency_key: str
    request_hash: str
    created_by: str


class ExternalRecord(BaseModel):
    """Activity outside the platform, with the key that recognises it in a later statement."""

    item: models.ExternalActivity
    key: str


@dataclass(frozen=True, slots=True)
class BookingRef:
    posting_group_id: str
    digest: str


class Tx(Protocol):
    """One transaction for one tenant. Everything in it commits or nothing does."""

    async def lock_account(self, account_id: str) -> None:
        """Serialise changes to one account until the transaction ends."""

    async def get_account(self, account_id: str) -> AccountRecord | None: ...
    async def put_account(self, account: AccountRecord) -> None: ...

    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        """Of the given events, those already dealt with. A parked event is not: it is
        tried again when it is delivered again."""

    async def inbox_add(self, rows: Sequence[InboxRow]) -> None:
        """Record what happened to each event. Replaces the row of a parked event."""

    async def parked(self, account_ids: Sequence[str]) -> list[InboxRow]:
        """Events of these accounts that are still parked, oldest first."""

    async def known_trades(
        self, account_id: str, trade_ids: Sequence[str], natural_keys: Sequence[str]
    ) -> tuple[dict[str, str], set[str]]:
        """Of the given trade IDs, those recorded for the account (with their instrument);
        and of the given natural keys, those already recorded."""

    async def insert_trades(self, trades: Sequence[TradeRecord]) -> None: ...
    async def trades(
        self, account_id: str, instrument_id: str | None = None
    ) -> list[TradeRecord]: ...

    async def bookings(self, account_id: str, instrument_id: str) -> dict[str, BookingRef]:
        """For each trade of the instrument that is booked now: its posting group."""

    async def set_booking(
        self, account_id: str, instrument_id: str, trade_id: str, ref: BookingRef | None
    ) -> None: ...

    async def insert_groups(self, groups: Sequence[models.PostingGroup]) -> None: ...
    async def group_entries(self, posting_group_id: str) -> list[models.LedgerEntry]: ...
    async def list_entries(
        self, account_id: str, before: int | None, limit: int
    ) -> list[tuple[int, models.LedgerEntry]]:
        """Newest first. ``before`` is the position of the last entry of the previous page."""

    async def all_entries(self, account_id: str) -> list[models.LedgerEntry]:
        """Every entry of the account, oldest first."""

    async def put_position(self, position: PositionRecord) -> None: ...
    async def positions(self, account_id: str) -> list[PositionRecord]: ...

    async def add_case(self, case: models.ReconciliationCase) -> None: ...
    async def open_cases(self, account_id: str) -> list[models.ReconciliationCase]: ...
    async def resolve_cases(
        self, source_event_id: str, now: datetime
    ) -> list[models.ReconciliationCase]:
        """Close the cases opened for an event that has now been booked. Returns the cases
        this call closed."""
        ...

    async def balances(self, account_id: str) -> dict[str, Decimal]:
        """Debits less credits for each ledger account of the trading account."""

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        """Reserve ``count`` event sequence numbers; returns the first."""

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None: ...
    async def list_events(self) -> list[models.EventEnvelope]: ...

    async def report_by_key(self, idempotency_key: str) -> ReportRecord | None: ...
    async def insert_report(self, record: ReportRecord, content: bytes) -> None: ...
    async def get_report(self, report_id: str) -> tuple[ReportRecord, bytes] | None: ...
    async def list_reports(self) -> list[ReportRecord]:
        """Newest first."""

    async def get_trade(self, account_id: str, trade_id: str) -> TradeRecord | None: ...
    async def note_by_key(self, idempotency_key: str) -> NoteRecord | None: ...
    async def get_note(self, note_id: str) -> NoteRecord | None:
        """The note, removed or not."""

    async def put_note(self, record: NoteRecord) -> None:
        """Insert the note, or replace it with its next version."""

    async def add_note_revision(self, revision: NoteRevision) -> None: ...
    async def note_revisions(self, note_id: str) -> list[NoteRevision]:
        """Oldest first."""

    async def list_notes(
        self, account_id: str, *, trade_id: str | None, order_id: str | None,
        instrument_id: str | None, tag: str | None, before: str | None, limit: int,
    ) -> list[NoteRecord]:  # fmt: skip
        """Notes of the account that are not removed, newest first. ``before`` is the ID of
        the last note of the previous page."""

    async def get_action(self, action_id: str) -> ActionRecord | None: ...
    async def put_action(self, record: ActionRecord) -> None: ...
    async def actions(self, instrument_id: str) -> list[ActionRecord]:
        """The instrument's corporate actions that have not been removed."""
        ...

    async def accounts_trading(self, instrument_id: str) -> list[str]:
        """Accounts of the workspace with a trade in the instrument."""
        ...

    async def settlement_prices(self, instrument_id: str) -> list[SettlementRecord]:
        """The settlement prices recorded for the instrument, oldest first."""
        ...

    async def add_settlement_prices(self, records: Sequence[SettlementRecord]) -> None:
        """Keep the prices not yet recorded. A day already recorded stays as it is."""
        ...

    async def get_order(self, order_id: str) -> OrderRecord | None: ...
    async def put_order(self, order: OrderRecord) -> None: ...
    async def unreconciled_orders(self, account_id: str) -> list[OrderRecord]:
        """Final orders of the account, from a decision, not yet found RECONCILED."""
        ...

    async def add_reconciliation(self, result: models.OrderReconciliation) -> None: ...
    async def list_reconciliations(
        self, account_id: str, *, order_id: str | None, before: str | None, limit: int
    ) -> list[models.OrderReconciliation]:
        """Newest first."""
        ...

    async def statement_by_key(self, idempotency_key: str) -> StatementRecord | None: ...
    async def add_statement(self, record: StatementRecord) -> None: ...
    async def get_statement(self, statement_reconciliation_id: str) -> StatementRecord | None: ...
    async def list_statements(
        self, account_id: str, *, before: str | None, limit: int
    ) -> list[StatementRecord]:
        """Newest first."""
        ...

    async def resolve_case(self, case_id: str, now: datetime) -> models.ReconciliationCase | None:
        """Close one open case. Returns it as closed, or None when it was not open."""
        ...

    async def external_by_key(self, account_id: str, key: str) -> ExternalRecord | None: ...
    async def put_external(self, record: ExternalRecord) -> None:
        """Insert the item, or replace it when its status changes."""
        ...

    async def list_external(
        self, account_id: str, *, status: str | None, before: str | None, limit: int | None
    ) -> list[ExternalRecord]:
        """Newest first."""
        ...

    async def fx_by_key(self, idempotency_key: str) -> FxRecord | None: ...
    async def add_fx_rate(self, record: FxRecord) -> None: ...
    async def fx_rates(
        self, account_id: str, *, before: str | None = None, limit: int | None = None
    ) -> list[models.FxRate]:
        """The account's recorded rates, newest record first."""
        ...


class LedgerStore(Protocol):
    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]: ...
    async def ready(self) -> bool: ...


# -- in memory ------------------------------------------------------------------------


@dataclass
class _Tenant:
    accounts: dict[str, AccountRecord] = field(default_factory=dict)
    inbox: dict[str, InboxRow] = field(default_factory=dict)
    trades: list[TradeRecord] = field(default_factory=list)
    bookings: dict[tuple[str, str], dict[str, BookingRef]] = field(default_factory=dict)
    entries: list[models.LedgerEntry] = field(default_factory=list)
    positions: dict[tuple[str, str], PositionRecord] = field(default_factory=dict)
    cases: list[models.ReconciliationCase] = field(default_factory=list)
    sequences: dict[str, int] = field(default_factory=dict)
    events: list[models.EventEnvelope] = field(default_factory=list)
    reports: dict[str, tuple[ReportRecord, bytes]] = field(default_factory=dict)
    notes: dict[str, NoteRecord] = field(default_factory=dict)
    orders: dict[str, OrderRecord] = field(default_factory=dict)
    actions: dict[str, ActionRecord] = field(default_factory=dict)
    settlements: dict[tuple[str, date], SettlementRecord] = field(default_factory=dict)
    reconciliations: list[models.OrderReconciliation] = field(default_factory=list)
    note_revisions: list[NoteRevision] = field(default_factory=list)
    statements: list[StatementRecord] = field(default_factory=list)
    external: dict[str, ExternalRecord] = field(default_factory=dict)
    fx: list[FxRecord] = field(default_factory=list)


class _MemoryTx:
    def __init__(self, data: _Tenant) -> None:
        self._d = data

    async def lock_account(self, account_id: str) -> None:
        return None  # the store-wide lock already serialises everything

    async def get_account(self, account_id: str) -> AccountRecord | None:
        return self._d.accounts.get(account_id)

    async def put_account(self, account: AccountRecord) -> None:
        self._d.accounts[account.account_id] = account

    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        return {
            event_id
            for event_id in event_ids
            if event_id in self._d.inbox and self._d.inbox[event_id].status != "PARKED"
        }

    async def inbox_add(self, rows: Sequence[InboxRow]) -> None:
        for row in rows:
            self._d.inbox[row.event_id] = row

    async def parked(self, account_ids: Sequence[str]) -> list[InboxRow]:
        return [
            row
            for row in self._d.inbox.values()
            if row.status == "PARKED" and row.account_id in account_ids
        ]

    async def known_trades(
        self, account_id: str, trade_ids: Sequence[str], natural_keys: Sequence[str]
    ) -> tuple[dict[str, str], set[str]]:
        ids, keys = set(trade_ids), set(natural_keys)
        mine = [t for t in self._d.trades if t.account_id == account_id]
        return (
            {t.trade_id: t.instrument_id for t in mine if t.trade_id in ids},
            {t.natural_key for t in mine if t.natural_key is not None and t.natural_key in keys},
        )

    async def insert_trades(self, trades: Sequence[TradeRecord]) -> None:
        self._d.trades.extend(trades)

    async def trades(self, account_id: str, instrument_id: str | None = None) -> list[TradeRecord]:
        return [
            t
            for t in self._d.trades
            if t.account_id == account_id
            and (instrument_id is None or t.instrument_id == instrument_id)
        ]

    async def bookings(self, account_id: str, instrument_id: str) -> dict[str, BookingRef]:
        return dict(self._d.bookings.get((account_id, instrument_id), {}))

    async def set_booking(
        self, account_id: str, instrument_id: str, trade_id: str, ref: BookingRef | None
    ) -> None:
        current = self._d.bookings.setdefault((account_id, instrument_id), {})
        if ref is None:
            current.pop(trade_id, None)
        else:
            current[trade_id] = ref

    async def insert_groups(self, groups: Sequence[models.PostingGroup]) -> None:
        for group in groups:
            self._d.entries.extend(group.entries)

    async def group_entries(self, posting_group_id: str) -> list[models.LedgerEntry]:
        return [e for e in self._d.entries if e.posting_group_id == posting_group_id]

    async def list_entries(
        self, account_id: str, before: int | None, limit: int
    ) -> list[tuple[int, models.LedgerEntry]]:
        numbered = [
            (n, e)
            for n, e in enumerate(self._d.entries, start=1)
            if e.account_id == account_id and (before is None or n < before)
        ]
        return list(reversed(numbered))[:limit]

    async def all_entries(self, account_id: str) -> list[models.LedgerEntry]:
        return [e for e in self._d.entries if e.account_id == account_id]

    async def put_position(self, position: PositionRecord) -> None:
        self._d.positions[(position.account_id, position.instrument_id)] = position

    async def positions(self, account_id: str) -> list[PositionRecord]:
        found = [p for (account, _), p in self._d.positions.items() if account == account_id]
        return sorted(found, key=lambda p: p.instrument_id)

    async def add_case(self, case: models.ReconciliationCase) -> None:
        self._d.cases.append(case)

    async def open_cases(self, account_id: str) -> list[models.ReconciliationCase]:
        return [c for c in self._d.cases if c.account_id == account_id and c.status.value == "OPEN"]

    def _close(self, chosen: Callable[[models.ReconciliationCase], bool], now: datetime) -> list[models.ReconciliationCase]:  # fmt: skip
        closed = []
        for n, case in enumerate(self._d.cases):
            if case.status.value == "OPEN" and chosen(case):
                self._d.cases[n] = case.model_copy(
                    update={
                        "status": models.ReconciliationCaseStatus.RESOLVED, "resolved_at": now
                    }
                )  # fmt: skip
                closed.append(self._d.cases[n])
        return closed

    async def resolve_cases(
        self, source_event_id: str, now: datetime
    ) -> list[models.ReconciliationCase]:
        return self._close(lambda c: c.source_event_id == source_event_id, now)

    async def balances(self, account_id: str) -> dict[str, Decimal]:
        totals: dict[str, Decimal] = {}
        for e in self._d.entries:
            if e.account_id == account_id:
                signed = e.amount.amount if e.direction.value == "DEBIT" else -e.amount.amount
                totals[e.ledger_account] = totals.get(e.ledger_account, Decimal(0)) + signed
        return totals

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        first = self._d.sequences.get(partition_key, 0) + 1
        self._d.sequences[partition_key] = first + count - 1
        return first

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None:
        self._d.events.extend(events)

    async def list_events(self) -> list[models.EventEnvelope]:
        return list(self._d.events)

    async def report_by_key(self, idempotency_key: str) -> ReportRecord | None:
        for record, _ in self._d.reports.values():
            if record.idempotency_key == idempotency_key:
                return record
        return None

    async def insert_report(self, record: ReportRecord, content: bytes) -> None:
        self._d.reports[record.report.report_id] = (record, content)

    async def get_report(self, report_id: str) -> tuple[ReportRecord, bytes] | None:
        return self._d.reports.get(report_id)

    async def list_reports(self) -> list[ReportRecord]:
        return [record for record, _ in reversed(self._d.reports.values())]

    async def get_trade(self, account_id: str, trade_id: str) -> TradeRecord | None:
        for trade in self._d.trades:
            if trade.trade_id == trade_id and trade.account_id == account_id:
                return trade
        return None

    async def note_by_key(self, idempotency_key: str) -> NoteRecord | None:
        for record in self._d.notes.values():
            if record.idempotency_key == idempotency_key:
                return record
        return None

    async def get_note(self, note_id: str) -> NoteRecord | None:
        return self._d.notes.get(note_id)

    async def put_note(self, record: NoteRecord) -> None:
        self._d.notes[record.note.note_id] = record

    async def add_note_revision(self, revision: NoteRevision) -> None:
        self._d.note_revisions.append(revision)

    async def note_revisions(self, note_id: str) -> list[NoteRevision]:
        return [r for r in self._d.note_revisions if r.note_id == note_id]

    async def list_notes(
        self, account_id: str, *, trade_id: str | None, order_id: str | None,
        instrument_id: str | None, tag: str | None, before: str | None, limit: int,
    ) -> list[NoteRecord]:  # fmt: skip
        chosen = [
            r
            for r in self._d.notes.values()
            if r.deleted_at is None
            and r.note.account_id == account_id
            and (trade_id is None or r.note.trade_id == trade_id)
            and (order_id is None or r.note.order_id == order_id)
            and (instrument_id is None or r.note.instrument_id == instrument_id)
            and (tag is None or tag in [getattr(t, "root", t) for t in r.note.tags])
            and (before is None or r.note.note_id < before)
        ]
        return sorted(chosen, key=lambda r: r.note.note_id, reverse=True)[:limit]

    async def get_action(self, action_id: str) -> ActionRecord | None:
        return self._d.actions.get(action_id)

    async def put_action(self, record: ActionRecord) -> None:
        self._d.actions[record.action.corporate_action_id] = record

    async def actions(self, instrument_id: str) -> list[ActionRecord]:
        return [
            r
            for _, r in sorted(self._d.actions.items())
            if r.action.instrument_id == instrument_id and not r.removed
        ]

    async def accounts_trading(self, instrument_id: str) -> list[str]:
        return sorted({t.account_id for t in self._d.trades if t.instrument_id == instrument_id})

    async def settlement_prices(self, instrument_id: str) -> list[SettlementRecord]:
        found = [r for (i, _), r in self._d.settlements.items() if i == instrument_id]
        return sorted(found, key=lambda r: r.trading_date)

    async def add_settlement_prices(self, records: Sequence[SettlementRecord]) -> None:
        for record in records:
            self._d.settlements.setdefault((record.instrument_id, record.trading_date), record)

    async def get_order(self, order_id: str) -> OrderRecord | None:
        return self._d.orders.get(order_id)

    async def put_order(self, order: OrderRecord) -> None:
        self._d.orders[order.order_id] = order

    async def unreconciled_orders(self, account_id: str) -> list[OrderRecord]:
        return sorted(
            (
                o
                for o in self._d.orders.values()
                if o.account_id == account_id
                and o.final_since is not None
                and o.decision_id is not None
                and o.outcome != "RECONCILED"
            ),
            key=lambda o: o.order_id,
        )

    async def statement_by_key(self, idempotency_key: str) -> StatementRecord | None:
        return next((s for s in self._d.statements if s.idempotency_key == idempotency_key), None)

    async def add_statement(self, record: StatementRecord) -> None:
        self._d.statements.append(record)

    async def get_statement(self, statement_reconciliation_id: str) -> StatementRecord | None:
        return next(
            (
                s
                for s in self._d.statements
                if s.result.statement_reconciliation_id == statement_reconciliation_id
            ),
            None,
        )

    async def list_statements(
        self, account_id: str, *, before: str | None, limit: int
    ) -> list[StatementRecord]:
        chosen = [
            s
            for s in self._d.statements
            if s.result.account_id == account_id
            and (before is None or s.result.statement_reconciliation_id < before)
        ]
        return sorted(chosen, key=lambda s: s.result.statement_reconciliation_id, reverse=True)[
            :limit
        ]

    async def resolve_case(self, case_id: str, now: datetime) -> models.ReconciliationCase | None:
        closed = self._close(lambda c: c.case_id == case_id, now)
        return closed[0] if closed else None

    async def external_by_key(self, account_id: str, key: str) -> ExternalRecord | None:
        return next(
            (
                r
                for r in self._d.external.values()
                if r.item.account_id == account_id and r.key == key
            ),
            None,
        )

    async def put_external(self, record: ExternalRecord) -> None:
        self._d.external[record.item.external_activity_id] = record

    async def list_external(
        self, account_id: str, *, status: str | None, before: str | None, limit: int | None
    ) -> list[ExternalRecord]:
        chosen = [
            r
            for r in self._d.external.values()
            if r.item.account_id == account_id
            and (status is None or r.item.status.value == status)
            and (before is None or r.item.external_activity_id < before)
        ]
        return sorted(chosen, key=lambda r: r.item.external_activity_id, reverse=True)[:limit]

    async def fx_by_key(self, idempotency_key: str) -> FxRecord | None:
        return next((r for r in self._d.fx if r.idempotency_key == idempotency_key), None)

    async def add_fx_rate(self, record: FxRecord) -> None:
        self._d.fx.append(record)

    async def fx_rates(
        self, account_id: str, *, before: str | None = None, limit: int | None = None
    ) -> list[models.FxRate]:
        chosen = [
            r.rate
            for r in self._d.fx
            if r.rate.account_id == account_id and (before is None or r.rate.fx_rate_id < before)
        ]
        return sorted(chosen, key=lambda r: r.fx_rate_id, reverse=True)[:limit]

    async def add_reconciliation(self, result: models.OrderReconciliation) -> None:
        self._d.reconciliations.append(result)

    async def list_reconciliations(
        self, account_id: str, *, order_id: str | None, before: str | None, limit: int
    ) -> list[models.OrderReconciliation]:
        chosen = [
            r
            for r in self._d.reconciliations
            if r.account_id == account_id
            and (order_id is None or r.order_id == order_id)
            and (before is None or r.reconciliation_id < before)
        ]
        return sorted(chosen, key=lambda r: r.reconciliation_id, reverse=True)[:limit]


class MemoryStore:
    def __init__(self) -> None:
        self._tenants: dict[str, _Tenant] = {}
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> AsyncIterator[Tx]:
        if not tenant_id:
            raise ValueError("a transaction needs a tenant")
        async with self._lock:
            before = copy.deepcopy(self._tenants.get(tenant_id))
            data = self._tenants.setdefault(tenant_id, _Tenant())
            try:
                yield _MemoryTx(data)
            except BaseException:
                if before is None:
                    self._tenants.pop(tenant_id, None)
                else:
                    self._tenants[tenant_id] = before
                raise

    async def ready(self) -> bool:
        return True
