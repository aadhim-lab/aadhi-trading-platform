"""Evidence replay: re-run a recorded decision from its recorded inputs.

``replay_decision`` is a pure function of the decision's signed events. It reads nothing
else: no market data, no clock, no database. The time it uses is the time the original
decision was made, so nothing that became known later can leak in (no look-ahead), and the
rules it runs are the policy and fee schedule versions named in the record.

The answer is one of three things. MATCHED: the same inputs and rules give the same record
and verdict. MISMATCHED: they do not, and the differences are named. UNVERIFIABLE: the
record does not hold enough to re-run it, or names rules that are no longer known. It is
never a guess.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from aadhi_contracts import models
from aadhi_research.voro import validator
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import evaluate
from aadhi_research.voro.policy import POLICIES, VoroPolicy
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from pydantic import ValidationError

__all__ = [
    "ENGINE_VERSION",
    "Recorded",
    "ReplayOutcome",
    "final_verdict",
    "read_recorded",
    "replay_decision",
]

ENGINE_VERSION: Final = "evidence-replay@1"
_SUBMISSION_FIELDS: Final = (
    "strategy_version", "asset_class", "side", "quantity", "contract_multiplier", "currency",
    "quote", "forecast_range", "confidence", "calibration_ref", "funding_rate",
    "funding_interval_seconds", "eligibility_status", "observation_time", "expiry_time",
    "feature_snapshot_id", "feature_pipeline_hash", "model_version", "original_model_output_ref",
    "source_signal_id", "benchmark_ref", "mode", "price_sources", "short_sale",
    "available_quantity", "financing", "settlement_currency", "fx_quote", "venue_precision",
)  # fmt: skip
_NEEDED: Final = ("quantity", "asset_class", "currency", "side", "policy_version")
_COMPARED: Final = (
    "gross_edge", "cost_breakdown", "net_edge", "conservative_net_edge", "threshold",
    "reference_price", "scenario_losses", "absences", "liquidity_snapshot", "eligibility_status",
    "size_breaches", "cost_coverage", "opportunity_score",
    "decision_code", "decision_reason", "reason_codes", "candidate_hash",
)  # fmt: skip


_UNREADABLE: Final = "The recorded inputs cannot be read as a candidate."


@dataclass(frozen=True, slots=True)
class ReplayOutcome:
    status: str
    input_manifest_hash: str
    detail: str
    original_decision_code: str | None = None
    replayed_decision_code: str | None = None
    unverifiable_reason: str | None = None
    differences: tuple[str, ...] = field(default=())
    account_scope: str | None = None
    # The candidate the re-run produced. None when the decision could not be re-run.
    replayed: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Recorded:
    """The recorded inputs of a decision, with the rules that the record names."""

    payload: Mapping[str, Any]
    submission: models.OpportunitySubmission
    policy: VoroPolicy
    schedules: ScheduleBook
    decided_at: datetime
    """The moment the decision was first made. It is only ever re-made as of then."""

    def evaluate(self, changes: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The candidate that the recorded rules make of the recorded inputs, with
        ``changes`` to the submission if there are any."""
        submission = self.submission
        if changes:
            submission = models.OpportunitySubmission.model_validate(
                {**submission.to_wire(), **changes}
            )
        return evaluate(
            submission,
            tenant_id=str(self.payload["tenant_id"]),
            policy=self.policy,
            schedules=self.schedules,
            now=self.decided_at,
            candidate_id=str(self.payload["candidate_id"]),
            decision_id=str(self.payload["decision_id"]),
            trace_id=str(self.payload["trace_id"]),
        ).candidate


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def final_verdict(
    candidate: Mapping[str, Any], attestation: Mapping[str, Any]
) -> tuple[str, list[str]]:
    """What VORO records as its final word: its own verdict unless the validator overturns
    a proposal."""
    if candidate["decision_code"] == "PROPOSED" and attestation["result"] != "ATTESTED":
        return "REJECTED", list(attestation["reason_codes"])
    return str(candidate["decision_code"]), list(candidate["reason_codes"])


def _recorded_verdict(
    events: Sequence[Mapping[str, Any]], policy_version: str
) -> tuple[str, list[str]] | None:
    for event in events[1:]:
        payload = event["payload"]
        if event["event_type"] == "PROPOSED":
            return "PROPOSED", ["OK"]
        if event["event_type"] == "DECISION_MADE" and payload.get("decided_by") == policy_version:
            return str(payload["decision_code"]), list(payload["reason_codes"])
    return None


def read_recorded(events: Sequence[Mapping[str, Any]]) -> Recorded | tuple[str, str]:
    """The recorded inputs and rules, or the reason and the words why they cannot be read."""
    first = events[0] if events else {}
    recorded: Mapping[str, Any] = first.get("payload") or {}
    if first.get("event_type") != "CANDIDATE_ADMITTED":
        return "UNVERIFIABLE", "The record does not start with a candidate."
    missing = [name for name in _NEEDED if recorded.get(name) is None]
    if missing:
        return (
            "NOT_PROVIDED",
            f"The record does not hold the inputs to re-run it: {', '.join(missing)}.",
        )
    policy = POLICIES.get(str(recorded["policy_version"]))
    if policy is None:
        return "UNVERIFIABLE", f"Policy {recorded['policy_version']} is not known."
    venue = str((recorded.get("venue_ids") or [""])[0])
    schedule_version = recorded.get("assumptions_id")
    # No recorded fee schedule means the original had none either: replay it that way.
    schedules = (
        ScheduleBook({})
        if schedule_version is None
        else ScheduleBook().pinned(venue, str(schedule_version))
    )
    if schedules is None:
        return "UNVERIFIABLE", f"Fee schedule {schedule_version} is not known."
    try:
        submission = models.OpportunitySubmission.model_validate(
            {
                "account_id": recorded["account_scope"],
                "instrument_id": recorded["instrument_ids"][0],
                "venue_id": venue,
                **{name: recorded.get(name) for name in _SUBMISSION_FIELDS},
            }
        )
        decided_at = _time(str(first["event_time"]))
    except (ValidationError, KeyError, IndexError, TypeError, ValueError):
        return "UNVERIFIABLE", _UNREADABLE
    return Recorded(recorded, submission, policy, schedules, decided_at)


def replay_decision(events: Sequence[Mapping[str, Any]], seed: int = 0) -> ReplayOutcome:
    """Replay the decision recorded in ``events`` (a verified chain, in order)."""
    first = events[0] if events else {}
    recorded: Mapping[str, Any] = first.get("payload") or {}
    manifest_hash = sha256_hex(
        {
            "engine": ENGINE_VERSION,
            "decision_id": first.get("decision_id"),
            "candidate_event_hash": first.get("event_hash"),
            "policy_version": recorded.get("policy_version"),
            "fee_schedule_version": recorded.get("assumptions_id"),
            "seed": seed,
        }
    )
    account = recorded.get("account_scope")

    def unverifiable(reason: str, detail: str) -> ReplayOutcome:
        return ReplayOutcome(
            "UNVERIFIABLE", manifest_hash, detail, unverifiable_reason=reason,
            original_decision_code=recorded.get("decision_code"), account_scope=account,
        )  # fmt: skip

    read = read_recorded(events)
    if not isinstance(read, Recorded):
        return unverifiable(*read)
    policy, decided_at = read.policy, read.decided_at
    try:
        replayed = read.evaluate()
    except (ValidationError, ApiError, KeyError, IndexError, TypeError, ValueError):
        return unverifiable("UNVERIFIABLE", _UNREADABLE)

    differences = [name for name in _COMPARED if replayed.get(name) != recorded.get(name)]
    attestation = validator.attest(replayed, policy, decided_at)
    for event in events[1:]:
        if event["event_type"] == "VALIDATION_ATTESTED":
            old = event["payload"]
            if (old.get("result"), old.get("reason_codes")) != (
                attestation["result"],
                attestation["reason_codes"],
            ):
                differences.append("attestation")
            break
    final = final_verdict(replayed, attestation)
    original = _recorded_verdict(events, policy.version)
    if original is not None and original != final:
        differences.append("final_decision")
    original_code = original[0] if original else str(recorded["decision_code"])

    if differences:
        return ReplayOutcome(
            "MISMATCHED", manifest_hash,
            f"The recorded inputs and rules do not reproduce: {', '.join(differences)}.",
            original_decision_code=original_code, replayed_decision_code=final[0],
            differences=tuple(differences), account_scope=account, replayed=replayed,
        )  # fmt: skip
    return ReplayOutcome(
        "MATCHED", manifest_hash,
        "The recorded inputs and rules reproduce the recorded numbers and decision.",
        original_decision_code=original_code, replayed_decision_code=final[0], account_scope=account,
        replayed=replayed,
    )  # fmt: skip
