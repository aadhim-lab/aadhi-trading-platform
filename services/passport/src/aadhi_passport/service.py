"""The Passport service: sign and append events, read Passports, export and verify.

The order of an append is the rule the platform depends on: check, sign, store, then
answer. A caller that has no signed event in its hand must not release anything.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_passport import access, chain, exports, projection, rules
from aadhi_passport.audit import AuditTrail, NoAudit
from aadhi_passport.keys import KeyRing
from aadhi_passport.signer import Signer
from aadhi_passport.store import (
    BuildEvent,
    IdempotencyMismatch,
    PassportStore,
    StoredExport,
    StoreUnavailable,
)
from aadhi_passport.verifier import verify_text

__all__ = ["PRODUCER", "PassportService"]

PRODUCER: Final = "passport"
TOPIC: Final = "passport.event/v1"
MODEL_CHANGE_TOPIC: Final = "passport.model_change/v1"
STRATEGY_VERSION_TOPIC: Final = "passport.strategy_version/v1"
EXPORT_TTL: Final = timedelta(hours=24)
_OVERSIGHT: Final = frozenset(
    {models.Role.RISK_OFFICER, models.Role.COMPLIANCE_OFFICER, models.Role.TENANT_ADMIN}
)
_FORMAT_ORDER: Final[tuple[str, ...]] = ("JSON_MANIFEST", "PDF", "CSV")

log = logging.getLogger("aadhi.passport")
Event = dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PassportService:
    def __init__(
        self,
        store: PassportStore,
        signer: Signer | None,
        keys: KeyRing,
        *,
        clock: Callable[[], datetime] = _utc_now,
        brand: Mapping[str, Any] | None = None,
        audit: AuditTrail | None = None,
    ) -> None:
        self._store = store
        self._audit = audit or NoAudit()
        self._signer = signer
        self._keys = keys
        self._clock = clock
        self._brand = dict(brand or {})

    # -- shared pieces ---------------------------------------------------------------

    @property
    def can_sign(self) -> bool:
        return self._signer is not None

    def _require_signer(self) -> Signer:
        if self._signer is None:
            raise ApiError.dependency_unavailable("The Passport signing key")
        return self._signer

    async def _chain(self, principal: Principal, decision_id: str) -> list[Event]:
        try:
            events = await self._store.events(principal.tenant_id, decision_id)
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        if not events:
            # Also the answer for another tenant's decision: its existence is not revealed.
            raise ApiError.not_found("Decision")
        if rules.is_other_record(events):
            # The record of a model change or a strategy version is not a decision: it is read with its own
            # operation, and here it does not exist.
            raise ApiError.not_found("Decision")
        account = projection.account_of(events)
        allowed = (
            principal.actor_type == "SERVICE"
            or principal.has_any_role(_OVERSIGHT)
            or principal.can_access_account(account)
        )
        if not allowed:
            raise ApiError.forbidden("This decision belongs to an account you cannot see.")
        return events

    # -- append ----------------------------------------------------------------------

    async def append(
        self, principal: Principal, body: models.PassportEventAppend, idempotency_key: str
    ) -> Event:
        return (await self._append(principal, body, [body], idempotency_key))[0]

    async def append_batch(
        self, principal: Principal, body: models.PassportEventBatchAppend, idempotency_key: str
    ) -> dict[str, Any]:
        """Several events of one decision: all are signed and stored, or none."""
        if len({event.decision_id for event in body.events}) != 1:
            raise ApiError.validation("The events of one request belong to one decision.")
        events = await self._append(principal, body, body.events, idempotency_key)
        return {"events": events, "simulated": True}

    async def _append(
        self,
        principal: Principal,
        request: models.PassportEventAppend | models.PassportEventBatchAppend,
        bodies: Sequence[models.PassportEventAppend],
        idempotency_key: str,
    ) -> list[Event]:
        if not access.services_of(principal):
            raise ApiError.forbidden("Only a platform service may record Passport events.")
        signer = self._require_signer()
        try:
            request_hash = sha256_hex(request.model_dump(mode="json"))
            builds = [self._builder(principal, signer, body) for body in bodies]
        except (TypeError, ValueError) as exc:
            raise ApiError.validation(
                f"The payload cannot be signed: {exc}. Send amounts as decimal strings."
            ) from None
        try:
            return await self._store.append_all(
                principal.tenant_id,
                bodies[0].decision_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                builds=builds,
            )
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        except StoreUnavailable:
            # Fail closed: nothing was stored, so nothing was signed as far as anyone can tell.
            raise ApiError.dependency_unavailable("The Passport store") from None

    def _builder(
        self, principal: Principal, signer: Signer, body: models.PassportEventAppend
    ) -> BuildEvent:
        payload = dict(body.payload)
        hashed_payload = chain.payload_hash(payload)

        def build(existing: Sequence[Event]) -> tuple[Event, dict[str, Any]]:
            now = self._clock()
            if rules.is_other_record(existing):
                raise ApiError.conflict(
                    "A trading decision never shares a chain with the record of something else."
                )
            access.check_writer(
                principal, body.event_type, payload, body.supersedes_sequence, existing
            )
            rules.check_append(
                tenant_id=principal.tenant_id,
                decision_id=body.decision_id,
                event_type=body.event_type,
                payload=payload,
                supersedes_sequence=body.supersedes_sequence,
                event_time=body.event_time,
                now=now,
                chain=existing,
            )
            event = signer.sign_event(
                {
                    "decision_id": body.decision_id,
                    "tenant_id": principal.tenant_id,
                    "sequence": len(existing),
                    "event_type": body.event_type.value,
                    "event_time": chain.wire_time(body.event_time),
                    "knowledge_time": chain.wire_time(now),
                    "payload": payload,
                    "payload_hash": hashed_payload,
                    "previous_hash": existing[-1]["event_hash"] if existing else None,
                    "supersedes_sequence": body.supersedes_sequence,
                    "schema_version": chain.EVENT_SCHEMA_VERSION,
                    "simulated": True,
                }
            )
            model = models.PassportEvent.model_validate(event)
            if model.to_wire() != event:
                # The bus copy must be byte-for-byte what was signed.
                raise RuntimeError("the signed event does not survive a round trip")
            envelope = new_event(
                TOPIC,
                model,
                producer=PRODUCER,
                correlation_id=body.decision_id,
                sequence=model.sequence,
                tenant_id=principal.tenant_id,
                event_time=now,
                simulated=True,
            )
            return event, envelope.to_wire()

        return build

    # -- model changes ---------------------------------------------------------------

    async def append_model_change(
        self, principal: Principal, body: models.ModelChangeRecordAppend, idempotency_key: str
    ) -> Event:
        """Sign one step of a governed model change into its own record. The research
        service is the only writer; the steps and their order are checked in ``rules``."""
        if "research" not in access.services_of(principal):
            raise ApiError.forbidden("Only the research service records a model change.")
        signer = self._require_signer()
        payload = body.payload.model_dump(mode="json")
        request_hash = sha256_hex(body.model_dump(mode="json"))

        def build(existing: Sequence[Event]) -> tuple[Event, dict[str, Any]]:
            now = self._clock()
            rules.check_model_change(
                payload=payload, event_time=body.event_time, now=now, chain=existing
            )
            event = signer.sign_event(
                {
                    "decision_id": body.record_id,
                    "tenant_id": principal.tenant_id,
                    "sequence": len(existing),
                    "event_type": rules.MODEL_CHANGE,
                    "event_time": chain.wire_time(body.event_time),
                    "knowledge_time": chain.wire_time(now),
                    "payload": payload,
                    "payload_hash": chain.payload_hash(payload),
                    "previous_hash": existing[-1]["event_hash"] if existing else None,
                    "supersedes_sequence": None,
                    "schema_version": chain.EVENT_SCHEMA_VERSION,
                    "simulated": True,
                }
            )
            model = models.ModelChangeRecordEvent.model_validate(event)
            if model.to_wire() != event:
                raise RuntimeError("the signed step does not survive a round trip")
            envelope = new_event(
                MODEL_CHANGE_TOPIC,
                model,
                producer=PRODUCER,
                correlation_id=body.record_id,
                sequence=model.sequence,
                tenant_id=principal.tenant_id,
                event_time=now,
                simulated=True,
            )
            return event, envelope.to_wire()

        try:
            events = await self._store.append_all(
                principal.tenant_id,
                body.record_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                builds=[build],
            )
            return events[0]
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None

    # -- strategy versions -----------------------------------------------------------

    async def sign_strategy_version(
        self, principal: Principal, body: models.StrategyVersionStatement
    ) -> Event:
        """The signed record of a strategy version, made now if it has none.

        A version has one record for ever. Whoever asks with other content than what was
        signed is told so, and the record stays as it is."""
        if "research" not in access.services_of(principal):
            raise ApiError.forbidden("Only the research service has strategy versions signed.")
        if body.simulated is not True:
            raise ApiError.live_trading_disabled("A strategy version must be marked simulated.")
        signer = self._require_signer()
        payload = body.model_dump(mode="json")
        version_id = body.strategy_version_id

        def build(existing: Sequence[Event]) -> tuple[Event, dict[str, Any]]:
            if existing:
                raise ApiError.conflict("This ID belongs to another signed record.")
            now = self._clock()
            event = signer.sign_event(
                {
                    "decision_id": version_id,
                    "tenant_id": principal.tenant_id,
                    "sequence": 0,
                    "event_type": rules.STRATEGY_VERSION,
                    "event_time": chain.wire_time(now),
                    "knowledge_time": chain.wire_time(now),
                    "payload": payload,
                    "payload_hash": chain.payload_hash(payload),
                    "previous_hash": None,
                    "supersedes_sequence": None,
                    "schema_version": chain.EVENT_SCHEMA_VERSION,
                    "simulated": True,
                }
            )
            model = models.StrategyVersionRecord.model_validate(event)
            if model.to_wire() != event:
                raise RuntimeError("the signed record does not survive a round trip")
            envelope = new_event(
                STRATEGY_VERSION_TOPIC,
                model,
                producer=PRODUCER,
                correlation_id=version_id,
                sequence=0,
                tenant_id=principal.tenant_id,
                event_time=now,
                simulated=True,
            )
            return event, envelope.to_wire()

        try:
            events = await self._store.append_all(
                principal.tenant_id,
                version_id,
                # Not the caller's key: one version is one request, however often it is asked.
                idempotency_key=f"strategy-version:{version_id}",
                request_hash=sha256_hex(payload),
                builds=[build],
            )
            return events[0]
        except IdempotencyMismatch:
            raise ApiError.conflict(
                "This strategy version was signed with other content."
            ) from None
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None

    async def model_change_record(self, principal: Principal, record_id: str) -> dict[str, Any]:
        try:
            events = await self._store.events(principal.tenant_id, record_id)
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        if not rules.is_model_change(events):
            # Also the answer for another tenant's record and for a trading decision.
            raise ApiError.not_found("Model change record")
        if not (principal.actor_type == "SERVICE" or principal.has_any_role(_OVERSIGHT)):
            raise ApiError.forbidden("This record is for risk and compliance oversight.")
        return {
            "record_id": record_id,
            "events": [dict(event) for event in events],
            # Nothing follows a rejection or a rollback.
            "complete": events[-1]["payload"]["action"] in ("REJECTED", "ROLLED_BACK"),
            "simulated": True,
        }

    # -- read ------------------------------------------------------------------------

    async def passport(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        return projection.build_passport(await self._chain(principal, decision_id))

    async def timeline(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        return projection.build_timeline(decision_id, await self._chain(principal, decision_id))

    def keys(self) -> dict[str, Any]:
        return self._keys.to_wire()

    def verify(self, text: bytes) -> dict[str, Any]:
        """Check a manifest as received. Raises ``ValueError`` when it is not JSON."""
        return verify_text(text, self._keys)

    # -- export ----------------------------------------------------------------------

    def _export_view(self, export: StoredExport) -> dict[str, Any]:
        record = dict(export.record)
        expires = record.get("expires_at")
        if record["status"] == "READY" and expires and rules.parse_time(expires) <= self._clock():
            record["status"] = "EXPIRED"
            record["download_urls"] = {}
        return record

    async def create_export(
        self,
        principal: Principal,
        decision_id: str,
        formats: Sequence[models.PassportExportFormat],
        idempotency_key: str,
    ) -> dict[str, Any]:
        wanted = [name for name in _FORMAT_ORDER if name in {f.value for f in formats}]
        request_hash = sha256_hex({"decision_id": decision_id, "formats": wanted})
        events = await self._chain(principal, decision_id)
        try:
            existing = await self._store.find_export(
                principal.tenant_id, idempotency_key=idempotency_key, request_hash=request_hash
            )
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        if existing is not None:
            return self._export_view(existing)

        signer = self._require_signer()
        usable = getattr(self._store, "signing_key_usable", None)
        try:
            if usable is not None and not await usable(signer.key_id):
                # The key history has ended this key; a manifest signed now would not verify.
                raise ApiError.dependency_unavailable("The Passport signing key")
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        now = self._clock()
        manifest = signer.sign_manifest(decision_id, events, now)
        notice = projection.sharing_notice(events)
        export_id = new_id("export")
        files: dict[str, bytes] = {}
        failure: str | None = None
        try:
            # The manifest is always made: the other formats are copies of it.
            files["JSON_MANIFEST"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            if "CSV" in wanted:
                files["CSV"] = exports.render_csv(events, notice)
            if "PDF" in wanted:
                files["PDF"] = exports.render_pdf(
                    projection.build_passport(events),
                    manifest,
                    product_name=str(self._brand.get("product_name") or ""),
                    legal_notice=str(self._brand.get("legal_notice") or ""),
                    sharing_notice=notice,
                )
        except Exception:
            # A rendering fault fails this export only. It touches no event and blocks nothing.
            log.exception("passport export rendering failed")
            failure = "The export could not be rendered."
        served = {name: files[name] for name in wanted if name in files} if not failure else {}
        record: dict[str, Any] = {
            "export_id": export_id,
            "decision_id": decision_id,
            "status": "FAILED" if failure else "READY",
            "download_urls": {name: f"/v1/exports/{export_id}/files/{name}" for name in served},
            "expires_at": None if failure else chain.wire_time(now + EXPORT_TTL),
            "created_at": chain.wire_time(now),
            "created_by": principal.subject,
            "failure_reason": failure,
            # Every file of this export holds the record's figures, whatever its format.
            "sharing_notice": notice,
        }
        export = StoredExport(
            tenant_id=principal.tenant_id,
            record=record,
            files=served,
            media_types={name: exports.MEDIA_TYPES[name] for name in served},
        )
        if failure is None:
            # Before the export exists for anyone. If storing it then fails, the trail names
            # an export that nobody got; never the other way round.
            await self._audited(
                principal, "created", record,
                {"formats": wanted, "head_hash": manifest["head_hash"], "expires_at": record["expires_at"]},
            )  # fmt: skip
        try:
            saved = await self._store.save_export(
                export, idempotency_key=idempotency_key, request_hash=request_hash
            )
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        log.info(
            "passport export created",
            extra={
                "fields": {
                    "export_id": export_id,
                    "decision_id": decision_id,
                    "formats": wanted,
                    "status": record["status"],
                    "head_hash": manifest["head_hash"],
                }
            },
        )
        # Two requests with one key can arrive together; both get the export that was kept.
        return self._export_view(saved)

    async def _audited(
        self, principal: Principal, action: str, record: Mapping[str, Any], facts: dict[str, Any]
    ) -> None:
        """Write who took what to the workspace's audit trail, or refuse."""
        await self._audit.record(
            principal.tenant_id,
            models.AuditEventDraft.model_validate(
                {
                    "actor_id": principal.subject,
                    "actor_type": "SERVICE" if principal.actor_type == "SERVICE" else "USER",
                    "action": f"passport.export.{action}",
                    "resource_type": "passport_export",
                    "resource_id": record["export_id"],
                    "correlation_id": new_id("audit"),
                    "before": None,
                    "after": {"decision_id": record["decision_id"], **facts},
                }
            ),
        )

    async def _export(self, principal: Principal, export_id: str) -> StoredExport:
        try:
            export = await self._store.get_export(principal.tenant_id, export_id)
        except StoreUnavailable:
            raise ApiError.dependency_unavailable("The Passport store") from None
        if export is None:
            raise ApiError.not_found("Export")
        # Rights are checked again on every read: access to the account may have been removed.
        await self._chain(principal, str(export.record["decision_id"]))
        return export

    async def get_export(self, principal: Principal, export_id: str) -> dict[str, Any]:
        return self._export_view(await self._export(principal, export_id))

    async def export_file(
        self, principal: Principal, export_id: str, export_format: str
    ) -> tuple[bytes, str, str | None]:
        """The file, its media type, and the sharing notice of the record it was made from."""
        export = await self._export(principal, export_id)
        view = self._export_view(export)
        if view["status"] == "EXPIRED":
            raise ApiError(
                models.ErrorCode.NOT_FOUND, 404, "Export expired", "Create a new export."
            )
        if export_format not in export.files:
            raise ApiError.not_found("Export file")
        await self._audited(principal, "downloaded", export.record, {"format": export_format})
        log.info(
            "passport export downloaded",
            extra={"fields": {"export_id": export_id, "format": export_format}},
        )
        return (
            export.files[export_format],
            export.media_types[export_format],
            export.record.get("sharing_notice"),
        )
