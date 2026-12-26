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
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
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
from aadhi_ingress.store import AnnouncedFile, Claim, ImportStore, StagedRow, TradeName, Tx

__all__ = ["ImportService"]

PRODUCER = "ingress"
_MAX_ISSUES = 500
_INDIA = ZoneInfo("Asia/Kolkata")
_SAMPLE_ROWS = 5
_MAX_SYMBOLS = 200
UPLOAD_SESSION = timedelta(minutes=15)
UPLOAD_ENDED = "This upload has ended or was used. Choose the file again."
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


def _named(trade: StagedRow | models.ImportedTrade) -> TradeName:
    """An exchange gives a trade number once a day, so with the instrument it names one trade."""
    day = trade.executed_at.astimezone(_INDIA).date().isoformat()
    return TradeName(str(trade.instrument_id), day, trade.broker_trade_id)


def _may_be_one(a: TradeName, b: TradeName) -> bool:
    """Whether two names can be those of one trade. One of them may lack the number."""
    if (a.instrument_id, a.day) != (b.instrument_id, b.day):
        return False
    return a.number is None or b.number is None or a.number == b.number


def _says_the_same(row: StagedRow, trade: models.ImportedTrade) -> bool:
    if (row.side, row.quantity, row.price) != (trade.side, trade.quantity, trade.price.amount):
        return False
    # A file without the time of day has nothing to correct in a trade that has it.
    undated = row.executed_at.astimezone(_INDIA).time() == time(0)
    return undated or row.executed_at == trade.executed_at


@dataclass(slots=True)
class _Changes:
    """What the mapped rows of a file change in an account."""

    new: list[StagedRow] = field(default_factory=list)
    amended: list[tuple[StagedRow, str]] = field(default_factory=list)
    """A correction with the trade it replaces, under the business key of that trade."""
    duplicates: int = 0
    clashes: list[StagedRow] = field(default_factory=list)
    """Rows with a trade of their own whose number now names another trade that is there."""
    taken: list[tuple[StagedRow, TradeName]] = field(default_factory=list)
    """Corrections that make another trade of one that a row of another file stands for too,
    with the name it had."""
    claims: dict[str, Claim] = field(default_factory=dict)
    """The trade that each row stands for, by the key of the row."""

    def issues(self) -> list[models.ImportIssue]:
        """What the person has to look at, by row."""
        return [
            _issue(
                row.row, "INVALID_VALUE",
                f"Trade number {row.broker_trade_id} is in the account already, from another "
                "file. An earlier reading of this row made another trade of it. That one stays "
                "as it was added, so check it.",
            )
            for row in self.clashes
        ] + [
            _issue(
                row.row, "INVALID_VALUE",
                f"A row of another file was taken for the same trade (number {was.number or 'not given'}, "
                f"{was.day}). This correction makes a different trade of it. Add the other file "
                "again afterwards, so that its trade is not missing.",
            )
            for row, was in self.taken
        ]  # fmt: skip


async def _classify(tx: Tx, account_id: str, rows: list[StagedRow]) -> _Changes:
    """Split mapped rows into new, corrections, repeats and clashes."""
    mapped = [r for r in rows if r.instrument_id is not None]
    claims = await tx.claims(account_id, [r.business_key for r in mapped])
    held = {
        r.business_key: claims[r.business_key].business_key
        if r.business_key in claims
        else r.business_key
        for r in mapped
    }
    current = await tx.current_trades(account_id, list(held.values()))

    def left_behind(row: StagedRow) -> bool:
        """The trade was this row's, and a correction from another file made another of it."""
        claim, trade = claims.get(row.business_key), current.get(held[row.business_key])
        if claim is None or trade is None:
            return False
        now = _named(trade)
        return not _may_be_one(claim.name, now) and not _may_be_one(_named(row), now)

    alone = {r.business_key for r in mapped if left_behind(r)}
    # A trade another file wrote differently, or in the other format, is known by its number.
    # The trades of this file's own rows are not looked for: their numbers may be changing.
    own = {key for row_key, key in held.items() if row_key not in alone}
    known: dict[TradeName, list[tuple[str, models.ImportedTrade]]] = {}
    numbers = sorted({r.broker_trade_id for r in mapped if r.broker_trade_id})
    for key, trade in await tx.trades_by_number(account_id, numbers):
        if key not in own:
            known.setdefault(_named(trade), []).append((key, trade))
    changes = _Changes()
    matched: dict[str, TradeName] = {}
    moved: dict[str, tuple[StagedRow, TradeName]] = {}
    for row in mapped:
        name, key = _named(row), held[row.business_key]
        recorded = None if row.business_key in alone else current.get(key)
        others = known.get(name, []) if row.broker_trade_id else []
        if recorded is None and others:
            # Each trade is found by one row only.
            key, trade = min(others, key=lambda found: not _says_the_same(row, found[1]))
            others.remove((key, trade))
            matched[key] = _named(trade)
            if _says_the_same(row, trade):
                changes.duplicates += 1
            else:
                # Kept under the key it has, so that a trade has one history.
                changes.amended.append((row.model_copy(update={"business_key": key}), trade.trade_id))  # fmt: skip
        elif recorded is None:
            if row.business_key in alone:
                key = f"{row.business_key}|{new_id('trade')}"  # its own key may be in use
            changes.new.append(row.model_copy(update={"business_key": key}))
        elif recorded.row_sha256 == row.row_sha256:
            changes.duplicates += 1
        elif others and name != _named(recorded):
            changes.clashes.append(row)
            continue
        else:
            if not _may_be_one(name, _named(recorded)):
                moved[key] = (row, _named(recorded))
            changes.amended.append((row.model_copy(update={"business_key": key}), recorded.trade_id))  # fmt: skip
        changes.claims[row.business_key] = Claim(key, name)

    on_trade: dict[str, list[tuple[str, Claim]]] = {}
    for row_key, claim in await tx.claims_on(account_id, [*matched, *moved]):
        on_trade.setdefault(claim.business_key, []).append((row_key, claim))
    for key, was in matched.items():
        if key not in on_trade:  # added by a release that did not keep this
            changes.claims.setdefault(key, Claim(key, was))
    for key, (row, was) in moved.items():
        if any(
            row_key not in held and _may_be_one(claim.name, was)
            for row_key, claim in on_trade.get(key, [])
        ):
            changes.taken.append((row, was))
    return changes


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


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

    # -- upload session ---------------------------------------------------------------

    async def announce(
        self, principal: Principal, body: models.UploadAnnouncement
    ) -> models.UploadSession:
        """A token for one upload of one file. It adds a check and gives no access."""
        self._authorise(principal, body.account_id)
        if body.file_bytes > self._limits.max_bytes:
            raise ApiError.validation(
                f"The file is larger than {self._limits.max_bytes // (1024 * 1024)} MB."
            )
        token = secrets.token_urlsafe(32)
        now = self._clock()
        session = AnnouncedFile(
            account_id=body.account_id,
            source=body.source.value,
            sha256=body.file_sha256,
            size=body.file_bytes,
            created_by=principal.subject,
            expires_at=now + UPLOAD_SESSION,
        )
        async with self._store.transaction(principal.tenant_id) as tx:
            await tx.drop_upload_sessions(before=now)
            await tx.put_upload_session(_token_hash(token), session)
        return models.UploadSession(upload_token=token, expires_at=session.expires_at)

    def _check_announced(
        self,
        file: AnnouncedFile | None,
        principal: Principal,
        account_id: str,
        source: models.ImportSource,
        sha256: str,
        size: int,
    ) -> None:
        """Refuses a file that is not the one announced. The token is used up only when the
        import is stored, so an upload that was refused can be sent again."""
        if file is None or file.expires_at <= self._clock():
            raise ApiError.conflict(UPLOAD_ENDED)
        if (file.created_by, file.account_id, file.source) != (
            principal.subject,
            account_id,
            source.value,
        ):
            raise ApiError.forbidden("This upload was announced for something else.")
        if (file.size, file.sha256) != (size, sha256):
            raise ApiError.validation(
                "The file did not arrive as it was sent. Nothing was read from it. Send it again."
            )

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
        upload_token: str | None = None,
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
        token_hash = None if upload_token is None else _token_hash(upload_token)
        async with self._store.transaction(principal.tenant_id) as tx:
            # Read before the replay: a token that is gone because the same request was just
            # stored is then answered with that import.
            announced = None if token_hash is None else await tx.upload_session(token_hash)
            replay = await self._replay(tx, idempotency_key, fingerprint)
            if replay is not None:
                return replay
        if token_hash is not None:
            self._check_announced(announced, principal, account_id, source, digest, len(data))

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
            unused = token_hash is None or await tx.use_upload_session(token_hash)
            replay = await self._replay(tx, idempotency_key, fingerprint)
            if replay is not None:  # the same request arrived twice at once
                return replay
            if not unused:
                raise ApiError.conflict(UPLOAD_ENDED)
            earlier = await tx.earliest_import_with_hash(account_id, digest)
            added = await tx.applied_import_with_hash(account_id, digest)
            if added is not None and book is not None:
                self._same_format(added, mapping)
            if book is None:
                status = Status.REJECTED
                counts = _counts()
                issues = [_issue(0, "INVALID_VALUE", rejection or "The file could not be read.")]
            else:
                changes = await _classify(tx, account_id, staged)
                kept = await self._kept(tx, account_id, book, staged)
                # First, so that a long list of other problems does not push them out.
                issues = sorted([*kept, *changes.issues()], key=lambda i: i.row) + issues
                unmapped = sum(1 for r in staged if r.instrument_id is None)
                counts = _counts(
                    rows_total=book.rows_total, rows_new=len(changes.new),
                    rows_amended=len(changes.amended), rows_duplicate=changes.duplicates, rows_unmapped=unmapped, rows_invalid=book.rows_invalid,
                    rows_kept=len(kept) + len(changes.clashes),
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
        left = {r.business_key: r.row for r in staged if r.instrument_id is None}
        if isinstance(book, MappedFile):
            left |= book.refused
        claims = await tx.claims(account_id, list(left))
        held = {key: claims[key].business_key if key in claims else key for key in left}
        recorded = await tx.current_trades(account_id, list(held.values()))
        return [
            _issue(
                left[row_key], "INVALID_VALUE",
                "This row was added before. It is left out now, so its trade stays in the account "
                "as it was added.",
            )
            for row_key, key in held.items() if key in recorded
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
            changes = await _classify(tx, job.account_id, rows)
            await tx.put_claims(job.account_id, changes.claims)
            # What arose since the preview is added to what it said.
            said = {(i.row, i.message) for i in job.issues or []}
            arisen = [i for i in changes.issues() if (i.row, i.message) not in said]
            clashed = {row.row for row in changes.clashes} & {i.row for i in arisen}
            now = self._clock()
            trades = [(row.business_key, self._trade(job, row, None)) for row in changes.new]
            trades += [
                (row.business_key, self._trade(job, row, old)) for row, old in changes.amended
            ]
            trades.sort(key=lambda pair: pair[1].source_row)
            applied = job.model_copy(
                update={
                    "status": Status.APPLIED,
                    "applied_at": now,
                    "counts": job.counts.model_copy(
                        update={
                            "rows_new": len(changes.new),
                            "rows_amended": len(changes.amended),
                            "rows_duplicate": changes.duplicates,
                            "rows_kept": (job.counts.rows_kept or 0) + len(clashed),
                        }
                    ),
                    "issues": [*arisen, *(job.issues or [])][:_MAX_ISSUES],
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
