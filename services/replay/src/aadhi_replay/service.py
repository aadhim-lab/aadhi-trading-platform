"""The replay service: fetch a decision's verified record, replay it, keep the result."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_replay import results
from aadhi_replay.engine import ReplayOutcome, replay_decision
from aadhi_replay.ports import (
    DecisionNotFound,
    IdempotencyMismatch,
    PassportReader,
    PassportUnavailable,
    ReplayStore,
)

__all__ = ["ReplayService"]

PRODUCER: Final = "replay"
_OVERSIGHT: Final = frozenset(
    {models.Role.RISK_OFFICER, models.Role.COMPLIANCE_OFFICER, models.Role.TENANT_ADMIN}
)
Job = dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


class ReplayService:
    def __init__(
        self,
        store: ReplayStore,
        passport: PassportReader,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._passport = passport
        self._clock = clock

    @staticmethod
    def _may_see(principal: Principal, account: str | None) -> bool:
        return (
            principal.actor_type == "SERVICE"
            or principal.has_any_role(_OVERSIGHT)
            or (account is not None and principal.can_access_account(account))
        )

    async def create(
        self, principal: Principal, body: models.ReplayRequest, idempotency_key: str
    ) -> Job:
        if body.replay_type is not models.ReplayType.EVIDENCE:
            raise ApiError.unsupported(
                "Counterfactual replay is not available yet. Evidence replay is."
            )
        tenant_id = principal.tenant_id
        request_hash = sha256_hex(body.model_dump(mode="json"))
        try:
            existing = await self._store.find(tenant_id, idempotency_key, request_hash)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        if existing is not None:
            if not self._may_see(principal, existing.get("account_scope")):
                raise ApiError.forbidden("This decision belongs to an account you cannot see.")
            return self._public(existing)

        started = self._clock()
        request_key = (
            "replay-" + hashlib.sha256(f"{tenant_id}:{idempotency_key}".encode()).hexdigest()
        )
        try:
            events, verification = await self._passport.verified_events(
                tenant_id, body.decision_id, request_key
            )
        except DecisionNotFound:
            raise ApiError.not_found("Decision") from None
        except PassportUnavailable:
            raise ApiError.dependency_unavailable("The Passport service") from None

        account = str(events[0]["payload"].get("account_scope")) if events else None
        if not self._may_see(principal, account):
            raise ApiError.forbidden("This decision belongs to an account you cannot see.")

        outcome = replay_decision(events, body.seed or 0)
        trusted = bool(verification.get("valid"))
        if not trusted:
            # A record whose signatures do not hold proves nothing, whatever a re-run says.
            outcome = ReplayOutcome(
                "UNVERIFIABLE",
                outcome.input_manifest_hash,
                f"The signed record did not verify ({verification.get('status')}).",
                unverifiable_reason="UNVERIFIABLE",
                original_decision_code=outcome.original_decision_code,
                account_scope=account,
            )
        job: Job = {
            "replay_id": new_id("replay"),
            "decision_id": body.decision_id,
            "replay_type": body.replay_type.value,
            "status": outcome.status,
            "unverifiable_reason": outcome.unverifiable_reason,
            "input_manifest_hash": outcome.input_manifest_hash,
            "original_decision_code": outcome.original_decision_code,
            "replayed_decision_code": outcome.replayed_decision_code,
            "seed": body.seed or 0,
            "outcome_kind": "VERIFICATION",
            "differences": list(outcome.differences),
            "detail": outcome.detail,
            # An evidence replay checks a decision. It has no result of its own to show.
            "hypothetical_outcome": None,
            # Expected, actual and hypothetical are three separate things, each labelled.
            "results": results.build(
                events,
                trusted=trusted,
                original_decision_code=outcome.original_decision_code,
                replayed=outcome.replayed,
                replayed_decision_code=outcome.replayed_decision_code,
                unverifiable_reason=outcome.unverifiable_reason,
            ),
            # A replay of figures that are not for sharing is not for sharing either.
            "sharing_notice": sharing.record_notice(event.get("payload") for event in events),
            "created_at": _stamp(started),
            "finished_at": _stamp(self._clock()),
            "simulated": True,
        }
        envelope = new_event(
            "replay.completed/v1",
            models.ScenarioJob.model_validate(job),
            producer=PRODUCER,
            correlation_id=body.decision_id,
            sequence=0,
            tenant_id=tenant_id,
            simulated=True,
        ).to_wire()
        kept = await self._store.save(
            tenant_id, idempotency_key, request_hash, {**job, "account_scope": account}, envelope
        )
        # Two requests with one key can arrive together; both get the job that was kept.
        return self._public(kept)

    @staticmethod
    def _public(job: Job) -> Job:
        return {k: v for k, v in job.items() if k != "account_scope"}

    async def get(self, principal: Principal, replay_id: str) -> Job:
        job = await self._store.get(principal.tenant_id, replay_id)
        if job is None:
            raise ApiError.not_found("Replay")
        if not self._may_see(principal, job.get("account_scope")):
            raise ApiError.forbidden("This decision belongs to an account you cannot see.")
        return self._public(job)

    async def report(self, principal: Principal, replay_id: str) -> tuple[bytes, bool]:
        """The replay as CSV: one labelled row for each of expected, actual and hypothetical,
        and whether it is not for sharing."""
        job = await self.get(principal, replay_id)
        if "results" not in job:
            raise ApiError.conflict(
                "This replay was made before reports existed. Replay the decision again."
            )
        return results.render_csv(job), job.get("sharing_notice") is not None
