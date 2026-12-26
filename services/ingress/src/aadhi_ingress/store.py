"""What the ingress service stores, and the in-memory store.

All access goes through a transaction opened for one tenant. The service logic is written
once against ``Tx``; ``MemoryStore`` (here) and ``PostgresStore`` (``pg.py``) implement it.
The memory store is for tests and local development: it keeps nothing across a restart.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple, Protocol

from aadhi_contracts import models
from aadhi_contracts.base import DecimalStr
from pydantic import BaseModel

__all__ = ["AnnouncedFile", "ImportStore", "MemoryStore", "StagedRow", "Tx"]


class StagedRow(BaseModel):
    """A valid row of an uploaded file, kept until the import is confirmed."""

    row: int
    business_key: str
    row_sha256: str
    label: str  # as it appeared in the file, for example "NSE:RELIANCE"
    instrument_id: str | None
    side: models.Side
    quantity: DecimalStr
    price: DecimalStr
    currency: str
    executed_at: datetime
    broker_trade_id: str | None
    broker_order_id: str | None


class TradeName(NamedTuple):
    """What names a trade in any file: the instrument, the day in India and the broker's number."""

    instrument_id: str
    day: str
    number: str | None


class Claim(NamedTuple):
    """The trade a row of a file stands for."""

    business_key: str
    name: TradeName
    """As the row named it when it was last added. When the trade has another name since, a row
    of another file made another trade of it."""


@dataclass(frozen=True)
class AnnouncedFile:
    """The one file that a token allows somebody to upload."""

    account_id: str
    source: str
    sha256: str
    size: int
    created_by: str
    expires_at: datetime


class Tx(Protocol):
    """One transaction for one tenant. Everything in it commits or nothing does."""

    async def idempotency_get(self, key: str) -> tuple[str, str] | None: ...
    async def idempotency_put(self, key: str, fingerprint: str, import_id: str) -> None: ...
    async def put_upload_session(self, token_hash: str, file: AnnouncedFile) -> None: ...
    async def upload_session(self, token_hash: str) -> AnnouncedFile | None: ...
    async def use_upload_session(self, token_hash: str) -> bool:
        """Removes it. False when it was gone already."""

    async def drop_upload_sessions(self, before: datetime) -> None:
        """Forgets those that ended."""

    async def insert_import(
        self, job: models.ImportJob, rows: Sequence[StagedRow], created_by: str
    ) -> None: ...
    async def get_import(self, import_id: str) -> models.ImportJob | None: ...
    async def update_import(self, job: models.ImportJob) -> None: ...
    async def earliest_import_with_hash(self, account_id: str, sha256: str) -> str | None: ...
    async def applied_import_with_hash(
        self, account_id: str, sha256: str
    ) -> models.ImportJob | None:
        """The newest import of exactly this file that was added to the account."""

    async def staged_rows(self, import_id: str) -> list[StagedRow]: ...
    async def lock_account(self, account_id: str) -> None:
        """Serialise changes to one account's trades until the transaction ends."""

    async def current_trades(
        self, account_id: str, keys: Sequence[str]
    ) -> dict[str, models.ImportedTrade]:
        """The trade of each business key as it stands now, where there is one."""

    async def claims(self, account_id: str, row_keys: Sequence[str]) -> dict[str, Claim]:
        """The trade that each row of a file stands for, by the key of the row."""

    async def claims_on(
        self, account_id: str, business_keys: Sequence[str]
    ) -> list[tuple[str, Claim]]:
        """The rows that stand for one of these trades."""

    async def put_claims(self, account_id: str, claims: Mapping[str, Claim]) -> None: ...
    async def trades_by_number(
        self, account_id: str, numbers: Sequence[str]
    ) -> list[tuple[str, models.ImportedTrade]]:
        """The trades as they stand now, with their business keys, that carry one of the
        broker's trade numbers."""

    async def insert_trades(self, trades: Sequence[tuple[str, models.ImportedTrade]]) -> None: ...
    async def list_trades(self, account_id: str) -> list[models.ImportedTrade]: ...
    async def reserve_sequences(self, partition_key: str, count: int) -> int:
        """Reserve ``count`` event sequence numbers; returns the first."""

    async def add_events(self, events: Sequence[models.EventEnvelope]) -> None: ...
    async def list_events(self) -> list[models.EventEnvelope]: ...


class ImportStore(Protocol):
    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]: ...
    async def ready(self) -> bool: ...


# -- in memory ------------------------------------------------------------------------


@dataclass
class _Tenant:
    imports: dict[str, models.ImportJob] = field(default_factory=dict)
    rows: dict[str, list[StagedRow]] = field(default_factory=dict)
    trades: list[tuple[str, models.ImportedTrade]] = field(default_factory=list)
    claims: dict[tuple[str, str], Claim] = field(default_factory=dict)
    uploads: dict[str, AnnouncedFile] = field(default_factory=dict)
    idempotency: dict[str, tuple[str, str]] = field(default_factory=dict)
    sequences: dict[str, int] = field(default_factory=dict)
    events: list[models.EventEnvelope] = field(default_factory=list)


class _MemoryTx:
    def __init__(self, data: _Tenant) -> None:
        self._d = data

    async def idempotency_get(self, key: str) -> tuple[str, str] | None:
        return self._d.idempotency.get(key)

    async def idempotency_put(self, key: str, fingerprint: str, import_id: str) -> None:
        self._d.idempotency[key] = (fingerprint, import_id)

    async def put_upload_session(self, token_hash: str, file: AnnouncedFile) -> None:
        self._d.uploads[token_hash] = file

    async def upload_session(self, token_hash: str) -> AnnouncedFile | None:
        return self._d.uploads.get(token_hash)

    async def use_upload_session(self, token_hash: str) -> bool:
        return self._d.uploads.pop(token_hash, None) is not None

    async def drop_upload_sessions(self, before: datetime) -> None:
        self._d.uploads = {k: f for k, f in self._d.uploads.items() if f.expires_at > before}

    async def insert_import(
        self, job: models.ImportJob, rows: Sequence[StagedRow], created_by: str
    ) -> None:
        self._d.imports[job.import_id] = job
        self._d.rows[job.import_id] = list(rows)

    async def get_import(self, import_id: str) -> models.ImportJob | None:
        return self._d.imports.get(import_id)

    async def update_import(self, job: models.ImportJob) -> None:
        self._d.imports[job.import_id] = job

    async def earliest_import_with_hash(self, account_id: str, sha256: str) -> str | None:
        for job in self._d.imports.values():  # insertion order is creation order
            if job.account_id == account_id and job.source_sha256 == sha256:
                return job.import_id
        return None

    async def applied_import_with_hash(
        self, account_id: str, sha256: str
    ) -> models.ImportJob | None:
        for job in reversed(self._d.imports.values()):
            if (job.account_id, job.source_sha256) == (account_id, sha256) and job.applied_at:
                return job
        return None

    async def staged_rows(self, import_id: str) -> list[StagedRow]:
        return list(self._d.rows.get(import_id, []))

    async def lock_account(self, account_id: str) -> None:
        return None  # the store-wide lock already serialises everything

    async def current_trades(
        self, account_id: str, keys: Sequence[str]
    ) -> dict[str, models.ImportedTrade]:
        wanted = set(keys)
        found: dict[str, models.ImportedTrade] = {}
        for key, trade in self._d.trades:
            if trade.account_id == account_id and key in wanted:
                found[key] = trade
        return found

    async def claims(self, account_id: str, row_keys: Sequence[str]) -> dict[str, Claim]:
        held = self._d.claims
        return {key: held[account_id, key] for key in row_keys if (account_id, key) in held}

    async def claims_on(
        self, account_id: str, business_keys: Sequence[str]
    ) -> list[tuple[str, Claim]]:
        wanted = set(business_keys)
        return [
            (row_key, claim)
            for (account, row_key), claim in self._d.claims.items()
            if account == account_id and claim.business_key in wanted
        ]

    async def put_claims(self, account_id: str, claims: Mapping[str, Claim]) -> None:
        self._d.claims |= {(account_id, row_key): claim for row_key, claim in claims.items()}

    async def trades_by_number(
        self, account_id: str, numbers: Sequence[str]
    ) -> list[tuple[str, models.ImportedTrade]]:
        newest = {key: trade for key, trade in self._d.trades if trade.account_id == account_id}
        wanted = set(numbers)
        return [(key, trade) for key, trade in newest.items() if trade.broker_trade_id in wanted]

    async def insert_trades(self, trades: Sequence[tuple[str, models.ImportedTrade]]) -> None:
        self._d.trades.extend(trades)

    async def list_trades(self, account_id: str) -> list[models.ImportedTrade]:
        return [trade for _, trade in self._d.trades if trade.account_id == account_id]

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
