"""The replay service: fetch a decision's verified record, replay it, keep the result."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Money

from aadhi_replay import results
from aadhi_replay.counterfactual import Alternative, work_out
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


def _estimate(outcome: ReplayOutcome) -> dict[str, str] | None:
    """What the alternative was expected to bring after costs, or None if that is not known.
    An alternative that the rules would not have traded expects nothing: zero, not a missed
    gain or an avoided loss."""
    if outcome.replayed is None:
        return None
    if outcome.replayed_decision_code != "PROPOSED":
        return Money(Decimal(0), str(outcome.replayed["currency"])).to_wire()
    return outcome.replayed.get("net_edge")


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
        alternative = None
        if body.replay_type is models.ReplayType.COUNTERFACTUAL:
            alternative = Alternative.from_request(body)
        elif body.alternative is not None:
            raise ApiError.validation("An evidence replay takes no alternative.")
        tenant_id = principal.tenant_id
        asked = body.model_dump(mode="json")
        if alternative is None:
            # An evidence replay asked for before alternatives existed keeps its key.
            asked.pop("alternative", None)
        request_hash = sha256_hex(asked)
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
        counterfactual = None
        if alternative is not None:
            outcome, counterfactual = work_out(events, outcome, alternative, body.seed or 0)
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
            "outcome_kind": "VERIFICATION" if counterfactual is None else "HYPOTHETICAL",
            "differences": list(outcome.differences),
            "detail": outcome.detail,
            # An evidence replay checks a decision. It has no result of its own to show.
            "hypothetical_outcome": None if counterfactual is None else _estimate(outcome),
            "counterfactual": counterfactual,
            # Expected, actual and hypothetical are three separate things, each labelled.
            "results": results.build(
                events,
                trusted=trusted,
                original_decision_code=outcome.original_decision_code,
                replayed=outcome.replayed,
                replayed_decision_code=outcome.replayed_decision_code,
                unverifiable_reason=outcome.unverifiable_reason,
                counterfactual=counterfactual is not None,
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
