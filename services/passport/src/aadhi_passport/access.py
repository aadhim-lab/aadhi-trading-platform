"""Which platform service may record which kind of event.

The control service issues every service its own short-lived token with the scope
``service:<name>`` (ADR 0012). The Passport service uses it to keep duties apart: the
service that proposes cannot also record a risk decision, an approval, an order or a fill.

    research  the candidate, its attestation and eligibility, the proposal, and a decision
              not to trade. VORO never approves.
    risk      the risk decision and the final decision, including an approval.
    oms       order states and fills; and the candidate of an order a person placed by hand,
              which has no strategy behind it (see ``is_manual_candidate``).
    ledger    reconciliation.

A correction may be recorded only by a service that could have recorded the event it
supersedes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import service_scope

__all__ = [
    "MANUAL_STRATEGY_PREFIX",
    "WRITERS",
    "check_writer",
    "is_manual_candidate",
    "services_of",
]

T = models.PassportEventType
D = models.DecisionCode

WRITERS: Final[Mapping[models.PassportEventType, frozenset[str]]] = {
    T.CANDIDATE_ADMITTED: frozenset({"research"}),
    T.VALIDATION_ATTESTED: frozenset({"research"}),
    T.ELIGIBILITY_CHECKED: frozenset({"research"}),
    T.PROPOSED: frozenset({"research"}),
    T.RISK_DECIDED: frozenset({"risk"}),
    T.DECISION_MADE: frozenset({"research", "risk"}),
    T.ORDER_STATE: frozenset({"oms"}),
    T.FILL: frozenset({"oms"}),
    T.RECONCILED: frozenset({"ledger"}),
}
_SERVICES: Final = frozenset().union(*WRITERS.values())  # includes oms
# Decisions the proposing service may record itself. An approval or a review is risk's.
_ABSTENTIONS: Final = frozenset({D.NO_TRADE.value, D.REJECTED.value, D.EXPIRED.value})


MANUAL_STRATEGY_PREFIX: Final = "manual-order@"
# What a strategy or model contributes to a candidate. A manual order carries none of it.
_STRATEGY_CLAIMS: Final = (
    "model_version",
    "confidence",
    "gross_edge",
    "net_edge",
    "conservative_net_edge",
    "source_signal_id",
    "feature_snapshot_id",
    "feature_pipeline_hash",
    "original_model_output_ref",
)


def is_manual_candidate(payload: Mapping[str, Any]) -> bool:
    """A candidate that stands for an order a person placed by hand: its strategy version is
    ``manual-order@<n>`` and it claims no model, signal, edge or confidence."""
    return str(payload.get("strategy_version", "")).startswith(MANUAL_STRATEGY_PREFIX) and all(
        payload.get(name) is None for name in _STRATEGY_CLAIMS
    )


def services_of(principal: Principal) -> frozenset[str]:
    """The platform services this token speaks for. Empty for a person."""
    if principal.actor_type != "SERVICE":
        return frozenset()
    return frozenset(name for name in _SERVICES if service_scope(name) in principal.scopes)


def _may_write(
    services: frozenset[str], event_type: models.PassportEventType, payload: Mapping[str, Any]
) -> bool:
    allowed = services & WRITERS.get(event_type, frozenset())
    if event_type is T.CANDIDATE_ADMITTED:
        # A hand-placed order is admitted by the order manager and by nobody else; anything
        # that names the manual strategy but carries strategy claims is refused for all.
        if is_manual_candidate(payload):
            allowed = services & {"oms"}
        elif str(payload.get("strategy_version", "")).startswith(MANUAL_STRATEGY_PREFIX):
            allowed = frozenset()
    if event_type is T.DECISION_MADE and payload.get("decision_code") not in _ABSTENTIONS:
        allowed &= {"risk"}
    return bool(allowed)


def check_writer(
    principal: Principal,
    event_type: models.PassportEventType,
    payload: Mapping[str, Any],
    supersedes_sequence: int | None,
    chain: Sequence[Mapping[str, Any]],
) -> None:
    """Raise 403 unless the calling service may record this event."""
    services = services_of(principal)
    if event_type is T.CORRECTION:
        target = (
            chain[supersedes_sequence]
            if supersedes_sequence is not None and 0 <= supersedes_sequence < len(chain)
            else None
        )
        target_type = T(target["event_type"]) if target is not None else None
        if target is None or target_type is None or target_type not in WRITERS:
            # No such event, or one that cannot be corrected: the append rules refuse it
            # with the reason, for any platform service.
            allowed = bool(services)
        else:
            allowed = _may_write(services, target_type, target["payload"])
    else:
        allowed = _may_write(services, event_type, payload)
    if not allowed:
        raise ApiError.forbidden("This service may not record this kind of event.")
