"""What cost analysis stores, and the in-memory store.

All access goes through a transaction opened for one tenant. ``MemoryStore`` (here) and
``PostgresStore`` (``pg.py``) implement ``Tx``. The memory store is for tests and local
development: it keeps nothing across a restart.

Executions and order states are what was delivered. Analyses are never changed: a new
calculation that differs from the current one is stored beside it and supersedes it.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from aadhi_contracts import models
from aadhi_contracts.base import DecimalStr
from pydantic import BaseModel

__all__ = ["Analysis", "ExecutionRecord", "MemoryStore", "OrderRecord", "TcaStore", "Tx"]


class ExecutionRecord(BaseModel):
    """One imported trade or one fill, with the instrument terms it was analysed under."""

    trade_id: str
    account_id: str
    instrument_id: str
    side: models.Side
    quantity: DecimalStr
    price: DecimalStr
    currency: str
    multiplier: DecimalStr
    venue: str
    asset_class: str
    executed_at: datetime
    trade_day: date
    """The trading day in the market's own time zone; charges are levied per day."""
    imported: bool
    group_key: str
    """Imported trades: the broker's order number, or the trade itself. Fills: the order."""
    order_id: str | None = None
    fees: dict[str, DecimalStr] | None = None
    fee_currency: str | None = None
    fee_schedule_version: str | None = None
    supersedes: str | None = None
    superseded_by: str | None = None
    subject_id: str | None = None
    simulated: bool
    source_confidence: models.SourceConfidence
    ordinal: int = 0
    price_source: str | None = None
    """Code of the provider whose terms forbid passing on the figures of this instrument,
    as its record said when the execution was written. None when there is none."""


class OrderRecord(BaseModel):
    """The latest state of an order, and the benchmark prices found for it."""

    order: models.Order
    multiplier: DecimalStr
    venue: str
    asset_class: str
    currency: str
    reference_price: DecimalStr | None = None
    horizon_price: DecimalStr | None = None
    price_source: str | None = None


class Analysis(BaseModel):
    report: models.TcaReport
    digest: str
    cohort: str
    current: bool = True


@dataclass(frozen=True, slots=True)
class Unit:
    """What is recalculated together: one order, or one instrument-day of imported trades."""

    account_id: str
    order_id: str | None = None
    instrument_id: str | None = None
    trade_day: date | None = None


class Tx(Protocol):
    """One transaction for one tenant. Everything in it commits or nothing does."""

    async def lock_account(self, account_id: str) -> None: ...
    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        """Of the given events, those already dealt with. A waiting event is not."""

    async def inbox_add(self, rows: Sequence[tuple[str, str, str]]) -> None:
        """(event_id, event_type, account_id) of events now dealt with."""

    async def waiting_add(self, account_id: str, envelope: models.EventEnvelope) -> None:
        """Keep an event that cannot be analysed yet. It is tried again with the next
        events of its account."""

    async def waiting(self, account_ids: Sequence[str]) -> list[models.EventEnvelope]: ...

    async def get_executions(self, trade_ids: Sequence[str]) -> dict[str, ExecutionRecord]: ...
    async def insert_executions(self, records: Sequence[ExecutionRecord]) -> None: ...
    async def mark_superseded(self, trade_id: str, by: str) -> None: ...
    async def set_subject(self, trade_ids: Sequence[str], subject_id: str) -> None: ...
    async def executions_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> list[ExecutionRecord]:
        """Imported trades of one instrument on one trading day, superseded ones included."""

    async def executions_of_order(self, order_id: str) -> list[ExecutionRecord]: ...
    async def get_order(self, order_id: str) -> OrderRecord | None: ...
    async def put_order(self, record: OrderRecord) -> None: ...

    async def current_analysis(self, subject_id: str) -> Analysis | None: ...
    async def insert_analysis(self, analysis: Analysis) -> None:
        """Store an analysis as the current one for its subject; the earlier one is kept."""

    async def retire_analysis(self, subject_id: str) -> None:
        """The subject no longer exists (its trades were regrouped): nothing is current."""

    async def current_subjects_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> set[str]: ...
    async def list_current(
        self, account_id: str, start: datetime | None, end: datetime | None,
        *, after: str | None = None, limit: int | None = None,
    ) -> list[Analysis] | None:  # fmt: skip
        """Current analyses of the account, newest execution first. ``after`` is the ID of
        the analysis the last page ended with, which may have been superseded since; None is
        returned when the account has no such analysis."""

    async def reserve_sequences(self, partition_key: str, count: int) -> int: ...
    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None: ...
    async def list_events(self) -> list[models.EventEnvelope]: ...


class TcaStore(Protocol):
    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]: ...
    async def ready(self) -> bool: ...


# -- in memory ------------------------------------------------------------------------


@dataclass
class _Tenant:
    inbox: set[str] = field(default_factory=set)
    waiting: dict[str, tuple[str, models.EventEnvelope]] = field(default_factory=dict)
    executions: dict[str, ExecutionRecord] = field(default_factory=dict)
    orders: dict[str, OrderRecord] = field(default_factory=dict)
    analyses: list[Analysis] = field(default_factory=list)
    sequences: dict[str, int] = field(default_factory=dict)
    events: list[models.EventEnvelope] = field(default_factory=list)


def _sort_key(analysis: Analysis) -> tuple[datetime, str]:
    report = analysis.report
    return (report.first_executed_at or report.calculated_at, report.tca_id)


class _MemoryTx:
    def __init__(self, data: _Tenant) -> None:
        self._d = data

    async def lock_account(self, account_id: str) -> None:
        return None

    async def inbox_known(self, event_ids: Sequence[str]) -> set[str]:
        return {e for e in event_ids if e in self._d.inbox}

    async def inbox_add(self, rows: Sequence[tuple[str, str, str]]) -> None:
        for event_id, _, _ in rows:
            self._d.inbox.add(event_id)
            self._d.waiting.pop(event_id, None)

    async def waiting_add(self, account_id: str, envelope: models.EventEnvelope) -> None:
        self._d.waiting[envelope.event_id] = (account_id, envelope)

    async def waiting(self, account_ids: Sequence[str]) -> list[models.EventEnvelope]:
        return [e for account, e in self._d.waiting.values() if account in account_ids]

    async def get_executions(self, trade_ids: Sequence[str]) -> dict[str, ExecutionRecord]:
        return {t: self._d.executions[t] for t in trade_ids if t in self._d.executions}

    async def insert_executions(self, records: Sequence[ExecutionRecord]) -> None:
        for record in records:
            self._d.executions[record.trade_id] = record

    async def mark_superseded(self, trade_id: str, by: str) -> None:
        record = self._d.executions[trade_id]
        self._d.executions[trade_id] = record.model_copy(update={"superseded_by": by})

    async def set_subject(self, trade_ids: Sequence[str], subject_id: str) -> None:
        for trade_id in trade_ids:
            record = self._d.executions[trade_id]
            self._d.executions[trade_id] = record.model_copy(update={"subject_id": subject_id})

    async def executions_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> list[ExecutionRecord]:
        return [
            e
            for e in self._d.executions.values()
            if e.imported
            and (e.account_id, e.instrument_id, e.trade_day)
            == (account_id, instrument_id, trade_day)
        ]

    async def executions_of_order(self, order_id: str) -> list[ExecutionRecord]:
        return [e for e in self._d.executions.values() if e.order_id == order_id]

    async def get_order(self, order_id: str) -> OrderRecord | None:
        return self._d.orders.get(order_id)

    async def put_order(self, record: OrderRecord) -> None:
        self._d.orders[record.order.order_id] = record

    async def current_analysis(self, subject_id: str) -> Analysis | None:
        for analysis in self._d.analyses:
            if analysis.current and analysis.report.subject_id == subject_id:
                return analysis
        return None

    async def retire_analysis(self, subject_id: str) -> None:
        self._d.analyses = [
            a.model_copy(update={"current": False}) if a.report.subject_id == subject_id else a
            for a in self._d.analyses
        ]

    async def insert_analysis(self, analysis: Analysis) -> None:
        await self.retire_analysis(analysis.report.subject_id)
        self._d.analyses.append(analysis)

    async def current_subjects_of_day(
        self, account_id: str, instrument_id: str, trade_day: date
    ) -> set[str]:
        return {
            e.subject_id
            for e in await self.executions_of_day(account_id, instrument_id, trade_day)
            if e.subject_id is not None
        }

    async def list_current(
        self, account_id: str, start: datetime | None, end: datetime | None,
        *, after: str | None = None, limit: int | None = None,
    ) -> list[Analysis] | None:  # fmt: skip
        mine = [a for a in self._d.analyses if a.report.account_id == account_id]
        last = next((_sort_key(a) for a in mine if a.report.tca_id == after), None)
        if after is not None and last is None:
            return None
        chosen = [
            a
            for a in mine
            if a.current
            and (start is None or _sort_key(a)[0] >= start)
            and (end is None or _sort_key(a)[0] < end)
            and (last is None or _sort_key(a) < last)
        ]
        return sorted(chosen, key=_sort_key, reverse=True)[:limit]

    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        first = self._d.sequences.get(partition_key, 0) + 1
        self._d.sequences[partition_key] = first + count - 1
        return first

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None:
        self._d.events.extend(events)

    async def list_events(self) -> list[models.EventEnvelope]:
        return list(self._d.events)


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
