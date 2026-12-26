"""File imports: upload and preview, then confirm (Version 3.0 section 28.1).

An import is read-only analytics input. It never creates an order, and nothing here can
reach the order manager.

Upload parses the file, matches instruments and stores a preview: how many rows are new,
already imported, corrections of earlier rows, unrecognised, or invalid. Nothing counts yet.

Confirm records the trades and writes the events, in one transaction:

- a row whose business key is not yet recorded becomes a trade (``rows_new``);
- a row already recorded with the same content is left alone (``rows_duplicate``), which is
  why importing the same file twice changes nothing;
- a row already recorded with different content becomes a new trade that ``supersedes`` the
  earlier one (``rows_amended``). The earlier trade is kept; history is appended, not edited.

Unrecognised and invalid rows are never applied. They stay listed on the import, and
uploading the file again after the instrument list has grown picks up the unrecognised ones.

A file of a broker other than Zerodha comes with a mapping that says which column is which
(``anyfile.py``, ADR 0058). The mapping is kept with the import.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from aadhi_adapter_zerodha import FileRejected, Limits, TradebookFile, TradebookRow, read_tradebook
from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_ingress.anyfile import GENERIC, MappedFile, read_columns, read_mapped
from aadhi_ingress.resolver import InstrumentResolver, RowIdentity
from aadhi_ingress.store import ImportStore, StagedRow, Tx

__all__ = ["ImportService"]

PRODUCER = "ingress"
_MAX_ISSUES = 500
_INDIA = ZoneInfo("Asia/Kolkata")
_SAMPLE_ROWS = 5
_MAX_SYMBOLS = 200
Status = models.ImportStatus


def _issue(row: int, kind: str, message: str) -> models.ImportIssue:
    return models.ImportIssue.model_validate({"row": row, "kind": kind, "message": message})


def _sample(row: TradebookRow) -> models.ImportSampleRow:
    return models.ImportSampleRow(
        row=row.row,
        symbol=row.symbol,
        exchange=row.exchange,
        side=row.side,
        quantity=row.quantity,
        price=models.Money(amount=row.price, currency=row.currency),
        executed_at=row.executed_at,
    )


def _counts(**values: int) -> models.ImportCounts:
    base = dict.fromkeys(
        (
            "rows_total",
            "rows_new",
            "rows_duplicate",
            "rows_amended",
            "rows_unmapped",
            "rows_invalid",
        ),
        0,
    )
    return models.ImportCounts(**(base | values))


def _numbered(trade: StagedRow | models.ImportedTrade) -> tuple[str | None, ...]:
    """An exchange gives a trade number once a day, so with the instrument it names one trade."""
    day = trade.executed_at.astimezone(_INDIA).date().isoformat()
    return trade.instrument_id, day, trade.broker_trade_id


def _says_the_same(row: StagedRow, trade: models.ImportedTrade) -> bool:
    if (row.side, row.quantity, row.price) != (trade.side, trade.quantity, trade.price.amount):
        return False
    # A file without the time of day has nothing to correct in a trade that has it.
    undated = row.executed_at.astimezone(_INDIA).time() == time(0)
    return undated or row.executed_at == trade.executed_at


async def _classify(
    tx: Tx, account_id: str, rows: list[StagedRow]
) -> tuple[list[StagedRow], list[tuple[StagedRow, str]], int]:
    """Split mapped rows into new, corrections (with the trade each replaces) and repeats."""
    mapped = [r for r in rows if r.instrument_id is not None]
    current = await tx.current_trades(account_id, [r.business_key for r in mapped])
    # A trade another file wrote differently, or in the other format, is known by its number.
    unknown = [r for r in mapped if r.business_key not in current and r.broker_trade_id]
    known: dict[tuple[str | None, ...], tuple[str, models.ImportedTrade]] = {}
    if unknown:
        numbers = sorted({str(r.broker_trade_id) for r in unknown})
        for key, trade in await tx.trades_by_number(account_id, numbers):
            known[_numbered(trade)] = (key, trade)
    new: list[StagedRow] = []
    amended: list[tuple[StagedRow, str]] = []
    duplicates = 0
    for row in mapped:
        recorded = current.get(row.business_key)
        if recorded is None and row.broker_trade_id and (match := known.get(_numbered(row))):
            key, trade = match
            if _says_the_same(row, trade):
                duplicates += 1
            else:
                # Kept under the key it has, so that a trade has one history.
                amended.append((row.model_copy(update={"business_key": key}), trade.trade_id))
        elif recorded is None:
            new.append(row)
        elif recorded[1] == row.row_sha256:
            duplicates += 1
        else:
            amended.append((row, recorded[0]))
    return new, amended, duplicates


class ImportService:
    def __init__(
        self,
        store: ImportStore,
        resolver: InstrumentResolver,
        *,
        limits: Limits | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._resolver = resolver
        self._limits = limits or Limits()
        self._clock = clock

    @property
    def max_bytes(self) -> int:
        return self._limits.max_bytes

    @staticmethod
    def _authorise(principal: Principal, account_id: str) -> None:
        if not principal.can_access_account(account_id):
            raise ApiError.forbidden("You do not have access to this account.")

    # -- columns ----------------------------------------------------------------------

    async def columns(
        self, *, source: models.ImportSource, data: bytes
    ) -> models.ImportFileColumns:
        """What the columns of a file are called. Nothing is stored and nothing is looked up."""
        if source is not GENERIC:
            raise ApiError.validation("A Zerodha tradebook needs no choice of columns.")
        try:
            # A large file takes a while to read; other callers must not wait for it.
            return await asyncio.to_thread(read_columns, data, source, self._limits)
        except FileRejected as error:
            raise ApiError.validation(str(error)) from None

    # -- upload -----------------------------------------------------------------------

    async def create(
        self,
        principal: Principal,
        *,
        account_id: str,
        source: models.ImportSource,
        data: bytes,
        idempotency_key: str,
        authorization: str,
        mapping: models.ImportMapping | None = None,
    ) -> models.ImportJob:
        self._authorise(principal, account_id)
        if (source is GENERIC) != (mapping is not None):
            raise ApiError.validation(
                "A Zerodha tradebook needs no choice of columns."
                if mapping
                else "Say which column of this file is which."
            )
        if len(data) > self._limits.max_bytes:
            raise ApiError.validation(
                f"The file is larger than {self._limits.max_bytes // (1024 * 1024)} MB."
            )
        digest = hashlib.sha256(data).hexdigest()
        request = {
            "op": "createImport",
            "account_id": account_id,
            "source": source.value,
            "sha256": digest,
        }
        if mapping is not None:
            request["mapping"] = sha256_hex(mapping.to_wire())
        fingerprint = sha256_hex(request)
        async with self._store.transaction(principal.tenant_id) as tx:
            replay = await self._replay(tx, idempotency_key, fingerprint)
            if replay is not None:
                return replay

        book: TradebookFile | None
        rejection: str | None = None
        try:
            if mapping is None:
                book = read_tradebook(data, source, self._limits)
            else:
                book = await asyncio.to_thread(
                    read_mapped, data, source, mapping, self._limits, now=self._clock()
                )
        except FileRejected as error:
            book, rejection = None, str(error)

        staged: list[StagedRow] = []
        issues: list[models.ImportIssue] = []
        known: dict[RowIdentity, str] = {}
        if book is not None:
            identities: set[RowIdentity] = {(r.exchange, r.symbol, r.isin) for r in book.rows}
            # Asked outside the transaction: a slow lookup must not hold database locks.
            known = await self._resolver.resolve(identities, authorization=authorization)
            issues = list(book.issues)
            for row in book.rows:
                instrument_id = known.get((row.exchange, row.symbol, row.isin))
                if instrument_id is None:
                    issues.append(
                        _issue(
                            row.row,
                            "UNMAPPED_INSTRUMENT",
                            f"{row.exchange}:{row.symbol} is not in the instrument list yet.",
                        )
                    )
                staged.append(
                    StagedRow(
                        row=row.row,
                        business_key=row.business_key,
                        row_sha256=row.row_sha256,
                        label=f"{row.exchange}:{row.symbol}",
                        instrument_id=instrument_id,
                        side=row.side,
                        quantity=row.quantity,
                        price=row.price,
                        currency=row.currency,
                        executed_at=row.executed_at,
                        broker_trade_id=row.trade_id,
                        broker_order_id=row.order_id,
                    )
                )
            issues.sort(key=lambda i: i.row)

        async with self._store.transaction(principal.tenant_id) as tx:
            replay = await self._replay(tx, idempotency_key, fingerprint)
            if replay is not None:  # the same request arrived twice at once
                return replay
            earlier = await tx.earliest_import_with_hash(account_id, digest)
            added = await tx.applied_import_with_hash(account_id, digest)
            if added is not None and book is not None:
                self._same_format(added, mapping)
            if book is None:
                status = Status.REJECTED
                counts = _counts()
                issues = [_issue(0, "INVALID_VALUE", rejection or "The file could not be read.")]
            else:
                new, amended, duplicates = await _classify(tx, account_id, staged)
                kept = await self._kept(tx, account_id, book, staged)
                # First, so that a long list of other problems does not push them out.
                issues = sorted(kept, key=lambda i: i.row) + issues
                unmapped = sum(1 for r in staged if r.instrument_id is None)
                counts = _counts(
                    rows_total=book.rows_total, rows_new=len(new), rows_amended=len(amended),
                    rows_duplicate=duplicates, rows_unmapped=unmapped, rows_invalid=book.rows_invalid,
                    rows_kept=len(kept),
                )  # fmt: skip
                status = Status.NEEDS_MAPPING if unmapped else Status.PARSED
            job = models.ImportJob(
                import_id=new_id("import"),
                account_id=account_id,
                source=source,
                status=status,
                source_sha256=digest,
                source_confidence=models.SourceConfidence.USER_IMPORTED,
                duplicate_of=earlier,
                counts=counts,
                issues=issues[:_MAX_ISSUES],
                created_at=self._clock(),
                applied_at=None,
                mapping=mapping,
                sample=[_sample(row) for row in (book.rows if book else [])[:_SAMPLE_ROWS]],
                unmapped_symbols=sorted(
                    {r.symbol for r in (book.rows if book else [])
                     if known.get((r.exchange, r.symbol, r.isin)) is None}
                )[:_MAX_SYMBOLS],
            )  # fmt: skip
            await tx.insert_import(job, staged, principal.subject)
            await tx.idempotency_put(idempotency_key, fingerprint, job.import_id)
            return job

    @staticmethod
    def _same_format(added: models.ImportJob, mapping: models.ImportMapping | None) -> None:
        """Refuses a file already added as the other format: the keys of the two differ, and a
        trade without a number would be added a second time."""
        if (mapping is None) == (added.mapping is None):
            return
        was = (
            "a Zerodha tradebook" if added.mapping is None else f"a file of {added.mapping.broker}"
        )
        raise ApiError.conflict(f"This file was already added to this account as {was}.")

    @staticmethod
    async def _kept(
        tx: Tx, account_id: str, book: TradebookFile, staged: list[StagedRow]
    ) -> list[models.ImportIssue]:
        """Rows that were added before and that this reading leaves out. Their trades stay as
        they are, and the person is told so."""
        if not isinstance(book, MappedFile):
            return []
        left = dict(book.refused) | {
            r.business_key: r.row for r in staged if r.instrument_id is None
        }
        recorded = await tx.current_trades(account_id, list(left))
        return [
            _issue(
                left[key], "INVALID_VALUE",
                "This row was added before. It is left out now, so its trade stays in the account "
                "as it was added.",
            )
            for key in recorded
        ]  # fmt: skip

    @staticmethod
    async def _replay(tx: Tx, key: str, fingerprint: str) -> models.ImportJob | None:
        """The stored result if this idempotency key was used before for the same request."""
        used = await tx.idempotency_get(key)
        if used is None:
            return None
        if used[0] != fingerprint:
            raise ApiError.idempotency_conflict()
        return await tx.get_import(used[1])

    # -- read -------------------------------------------------------------------------

    async def get(self, principal: Principal, import_id: str) -> models.ImportJob:
        async with self._store.transaction(principal.tenant_id) as tx:
            job = await tx.get_import(import_id)
        if job is None or not principal.can_access_account(job.account_id):
            raise ApiError.not_found("Import")
        return job

    # -- confirm ----------------------------------------------------------------------

    async def confirm(
        self, principal: Principal, import_id: str, *, idempotency_key: str
    ) -> models.ImportJob:
        fingerprint = sha256_hex({"op": "confirmImport", "import_id": import_id})
        async with self._store.transaction(principal.tenant_id) as tx:
            used = await tx.idempotency_get(idempotency_key)
            if used is not None and used[0] != fingerprint:
                raise ApiError.idempotency_conflict()
            job = await tx.get_import(import_id)
            if job is None or not principal.can_access_account(job.account_id):
                raise ApiError.not_found("Import")
            if job.status is Status.APPLIED:
                return job  # confirming twice changes nothing
            if job.status is Status.REJECTED:
                raise ApiError.conflict("This file was rejected and cannot be confirmed.")
            await tx.lock_account(job.account_id)
            added = await tx.applied_import_with_hash(job.account_id, job.source_sha256)
            if added is not None:
                self._same_format(added, job.mapping)
            rows = await tx.staged_rows(import_id)
            # Decided again now, under the lock: another import may have been confirmed
            # since the preview was made.
            new, amended, duplicates = await _classify(tx, job.account_id, rows)
            now = self._clock()
            trades = [(row.business_key, self._trade(job, row, None)) for row in new]
            trades += [(row.business_key, self._trade(job, row, old)) for row, old in amended]
            trades.sort(key=lambda pair: pair[1].source_row)
            applied = job.model_copy(
                update={
                    "status": Status.APPLIED,
                    "applied_at": now,
                    "counts": job.counts.model_copy(
                        update={
                            "rows_new": len(new),
                            "rows_amended": len(amended),
                            "rows_duplicate": duplicates,
                        }
                    ),
                }
            )
            await tx.insert_trades(trades)
            await tx.update_import(applied)
            first = await tx.reserve_sequences(job.account_id, len(trades) + 1)

            def event(
                topic: topics.Topic, payload: ContractModel, sequence: int
            ) -> models.EventEnvelope:
                return new_event(
                    topic,
                    payload,
                    producer=PRODUCER,
                    tenant_id=principal.tenant_id,
                    correlation_id=import_id,
                    sequence=sequence,
                    event_time=now,
                    simulated=False,  # a record of real past trades, not a simulation result
                )

            events = [
                event(topics.IMPORT_TRADE_V1, trade, first + n)
                for n, (_, trade) in enumerate(trades)
            ]
            events.append(event(topics.IMPORT_APPLIED_V1, applied, first + len(trades)))
            await tx.add_events(events)
            if used is None:
                await tx.idempotency_put(idempotency_key, fingerprint, import_id)
            return applied

    @staticmethod
    def _trade(
        job: models.ImportJob, row: StagedRow, supersedes: str | None
    ) -> models.ImportedTrade:
        assert row.instrument_id is not None
        return models.ImportedTrade(
            trade_id=new_id("trade"),
            account_id=job.account_id,
            import_id=job.import_id,
            source_row=row.row,
            row_sha256=row.row_sha256,
            broker_trade_id=row.broker_trade_id,
            broker_order_id=row.broker_order_id,
            instrument_id=row.instrument_id,
            side=row.side,
            quantity=row.quantity,
            price=models.Money(amount=row.price, currency=row.currency),
            executed_at=row.executed_at,
            source_confidence=models.SourceConfidence.USER_IMPORTED,
            supersedes=supersedes,
        )
