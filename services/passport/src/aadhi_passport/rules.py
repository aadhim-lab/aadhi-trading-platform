"""What may be appended to a decision's chain, and when.

These are the rules the signer enforces before it signs. They are deterministic and use
only the event being appended and the events already in the chain.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from aadhi_contracts import ContractModel, models
from aadhi_sdk import safety
from aadhi_sdk.errors import ApiError
from pydantic import ValidationError

__all__ = [
    "CLOCK_SKEW",
    "FINAL_DECISIONS",
    "MODEL_CHANGE",
    "STRATEGY_VERSION",
    "check_append",
    "check_model_change",
    "effective_payloads",
    "is_model_change",
    "is_other_record",
    "parse_time",
]

T = models.PassportEventType
D = models.DecisionCode

CLOCK_SKEW: Final = timedelta(seconds=5)
FINAL_DECISIONS: Final = frozenset({D.APPROVED, D.NO_TRADE, D.REJECTED, D.EXPIRED})
_DECIDABLE: Final = FINAL_DECISIONS | {D.REVIEW}
_NOT_CORRECTABLE: Final = frozenset({T.CANDIDATE_ADMITTED, T.DECISION_MADE, T.CORRECTION})
MODEL_CHANGE: Final = "MODEL_CHANGE"
"""The event type of a step in the record of a governed model change. Such a record is a
chain of its own: it is not a Passport event type and never part of a decision's chain."""
STRATEGY_VERSION: Final = "STRATEGY_VERSION"
"""The event type of the one event in the record of a strategy version, a chain of its own too."""
# What may follow what in the record of a governed model change. Nothing follows a
# rejection or a rollback.
_MODEL_CHANGE_NEXT: Final = {
    "PROPOSED": frozenset({"PROMOTED", "REJECTED"}),
    "PROMOTED": frozenset({"COMPLETED", "ROLLED_BACK"}),
    "COMPLETED": frozenset({"ROLLED_BACK"}),
}
_MODEL_CHANGE_FIXED: Final = ("model_change_id", "model", "venue_id", "from_version", "to_version")

PAYLOAD_MODELS: Final[dict[models.PassportEventType, type[ContractModel]]] = {
    T.CANDIDATE_ADMITTED: models.OpportunityCandidate,
    T.VALIDATION_ATTESTED: models.ValidationAttestation,
    T.ELIGIBILITY_CHECKED: models.PassportEligibilityPayload,
    T.PROPOSED: models.PassportProposalPayload,
    T.RISK_DECIDED: models.RiskDecision,
    T.DECISION_MADE: models.PassportDecisionPayload,
    T.ORDER_STATE: models.PassportOrderStatePayload,
    T.FILL: models.PassportFillPayload,
    T.RECONCILED: models.PassportReconciliationPayload,
    T.CORRECTION: models.PassportCorrectionPayload,
}


def parse_time(text: Any) -> datetime:
    moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return moment.astimezone(UTC)


def _validate(event_type: models.PassportEventType, payload: Mapping[str, Any]) -> None:
    try:
        PAYLOAD_MODELS[event_type].model_validate(dict(payload))
    except ValidationError as exc:
        errors = [
            models.FieldError(
                field="payload." + ".".join(str(part) for part in err["loc"]),
                message=str(err["msg"]),
                code=str(err["type"]),
            )
            for err in exc.errors()
        ]
        raise ApiError.validation(
            f"The payload is not a valid {event_type.value} record.", errors
        ) from None


def effective_payloads(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """Event type and payload of each original event, with corrections applied.

    A correction replaces the payload of the event it supersedes; the latest correction
    wins. Correction events themselves are left out.
    """
    replaced: dict[int, dict[str, Any]] = {}
    for event in events:
        if event["event_type"] == T.CORRECTION.value:
            replaced[int(event["supersedes_sequence"])] = dict(event["payload"]["payload"])
    return [
        (str(event["event_type"]), replaced.get(int(event["sequence"]), dict(event["payload"])))
        for event in events
        if event["event_type"] != T.CORRECTION.value
    ]


def _latest(events: Sequence[Mapping[str, Any]], event_type: T) -> dict[str, Any] | None:
    found = [p for kind, p in effective_payloads(events) if kind == event_type.value]
    return found[-1] if found else None


def _check_candidate(tenant_id: str, decision_id: str, payload: Mapping[str, Any]) -> None:
    if payload.get("tenant_id") != tenant_id:
        raise ApiError.forbidden("The candidate belongs to another tenant.")
    if payload.get("decision_id") != decision_id:
        raise ApiError.validation("The candidate names a different decision.")
    if not payload.get("instrument_ids"):
        raise ApiError.validation("A candidate needs at least one instrument.")
    safety.assert_simulated_mode(str(payload.get("mode")))
    if payload.get("simulated") is not True:
        raise ApiError.live_trading_disabled("A candidate must be marked simulated.")


def is_model_change(chain: Sequence[Mapping[str, Any]]) -> bool:
    """Whether this chain is the record of a governed model change, not a trading decision."""
    return bool(chain) and chain[0]["event_type"] == MODEL_CHANGE


def is_other_record(chain: Sequence[Mapping[str, Any]]) -> bool:
    """Whether this chain is a signed record of something else than a trading decision."""
    return bool(chain) and chain[0]["event_type"] in (MODEL_CHANGE, STRATEGY_VERSION)


def check_model_change(
    *,
    payload: Mapping[str, Any],
    event_time: datetime,
    now: datetime,
    chain: Sequence[Mapping[str, Any]],
) -> None:
    """Raise ``ApiError`` unless this step may be signed and appended to the record.

    A model change is proposed by one person and promoted by another, step by step, and
    its record never shares a chain with a trading decision."""
    if event_time > now + CLOCK_SKEW:
        raise ApiError.validation("event_time is later than the time the event was received.")
    if chain and not is_model_change(chain):
        raise ApiError.conflict(
            "A model change and a trading decision are never recorded in one chain."
        )
    if payload.get("simulated") is not True:
        raise ApiError.live_trading_disabled("A model change must be marked simulated.")
    action = str(payload["action"])
    if not chain:
        if action != "PROPOSED":
            raise ApiError.not_found("Model change")
        if payload["from_version"] == payload["to_version"]:
            raise ApiError.validation("A model change must name a different version.")
        return
    first, last = chain[0]["payload"], chain[-1]["payload"]
    if any(payload.get(name) != first.get(name) for name in _MODEL_CHANGE_FIXED):
        raise ApiError.conflict("The step names a different model change.")
    if action not in _MODEL_CHANGE_NEXT.get(str(last["action"]), frozenset()):
        raise ApiError.conflict(f"{action} cannot follow {last['action']}.")
    if action == "PROMOTED":
        if payload.get("actor") == first.get("actor"):
            raise ApiError.conflict("The person who proposed a model change cannot promote it.")
        if payload.get("canary_percent") is None:
            raise ApiError.validation("A promotion names the share of its canary.")


def _check_approval(chain: Sequence[Mapping[str, Any]], now: datetime) -> None:
    """An approval is signed only over evidence that is complete and still current."""
    candidate = _latest(chain, T.CANDIDATE_ADMITTED) or {}
    if parse_time(candidate["expiry_time"]) <= now:
        raise ApiError.stale_data("The candidate expired before it was approved.")
    risk = _latest(chain, T.RISK_DECIDED)
    if risk is None or risk.get("outcome") != models.RiskOutcome.APPROVED.value:
        raise ApiError.risk_rejected(
            [str(code) for code in (risk or {}).get("reason_codes", [])] or ["RISK_LIMIT"],
            "A decision is approved only after the risk service approved it.",
        )
    if risk.get("expires_at") and parse_time(risk["expires_at"]) <= now:
        raise ApiError.stale_data("The risk approval expired before the decision was made.")
    attestation = _latest(chain, T.VALIDATION_ATTESTED)
    if attestation is not None:
        if attestation.get("result") != "ATTESTED":
            raise ApiError.conflict("The independent validator rejected this candidate.")
        if parse_time(attestation["expires_at"]) <= now:
            raise ApiError.stale_data("The validator's attestation expired before approval.")


def check_append(
    *,
    tenant_id: str,
    decision_id: str,
    event_type: models.PassportEventType,
    payload: Mapping[str, Any],
    supersedes_sequence: int | None,
    event_time: datetime,
    now: datetime,
    chain: Sequence[Mapping[str, Any]],
) -> None:
    """Raise ``ApiError`` unless this event may be signed and appended to ``chain``."""
    if event_time > now + CLOCK_SKEW:
        raise ApiError.validation("event_time is later than the time the event was received.")
    _validate(event_type, payload)

    if (event_type is T.CORRECTION) != (supersedes_sequence is not None):
        raise ApiError.validation(
            "supersedes_sequence is required for a correction and refused otherwise."
        )
    if is_other_record(chain):
        raise ApiError.conflict(
            "A trading decision never shares a chain with the record of something else."
        )
    if not chain:
        if event_type is not T.CANDIDATE_ADMITTED:
            raise ApiError.not_found("Decision")
        _check_candidate(tenant_id, decision_id, payload)
        return
    if event_type is T.CANDIDATE_ADMITTED:
        raise ApiError.conflict("This decision already has its candidate.")

    candidate = _latest(chain, T.CANDIDATE_ADMITTED) or {}
    decision = _latest(chain, T.DECISION_MADE)
    decided = D(decision["decision_code"]) if decision else None
    final = decided in FINAL_DECISIONS

    if event_type is T.CORRECTION:
        assert supersedes_sequence is not None
        if supersedes_sequence >= len(chain):
            raise ApiError.validation("supersedes_sequence names an event that does not exist.")
        target = T(chain[supersedes_sequence]["event_type"])
        if target in _NOT_CORRECTABLE:
            raise ApiError.conflict(f"A {target.value} event is never corrected.")
        _validate(target, payload["payload"])
        return

    if event_type in (T.ORDER_STATE, T.FILL, T.RECONCILED):
        if decided is not D.APPROVED:
            raise ApiError.conflict("Orders and fills are recorded only for an approved decision.")
        return
    if final:
        raise ApiError.conflict(f"This decision is final ({decided.value if decided else ''}).")

    if event_type is T.VALIDATION_ATTESTED:
        if payload.get("candidate_hash") != candidate.get("candidate_hash"):
            raise ApiError.conflict("The attestation is bound to a different candidate.")
        if payload.get("candidate_id") != candidate.get("candidate_id"):
            raise ApiError.conflict("The attestation names a different candidate.")
    elif event_type is T.RISK_DECIDED:
        safety.assert_simulated_mode(str(payload.get("mode")))
        if payload.get("simulated") is not True:
            raise ApiError.live_trading_disabled("A risk decision must be marked simulated.")
    elif event_type is T.DECISION_MADE:
        code = D(payload["decision_code"])
        if code not in _DECIDABLE:
            raise ApiError.validation(
                "decision_code must be APPROVED, REVIEW, NO_TRADE, REJECTED or EXPIRED."
            )
        if code is D.APPROVED:
            _check_approval(chain, now)
