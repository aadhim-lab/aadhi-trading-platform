"""The VORO decision: net edge after costs, held against a conservative threshold.

``evaluate`` is a pure function of the submission, the policy, the fee schedule and the
clock. It produces the candidate record with its verdict and reason codes. The verdict is
PROPOSED (send it to risk), NO_TRADE, REJECTED or EXPIRED. It is never an approval.

    gross edge            = (expected price - reference price) x direction x units
    net edge              = gross edge - every estimated cost
    conservative net edge = net edge - uncertainty weight x |expected - adverse forecast| x units
    threshold             = policy.min_net_edge_rate x notional

A candidate is proposed only if its conservative net edge reaches the threshold, its
confidence reaches the policy's minimum and the order is a small enough share of the size
shown at the touch. Anything VORO needs and does not have (a quote, a
size, a forecast, a confidence, a fee schedule) makes it abstain; it never fills a gap.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import format_decimal, models
from aadhi_sdk import safety, sharing
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.money import Money, Rounding, divide

from aadhi_research.voro.costs import CostEstimate, CostInput, ScheduleBook, estimate_costs
from aadhi_research.voro.policy import VoroPolicy

__all__ = ["HASH_EXCLUDED", "Evaluation", "candidate_hash", "evaluate", "rank", "wire_time"]

R = models.ReasonCode
D = models.DecisionCode
CLOCK_SKEW: Final = timedelta(seconds=5)
HASH_EXCLUDED: Final = (
    "candidate_hash", "validator_result", "decision_code", "decision_reason", "reason_codes",
)  # fmt: skip
"""The hash covers the inputs and every number worked out from them. The verdict is left
out: the validator can overturn it, and the final decision is its own signed Passport event."""


@dataclass(frozen=True, slots=True)
class Evaluation:
    candidate: dict[str, Any]
    """Wire form of ``OpportunityCandidate``."""
    cost: CostEstimate
    policy: VoroPolicy


def wire_time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def candidate_hash(candidate: Mapping[str, Any]) -> str:
    return sha256_hex({k: v for k, v in candidate.items() if k not in HASH_EXCLUDED})


def _money(amount: Decimal, currency: str, rounding: Rounding) -> Money:
    return Money(amount, currency).round(rounding)


def _decimal_text(value: Decimal | None) -> str | None:
    return format_decimal(value) if value is not None else None


def _check_shape(sub: models.OpportunitySubmission, now: datetime) -> None:
    if sub.quantity <= 0:
        raise ApiError.validation("quantity must be more than zero.")
    if sub.contract_multiplier is not None and sub.contract_multiplier <= 0:
        raise ApiError.validation("contract_multiplier must be more than zero.")
    if sub.confidence is not None and not 0 <= sub.confidence <= 1:
        raise ApiError.validation("confidence is a number between 0 and 1.")
    if sub.expiry_time <= sub.observation_time:
        raise ApiError.validation("expiry_time must be after observation_time.")
    if sub.observation_time > now + CLOCK_SKEW:
        raise ApiError.validation("observation_time is in the future.")
    forecast = sub.forecast_range
    if forecast is not None:
        if not 0 < forecast.low <= forecast.expected <= forecast.high:
            raise ApiError.validation("forecast_range needs 0 < low <= expected <= high.")
        if forecast.horizon_seconds <= 0:
            raise ApiError.validation("forecast_range.horizon_seconds must be more than zero.")


def evaluate(
    sub: models.OpportunitySubmission,
    *,
    tenant_id: str,
    policy: VoroPolicy,
    schedules: ScheduleBook,
    now: datetime,
    candidate_id: str,
    decision_id: str,
    trace_id: str,
) -> Evaluation:
    """Evaluate one submission. Raises ``ApiError`` only for a request that is not a
    candidate at all (malformed, or for a live mode); everything else gets a verdict."""
    safety.assert_simulated_mode(sub.mode)
    _check_shape(sub, now)

    currency = sub.currency
    multiplier = sub.contract_multiplier if sub.contract_multiplier is not None else Decimal(1)
    units = sub.quantity * multiplier
    direction = Decimal(1) if sub.side is models.Side.BUY else Decimal(-1)
    quote, forecast = sub.quote, sub.forecast_range
    eligibility = sub.eligibility_status.value if sub.eligibility_status else "UNKNOWN"

    absences: list[dict[str, str]] = []

    def absent(name: str, reason: str = "NOT_PROVIDED") -> None:
        if all(a["field"] != name for a in absences):
            absences.append({"field": name, "reason": reason})

    cost = estimate_costs(
        CostInput(
            side=sub.side.value,
            quantity=sub.quantity,
            multiplier=multiplier,
            currency=currency,
            asset_class=sub.asset_class.value,
            bid=quote.bid if quote else None,
            ask=quote.ask if quote else None,
            bid_size=quote.bid_size if quote else None,
            ask_size=quote.ask_size if quote else None,
            horizon_seconds=forecast.horizon_seconds if forecast else None,
            funding_rate=sub.funding_rate,
            funding_interval_seconds=sub.funding_interval_seconds,
        ),
        schedules.for_venue(sub.venue_id),
    )

    reasons: list[models.ReasonCode] = []

    def reason(code: models.ReasonCode) -> None:
        if code not in reasons:
            reasons.append(code)

    code = D.PROPOSED
    stale = False
    if sub.expiry_time <= now:
        code = D.EXPIRED
        reason(R.EXPIRED)
    elif eligibility == "INELIGIBLE":
        code = D.REJECTED
        reason(R.INELIGIBLE)
    else:
        if eligibility == "UNKNOWN":
            absent("eligibility_status")
            reason(R.INCOMPLETE_EVIDENCE)
        if quote is None:
            absent("quote")
            reason(R.INCOMPLETE_EVIDENCE)
        else:
            age = now - quote.as_of
            stale = (
                bool(quote.stale)
                or age > timedelta(seconds=policy.max_quote_age_seconds)
                or age < -CLOCK_SKEW
            )
            if stale:
                reason(R.STALE_DATA)
        for name in cost.missing:
            if not (name.startswith("quote") and quote is None):
                absent(name, "NOT_APPLICABLE" if name == "quote" else "NOT_PROVIDED")
            reason(R.INCOMPLETE_EVIDENCE)
        if policy.edge_required:
            if forecast is None:
                absent("forecast_range")
                reason(R.INCOMPLETE_EVIDENCE)
            if sub.confidence is None:
                absent("confidence")
                reason(R.INCOMPLETE_EVIDENCE)

    participation: Decimal | None = None
    if quote is not None and quote.bid_size and quote.ask_size:
        participation = divide(sub.quantity, min(quote.bid_size, quote.ask_size), 6, Rounding.UP)
        if code is D.PROPOSED and participation > policy.max_participation:
            # Not enough liquidity at the touch for an order of this size.
            reason(R.RISK_LIMIT)

    gross = net = conservative = threshold = None
    scenario_losses: list[dict[str, str]] = []
    if cost.available:
        assert cost.reference_price is not None and cost.notional is not None
        threshold = _money(cost.notional.amount * policy.min_net_edge_rate, currency, Rounding.UP)
        if forecast is not None:
            reference = cost.reference_price
            adverse = forecast.low if direction > 0 else forecast.high
            # Edge is rounded down and the haircut up, so rounding never flatters a candidate.
            gross = _money(
                (forecast.expected - reference) * direction * units, currency, Rounding.FLOOR
            )
            net = gross - cost.total
            haircut = _money(
                abs(forecast.expected - adverse) * units * policy.uncertainty_weight,
                currency,
                Rounding.UP,
            )
            conservative = net - haircut
            adverse_result = (
                _money((adverse - reference) * direction * units, currency, Rounding.FLOOR)
                - cost.total
            )
            if adverse_result.is_negative:
                scenario_losses.append(abs(adverse_result).to_wire())
        if code is D.PROPOSED and not reasons:
            if policy.edge_required:
                assert net is not None and conservative is not None and sub.confidence is not None
                if net < threshold:
                    reason(R.COST_EXCEEDS_EDGE)
                elif conservative < threshold:
                    reason(R.LOW_CONFIDENCE)
                if sub.confidence < policy.min_confidence:
                    reason(R.LOW_CONFIDENCE)
            elif cost.total.amount > cost.notional.amount * policy.max_cost_rate:
                reason(R.COST_EXCEEDS_EDGE)

    if code is D.PROPOSED and reasons:
        code = D.NO_TRADE
    if not reasons:
        reasons.append(R.OK)

    candidate: dict[str, Any] = {
        "candidate_id": candidate_id,
        "decision_id": decision_id,
        "tenant_id": tenant_id,
        "account_scope": sub.account_id,
        "strategy_version": sub.strategy_version,
        "instrument_ids": [sub.instrument_id],
        "venue_ids": [sub.venue_id],
        "side": sub.side.value,
        "observation_time": wire_time(sub.observation_time),
        "expiry_time": wire_time(sub.expiry_time),
        "feature_snapshot_id": sub.feature_snapshot_id,
        "model_version": sub.model_version,
        "assumptions_id": cost.fee_schedule_version,
        "forecast_range": forecast.to_wire() if forecast else None,
        "gross_edge": gross.to_wire() if gross else None,
        "cost_breakdown": cost.to_wire() if cost.available else None,
        "net_edge": net.to_wire() if net else None,
        "conservative_net_edge": conservative.to_wire() if conservative else None,
        "confidence": _decimal_text(sub.confidence),
        "calibration_ref": sub.calibration_ref,
        "liquidity_snapshot": {
            "stale": stale,
            "notional": str(cost.notional.amount),
            "participation": _decimal_text(participation),
        }
        if cost.notional is not None
        else None,
        "scenario_losses": scenario_losses,
        "benchmark_ref": sub.benchmark_ref,
        "quantity": format_decimal(sub.quantity),
        "contract_multiplier": format_decimal(multiplier),
        "asset_class": sub.asset_class.value,
        "currency": currency,
        "funding_rate": _decimal_text(sub.funding_rate),
        "funding_interval_seconds": sub.funding_interval_seconds,
        "reference_price": _decimal_text(cost.reference_price),
        "quote": quote.to_wire() if quote else None,
        "threshold": threshold.to_wire() if threshold else None,
        "source_signal_id": sub.source_signal_id,
        "feature_pipeline_hash": sub.feature_pipeline_hash,
        "original_model_output_ref": sub.original_model_output_ref,
        "absences": absences,
        "policy_version": policy.version,
        "eligibility_status": eligibility,
        "validator_result": "PENDING",
        "decision_code": code.value,
        "decision_reason": reasons[0].value,
        "reason_codes": [r.value for r in reasons],
        "trace_id": trace_id,
        "mode": sub.mode.value,
        "simulated": True,
    }
    # Prices whose provider forbids sharing: the candidate names them and carries the line
    # every copy of it must show. Both are part of what is hashed and signed.
    restricted = [
        source.to_wire()
        for source in sub.price_sources or []
        if sharing.is_restricted(source.to_wire())
    ]
    if restricted:
        candidate["price_sources"] = restricted
        candidate["sharing_notice"] = sharing.record_notice([{"price_sources": restricted}])
    # Through the contract model once, so the stored record is exactly its wire form.
    candidate["candidate_hash"] = "0" * 64
    candidate = models.OpportunityCandidate.model_validate(candidate).to_wire()
    if not restricted:
        # A candidate on prices that are open to share reads exactly as it always has, so
        # records made before these fields existed still replay to the same hash.
        for name in ("price_sources", "sharing_notice"):
            candidate.pop(name, None)
    candidate["candidate_hash"] = candidate_hash(candidate)
    return Evaluation(candidate, cost, policy)


def rank(candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Proposed candidates, best first: conservative net edge per unit of notional.

    Candidates in different currencies are comparable because the measure is a ratio.
    Declined candidates are not ranked: there is nothing to choose between.
    """

    def score(candidate: Mapping[str, Any]) -> Decimal:
        edge = Decimal(candidate["conservative_net_edge"]["amount"])
        return edge / Decimal(candidate["liquidity_snapshot"]["notional"])

    proposed = [
        c
        for c in candidates
        if c["decision_code"] == D.PROPOSED.value and c.get("conservative_net_edge")
    ]
    return sorted(proposed, key=lambda c: (-score(c), str(c["candidate_id"])))
