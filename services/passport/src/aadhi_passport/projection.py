"""The read side: a Passport and a timeline built from the signed events.

Nothing here is signed or stored. Every value comes from an event in the chain, and every
field that has no value says why (a typed absence), so a reader can tell "not yet known"
from "does not apply" from "was never supplied".
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import sharing

from aadhi_passport.rules import FINAL_DECISIONS, effective_payloads

__all__ = ["account_of", "build_passport", "build_timeline", "plain_reason"]

T = models.PassportEventType
D = models.DecisionCode
A = models.AbsenceReason

RETENTION_CLASS: Final = "DECISION_EVIDENCE"

_STAGE_CODE: Final = {
    T.CANDIDATE_ADMITTED.value: D.RECEIVED,
    T.VALIDATION_ATTESTED.value: D.VALIDATING,
    T.ELIGIBILITY_CHECKED.value: D.ELIGIBILITY_CHECKED,
    T.PROPOSED.value: D.PROPOSED,
    T.RISK_DECIDED.value: D.PROPOSED,
}
_STAGE_ORDER: Final = [D.RECEIVED, D.VALIDATING, D.ELIGIBILITY_CHECKED, D.PROPOSED]

_DECISION_TEXT: Final = {
    D.RECEIVED: "The candidate was received and is waiting to be checked.",
    D.VALIDATING: "The candidate is being validated.",
    D.ELIGIBILITY_CHECKED: "Eligibility was checked; no proposal has been made yet.",
    D.PROPOSED: "A proposal was made and no decision has been recorded yet.",
    D.APPROVED: "Approved for simulated execution.",
    D.REVIEW: "Held for a person to review.",
    D.NO_TRADE: "No trade.",
    D.REJECTED: "Rejected.",
    D.EXPIRED: "Expired before a decision was made.",
}
_REASON_TEXT: Final = {
    "OK": "every check passed",
    "NO_TRADE": "the rules chose not to trade",
    "EXPIRED": "the candidate expired",
    "INELIGIBLE": "the instrument or account is not eligible",
    "COST_EXCEEDS_EDGE": "estimated costs are higher than the estimated edge",
    "LOW_CONFIDENCE": "confidence is below the required level",
    "STALE_DATA": "the market data was stale",
    "RISK_LIMIT": "a risk limit would be exceeded",
    "UNKNOWN_ORDER": "an earlier order has an unknown outcome",
    "HALTED": "trading is halted",
    "INCOMPLETE_EVIDENCE": "required evidence is missing",
    "LIVE_TRADING_DISABLED": "live trading is disabled",
    "MANUAL_OVERRIDE": "a person overrode the decision",
}


def sharing_notice(events: Sequence[Mapping[str, Any]]) -> str | None:
    """The line every copy of this record must carry, when any of its events holds figures
    worked out from prices that their provider forbids sharing. Every event is read,
    superseded ones too, because every event is in the export."""
    return sharing.record_notice(event.get("payload") for event in events)


def account_of(events: Sequence[Mapping[str, Any]]) -> str:
    """The account scope the decision belongs to (from the admitted candidate)."""
    return str(events[0]["payload"]["account_scope"])


def _account_ref(tenant_id: str, account_scope: str) -> str:
    digest = hashlib.sha256(f"{tenant_id}:{account_scope}".encode()).hexdigest()
    return f"acct-{digest[:16]}"


def plain_reason(decision_code: models.DecisionCode, reason_codes: Sequence[str]) -> str:
    """A sentence built only from the recorded codes. Unknown codes are shown as they are."""
    text = _DECISION_TEXT[decision_code]
    reasons = [_REASON_TEXT.get(code, code) for code in reason_codes if code != "OK"]
    if not reasons:
        return text
    return f"{text} Reason: {'; '.join(reasons)}."


def build_passport(events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Wire form of ``DecisionPassport`` for a non-empty chain."""
    latest = events[-1]
    staged = effective_payloads(events)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for kind, payload in staged:
        by_type.setdefault(kind, []).append(payload)

    def last(kind: T) -> dict[str, Any] | None:
        found = by_type.get(kind.value)
        return found[-1] if found else None

    candidate = by_type[T.CANDIDATE_ADMITTED.value][0]
    attestation = last(T.VALIDATION_ATTESTED)
    proposal = last(T.PROPOSED)
    risk = last(T.RISK_DECIDED)
    decision = last(T.DECISION_MADE)
    reconciled = last(T.RECONCILED)

    if decision is not None:
        decision_code = D(decision["decision_code"])
        reason_codes = [str(code) for code in decision["reason_codes"]]
    else:
        reached = [_STAGE_CODE[kind] for kind, _ in staged if kind in _STAGE_CODE]
        decision_code = max(reached, key=_STAGE_ORDER.index)
        reason_codes = []
    final = decision_code in FINAL_DECISIONS
    approved = decision_code is D.APPROVED

    decision_events = [e for e in events if e["event_type"] == T.DECISION_MADE.value]
    decision_time = (decision_events[-1] if decision_events else events[0])["event_time"]

    if reconciled is not None:
        reconciliation = str(reconciled["status"])
    elif final and not approved:
        reconciliation = "NOT_APPLICABLE"
    else:
        reconciliation = "PENDING"

    absences: list[dict[str, str]] = []

    def stage_value(field: str, source: Mapping[str, Any] | None, key: str) -> Any:
        """Value of ``key`` in a stage's payload, or ``None`` with a typed absence."""
        value = source.get(key) if source is not None else None
        if value is None:
            if source is not None:
                reason = A.NOT_PROVIDED
            elif final:
                reason = A.NOT_APPLICABLE
            else:
                reason = A.NOT_YET_AVAILABLE
            absences.append({"field": field, "reason": reason.value})
        return value

    def candidate_value(field: str, key: str) -> Any:
        return stage_value(field, candidate, key)

    def absent(field: str, reason: models.AbsenceReason) -> None:
        absences.append({"field": field, "reason": reason.value})

    reservation_ref: str | None = None
    if risk is None:
        absent("risk_reservation_ref", A.NOT_APPLICABLE if final else A.NOT_YET_AVAILABLE)
    elif risk.get("reservation"):
        reservation_ref = str(risk["reservation"]["reservation_id"])
    else:
        # A rejected intent reserves nothing.
        absent("risk_reservation_ref", A.NOT_APPLICABLE)

    outcome_ref: str | None = None
    if reconciled is not None:
        outcome_ref = reconciled.get("outcome_ref")
        if outcome_ref is None:
            absent("outcome_ref", A.NOT_PROVIDED)
    else:
        # Only an approved decision has an outcome to reconcile.
        absent("outcome_ref", A.NOT_APPLICABLE if final and not approved else A.NOT_YET_AVAILABLE)

    snapshot = candidate.get("feature_snapshot_id")

    passport: dict[str, Any] = {
        "decision_id": latest["decision_id"],
        "tenant_id": latest["tenant_id"],
        "account_ref": _account_ref(str(latest["tenant_id"]), str(candidate["account_scope"])),
        "source_signal_id": candidate_value("source_signal_id", "source_signal_id"),
        "candidate_hash": candidate["candidate_hash"],
        "instrument_id": candidate["instrument_ids"][0],
        "decision_time_utc": decision_time,
        "sequence": latest["sequence"],
        "data_as_of": candidate["observation_time"],
        "snapshot_refs": [snapshot] if snapshot else [],
        "feature_pipeline_hash": candidate_value("feature_pipeline_hash", "feature_pipeline_hash"),
        "strategy_version": candidate["strategy_version"],
        "model_version": candidate_value("model_version", "model_version"),
        "original_model_output_ref": candidate_value(
            "original_model_output_ref", "original_model_output_ref"
        ),
        "evaluation_protocol_id": stage_value(
            "evaluation_protocol_id", proposal, "evaluation_protocol_id"
        ),
        "validator_attestation_ref": stage_value(
            "validator_attestation_ref", attestation, "attestation_id"
        ),
        "cost_estimate_ref": stage_value("cost_estimate_ref", proposal, "cost_estimate_ref"),
        "uncertainty": stage_value("uncertainty", proposal, "uncertainty"),
        "policy_version": candidate["policy_version"],
        "mandate_ref": stage_value("mandate_ref", proposal, "mandate_ref"),
        "risk_reservation_ref": reservation_ref,
        "decision_code": decision_code.value,
        "reason_codes": reason_codes,
        "approval_refs": list((decision or {}).get("approval_refs") or []),
        "order_refs": sorted({str(p["order_id"]) for p in by_type.get(T.ORDER_STATE.value, [])}),
        "fill_refs": sorted({str(p["fill_id"]) for p in by_type.get(T.FILL.value, [])}),
        "reconciliation_status": reconciliation,
        "outcome_ref": outcome_ref,
        "previous_hash": latest["previous_hash"],
        "schema_version": latest["schema_version"],
        "signing_key_id": latest["signing_key_id"],
        "signature": latest["signature"],
        "retention_class": RETENTION_CLASS,
        "rights_policy_id": None,
        "absences": absences,
        "plain_reason": plain_reason(decision_code, reason_codes),
        "sharing_notice": sharing_notice(events),
        "mode": candidate["mode"],
        "simulated": True,
    }
    if passport["sharing_notice"] is None:
        absences.append({"field": "sharing_notice", "reason": A.NOT_APPLICABLE.value})
    absences.append({"field": "rights_policy_id", "reason": A.NOT_APPLICABLE.value})
    if latest["previous_hash"] is None:
        absences.append({"field": "previous_hash", "reason": A.NOT_APPLICABLE.value})
    return passport


def build_timeline(decision_id: str, events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Wire form of ``DecisionTimeline``. Complete once nothing more can be appended that
    changes the outcome: a final non-approval, or an approval that has been reconciled."""
    passport = build_passport(events)
    code = D(passport["decision_code"])
    complete = code in FINAL_DECISIONS and passport["reconciliation_status"] in (
        "NOT_APPLICABLE",
        "RECONCILED",
    )
    return {
        "decision_id": decision_id,
        "events": [dict(event) for event in events],
        "complete": complete,
        "sharing_notice": passport["sharing_notice"],
        "simulated": True,
    }
