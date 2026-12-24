"""Journal notes: what a person writes about an account or one of its trades (V3-29.06).

A note is plain text and up to ten tags, attached to an account and optionally to a trade
(a fill or an imported trade), an order or an instrument.

- **Who.** People only. A note is read by anyone who holds the account in their token and
  changed or removed only by the person who wrote it. No service reads or writes notes, so
  a note cannot reach an AI model through this service; the text is never interpreted.
- **Versions.** Every change raises the version by one and needs the version it replaces
  (``If-Match``), so two edits cannot silently overwrite each other.
- **History.** What the note said after every change is kept (``journal_note_revisions``,
  append-only). A removed note is marked, not erased.
- **Audit trail.** Every change is also recorded in the workspace's audit trail (control
  service) before it is committed. If the audit trail cannot take the record, the change is
  refused: nothing changes unrecorded. The audit record carries a hash of the text, not the
  text.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.tokens import ServiceTokenClient

from aadhi_ledger.store import LedgerStore, NoteRecord, NoteRevision

__all__ = [
    "AuditTrail",
    "ControlAudit",
    "JournalService",
    "NoAudit",
    "UnavailableAudit",
    "audit_from_env",
    "etag",
]

SERVICE = "ledger"


def etag(note: models.JournalNote) -> str:
    return f'"{note.version}"'


class AuditTrail(Protocol):
    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        """Append to the tenant's audit trail. Raises ``DEPENDENCY_UNAVAILABLE`` if the
        record was not accepted."""


class ControlAudit:
    """The control service's audit trail, written with the ledger's own service token."""

    def __init__(self, tokens: ServiceTokenClient, client: httpx.AsyncClient) -> None:
        self._tokens = tokens
        self._client = client

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        token = await self._tokens.token_for(tenant_id)
        try:
            response = await self._client.post(
                "/internal/v1/audit/events",
                json=draft.to_wire(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": f"audit-{draft.correlation_id}",
                },
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The audit trail") from None
        if response.status_code not in (200, 201):
            raise ApiError.dependency_unavailable("The audit trail")

    async def close(self) -> None:
        await self._client.aclose()


class NoAudit:
    """Development without a control service: changes are kept only in the note history."""

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        return None


class UnavailableAudit:
    """Production without audit credentials: every change to a note is refused."""

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        raise ApiError.dependency_unavailable("The audit trail")


def audit_from_env() -> AuditTrail:
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is not None:
        url = os.environ["AADHI_CONTROL_URL"].strip()
        return ControlAudit(tokens, httpx.AsyncClient(base_url=url, timeout=3.0))
    if os.environ.get("AADHI_ENV", "development") == "production":
        return UnavailableAudit()
    return NoAudit()


def _clean_tags(tags: Sequence[Any] | None) -> list[str]:
    """Plain strings, each once, in the order given."""
    return list(dict.fromkeys(str(getattr(tag, "root", tag)) for tag in tags or []))


def _summary(note: models.JournalNote) -> dict[str, Any]:
    """What the audit trail keeps of a note: enough to prove what it said, not the text."""
    return {
        "account_id": note.account_id,
        "trade_id": note.trade_id,
        "order_id": note.order_id,
        "instrument_id": note.instrument_id,
        "tags": _clean_tags(note.tags),
        "text_sha256": sha256_hex({"text": note.text}),
        "text_length": len(note.text),
        "version": note.version,
    }


class JournalService:
    def __init__(
        self,
        store: LedgerStore,
        audit: AuditTrail,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._audit = audit
        self._clock = clock

    # -- who ----------------------------------------------------------------------------

    @staticmethod
    def _person(principal: Principal) -> None:
        if principal.actor_type != "USER":
            raise ApiError.forbidden("Journal notes are for people. No service reads or writes them.")  # fmt: skip

    def _may_see(self, principal: Principal, account_id: str, what: str = "Account") -> None:
        self._person(principal)
        if not principal.can_access_account(account_id):
            raise ApiError.not_found(what)

    @staticmethod
    def _version(if_match: str) -> int:
        value = if_match.strip().removeprefix("W/").strip('"')
        if not value.isascii() or not value.isdigit():
            raise ApiError.precondition_failed()
        return int(value)

    async def _record(
        self, tenant_id: str, principal: Principal, action: str,
        before: models.JournalNote | None, after: models.JournalNote | None,
    ) -> None:  # fmt: skip
        note = after or before
        assert note is not None
        version = after.version if after else note.version + 1
        await self._audit.record(
            tenant_id,
            models.AuditEventDraft.model_validate(
                {
                    "actor_id": principal.subject, "actor_type": "USER",
                    "action": f"ledger.journal_note.{action}", "resource_type": "journal_note",
                    "resource_id": note.note_id, "correlation_id": f"{note.note_id}-{version}",
                    "before": _summary(before) if before else None,
                    "after": _summary(after) if after else None,
                }
            ),
        )  # fmt: skip

    # -- reading ------------------------------------------------------------------------

    async def list_notes(
        self, principal: Principal, account_id: str, *, trade_id: str | None,
        order_id: str | None, instrument_id: str | None, tag: str | None,
        cursor: str | None, limit: int,
    ) -> models.JournalNotePage:  # fmt: skip
        self._may_see(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await tx.list_notes(
                account_id, trade_id=trade_id, order_id=order_id, instrument_id=instrument_id,
                tag=tag, before=cursor, limit=limit + 1,
            )  # fmt: skip
        page = records[:limit]
        return models.JournalNotePage(
            items=[r.note for r in page],
            next_cursor=page[-1].note.note_id if len(records) > limit else None,
        )

    async def _visible(self, tx: Any, principal: Principal, note_id: str) -> NoteRecord:
        self._person(principal)
        record: NoteRecord | None = await tx.get_note(note_id)
        if (
            record is None
            or record.deleted_at is not None
            or not principal.can_access_account(record.note.account_id)
        ):
            raise ApiError.not_found("Note")
        return record

    async def get_note(self, principal: Principal, note_id: str) -> models.JournalNote:
        async with self._store.transaction(principal.tenant_id) as tx:
            return (await self._visible(tx, principal, note_id)).note

    # -- writing ------------------------------------------------------------------------

    async def create(
        self, principal: Principal, draft: models.JournalNoteDraft, *, idempotency_key: str
    ) -> models.JournalNote:
        self._may_see(principal, draft.account_id)
        key = f"{principal.subject}:{idempotency_key}"
        request_hash = sha256_hex({"op": "createJournalNote", "request": draft.to_wire()})
        now = self._clock()
        async with self._store.transaction(principal.tenant_id) as tx:
            await tx.lock_account(draft.account_id)
            earlier = await tx.note_by_key(key)
            if earlier is not None:
                if earlier.request_hash != request_hash:
                    raise ApiError.idempotency_conflict()
                return earlier.note
            order_id, instrument_id = draft.order_id, draft.instrument_id
            account = await tx.get_account(draft.account_id)
            # Only an account announced as the user's own imported record is not simulated;
            # one the ledger knows nothing about yet is labelled, to be safe.
            simulated = account is None or account.kind != "IMPORTED"
            if draft.trade_id is not None:
                trade = await tx.get_trade(draft.account_id, draft.trade_id)
                if trade is None:
                    raise ApiError.validation("That trade is not in this account.")
                if order_id not in (None, trade.order_id) or instrument_id not in (None, trade.instrument_id):  # fmt: skip
                    raise ApiError.validation("The order or instrument is not the trade's.")
                order_id, instrument_id, simulated = trade.order_id, trade.instrument_id, trade.simulated  # fmt: skip
            note = models.JournalNote.model_validate(
                {
                    "note_id": new_id("journal_note"), "account_id": draft.account_id,
                    "trade_id": draft.trade_id, "order_id": order_id,
                    "instrument_id": instrument_id, "text": draft.text,
                    "tags": _clean_tags(draft.tags), "author_id": principal.subject,
                    "created_at": now, "updated_at": now, "version": 1, "simulated": simulated,
                }
            )  # fmt: skip
            await tx.put_note(NoteRecord(note=note, idempotency_key=key, request_hash=request_hash))
            await tx.add_note_revision(self._revision(note, "created", principal, now))
            # Last, so that a refusal by the audit trail undoes everything above.
            await self._record(principal.tenant_id, principal, "created", None, note)
        return note

    @staticmethod
    def _revision(
        note: models.JournalNote, action: str, principal: Principal, at: datetime
    ) -> NoteRevision:
        return NoteRevision(
            note_id=note.note_id, account_id=note.account_id, version=note.version,
            action=action, actor_id=principal.subject, at=at, text=note.text,
            tags=_clean_tags(note.tags),
        )  # fmt: skip

    async def _own(self, tx: Any, principal: Principal, note_id: str, if_match: str) -> NoteRecord:
        """The note, locked, if the caller wrote it and holds its current version."""
        wanted = self._version(if_match)
        seen = await self._visible(tx, principal, note_id)
        await tx.lock_account(seen.note.account_id)
        record = await self._visible(tx, principal, note_id)
        if record.note.author_id != principal.subject:
            raise ApiError.forbidden("Only the person who wrote a note can change or remove it.")
        if record.note.version != wanted:
            raise ApiError.precondition_failed()
        return record

    async def update(
        self, principal: Principal, note_id: str, change: models.JournalNoteChange, *,
        if_match: str,
    ) -> models.JournalNote:  # fmt: skip
        if change.text is None and change.tags is None:
            raise ApiError.validation("Send the new text, the new tags, or both.")
        now = self._clock()
        async with self._store.transaction(principal.tenant_id) as tx:
            record = await self._own(tx, principal, note_id, if_match)
            before = record.note
            after = models.JournalNote.model_validate(
                before.model_dump()
                | {
                    "text": change.text if change.text is not None else before.text,
                    "tags": _clean_tags(change.tags if change.tags is not None else before.tags),
                    "updated_at": now,
                    "version": before.version + 1,
                }
            )
            await tx.put_note(record.model_copy(update={"note": after}))
            await tx.add_note_revision(self._revision(after, "updated", principal, now))
            await self._record(principal.tenant_id, principal, "updated", before, after)
        return after

    async def delete(self, principal: Principal, note_id: str, *, if_match: str) -> None:
        now = self._clock()
        async with self._store.transaction(principal.tenant_id) as tx:
            record = await self._own(tx, principal, note_id, if_match)
            before = record.note
            last = before.model_copy(update={"updated_at": now, "version": before.version + 1})
            await tx.put_note(record.model_copy(update={"note": last, "deleted_at": now}))
            await tx.add_note_revision(self._revision(last, "deleted", principal, now))
            await self._record(principal.tenant_id, principal, "deleted", before, None)
