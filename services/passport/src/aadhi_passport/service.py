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
from aadhi_passport.keys import KeyRing
from aadhi_passport.signer import Signer
from aadhi_passport.store import IdempotencyMismatch, PassportStore, StoredExport, StoreUnavailable
from aadhi_passport.verifier import verify_manifest

__all__ = ["PRODUCER", "PassportService"]

PRODUCER: Final = "passport"
TOPIC: Final = "passport.event/v1"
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
    ) -> None:
        self._store = store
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
        overseer = principal.actor_type == "SERVICE" or principal.has_any_role(_OVERSIGHT)
        if rules.is_model_change(events):
            # The record of a model change belongs to the workspace, not to an account.
            if not overseer:
                raise ApiError.forbidden("This record is for risk and compliance oversight.")
            return events
        if not (overseer or principal.can_access_account(projection.account_of(events))):
            raise ApiError.forbidden("This decision belongs to an account you cannot see.")
        return events

    async def _decision_chain(self, principal: Principal, decision_id: str) -> list[Event]:
        """The chain of a trading decision. The record of a model change has no Passport and
        no export; its signed events are read as a timeline."""
        events = await self._chain(principal, decision_id)
        if rules.is_model_change(events):
            raise ApiError.not_found("Decision")
        return events

    # -- append ----------------------------------------------------------------------

    async def append(
        self, principal: Principal, body: models.PassportEventAppend, idempotency_key: str
    ) -> Event:
        if not access.services_of(principal):
            raise ApiError.forbidden("Only a platform service may record Passport events.")
        signer = self._require_signer()
        payload = dict(body.payload)
        try:
            request_hash = sha256_hex(body.model_dump(mode="json"))
            hashed_payload = chain.payload_hash(payload)
        except (TypeError, ValueError) as exc:
            raise ApiError.validation(
                f"The payload cannot be signed: {exc}. Send amounts as decimal strings."
            ) from None

        def build(existing: Sequence[Event]) -> tuple[Event, dict[str, Any]]:
            now = self._clock()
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

        try:
            return await self._store.append(
                principal.tenant_id,
                body.decision_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                build=build,
            )
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        except StoreUnavailable:
            # Fail closed: nothing was stored, so nothing was signed as far as anyone can tell.
            raise ApiError.dependency_unavailable("The Passport store") from None

    # -- read ------------------------------------------------------------------------

    async def passport(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        return projection.build_passport(await self._decision_chain(principal, decision_id))

    async def timeline(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        return projection.build_timeline(decision_id, await self._chain(principal, decision_id))

    def keys(self) -> dict[str, Any]:
        return self._keys.to_wire()

    def verify(self, manifest: Any) -> dict[str, Any]:
        return verify_manifest(manifest, self._keys)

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
        events = await self._decision_chain(principal, decision_id)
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
        export_id = new_id("export")
        files: dict[str, bytes] = {}
        failure: str | None = None
        try:
            # The manifest is always made: the other formats are copies of it.
            files["JSON_MANIFEST"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            if "CSV" in wanted:
                files["CSV"] = exports.render_csv(events)
            if "PDF" in wanted:
                files["PDF"] = exports.render_pdf(
                    projection.build_passport(events),
                    manifest,
                    product_name=str(self._brand.get("product_name") or ""),
                    legal_notice=str(self._brand.get("legal_notice") or ""),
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
        }
        export = StoredExport(
            tenant_id=principal.tenant_id,
            record=record,
            files=served,
            media_types={name: exports.MEDIA_TYPES[name] for name in served},
        )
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
    ) -> tuple[bytes, str]:
        export = await self._export(principal, export_id)
        view = self._export_view(export)
        if view["status"] == "EXPIRED":
            raise ApiError(
                models.ErrorCode.NOT_FOUND, 404, "Export expired", "Create a new export."
            )
        if export_format not in export.files:
            raise ApiError.not_found("Export file")
        log.info(
            "passport export downloaded",
            extra={"fields": {"export_id": export_id, "format": export_format}},
        )
        return export.files[export_format], export.media_types[export_format]
