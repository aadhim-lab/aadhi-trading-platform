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
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from aadhi_adapter_zerodha import FileRejected, Limits, TradebookFile, read_tradebook
from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_ingress.resolver import InstrumentResolver, RowIdentity
from aadhi_ingress.store import ImportStore, StagedRow, Tx

__all__ = ["ImportService"]

PRODUCER = "ingress"
_ZERODHA = (models.ImportSource.ZERODHA_TRADEBOOK_CSV, models.ImportSource.ZERODHA_TRADEBOOK_XLSX)
_MAX_ISSUES = 500
Status = models.ImportStatus


def _issue(row: int, kind: str, message: str) -> models.ImportIssue:
    return models.ImportIssue.model_validate({"row": row, "kind": kind, "message": message})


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


async def _classify(
    tx: Tx, account_id: str, rows: list[StagedRow]
) -> tuple[list[StagedRow], list[tuple[StagedRow, str]], int]:
    """Split mapped rows into new, corrections (with the trade each replaces) and repeats."""
    mapped = [r for r in rows if r.instrument_id is not None]
    current = await tx.current_trades(account_id, [r.business_key for r in mapped])
    new: list[StagedRow] = []
    amended: list[tuple[StagedRow, str]] = []
    duplicates = 0
    for row in mapped:
        recorded = current.get(row.business_key)
        if recorded is None:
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
    ) -> models.ImportJob:
        self._authorise(principal, account_id)
        if source not in _ZERODHA:
            raise ApiError.unsupported(f"{source.value} imports are not available yet.")
        if len(data) > self._limits.max_bytes:
            raise ApiError.validation(
                f"The file is larger than {self._limits.max_bytes // (1024 * 1024)} MB."
            )
        digest = hashlib.sha256(data).hexdigest()
        fingerprint = sha256_hex(
            {
                "op": "createImport",
                "account_id": account_id,
                "source": source.value,
                "sha256": digest,
            }
        )
        async with self._store.transaction(principal.tenant_id) as tx:
            replay = await self._replay(tx, idempotency_key, fingerprint)
            if replay is not None:
                return replay

        book: TradebookFile | None
        rejection: str | None = None
        try:
            book = read_tradebook(data, source, self._limits)
        except FileRejected as error:
            book, rejection = None, str(error)

        staged: list[StagedRow] = []
        issues: list[models.ImportIssue] = []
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
            if book is None:
                status = Status.REJECTED
                counts = _counts()
                issues = [_issue(0, "INVALID_VALUE", rejection or "The file could not be read.")]
            else:
                new, amended, duplicates = await _classify(tx, account_id, staged)
                unmapped = sum(1 for r in staged if r.instrument_id is None)
                counts = _counts(
                    rows_total=book.rows_total, rows_new=len(new), rows_amended=len(amended),
                    rows_duplicate=duplicates, rows_unmapped=unmapped, rows_invalid=book.rows_invalid,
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
            )
            await tx.insert_import(job, staged, principal.subject)
            await tx.idempotency_put(idempotency_key, fingerprint, job.import_id)
            return job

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
