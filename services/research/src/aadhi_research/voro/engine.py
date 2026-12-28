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

An order the venue would not take as sized (not a whole number of lots, below its minimum)
or a sale of more than the account holds is rejected, not costed as if it could be placed.

The opportunity score (policies that score) is for comparing candidates, never for
approving one. It sets out the net edge after every cost under three scenarios of the
forecast, and one figure:

    score = conservative net edge / notional x confidence x liquidity headroom

where the headroom is the share of the policy's liquidity limit the order leaves unused. A
negative conservative edge is not scaled, so nothing makes a losing candidate look better.
No score is ever a reason to trade: a candidate still has to pass every check above, the
validator and then the risk service.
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

__all__ = [
    "HASH_EXCLUDED",
    "SCORE_STATEMENT",
    "SCORE_VERSION",
    "Evaluation",
    "candidate_hash",
    "evaluate",
    "rank",
    "score_of",
    "wire_time",
]

R = models.ReasonCode
D = models.DecisionCode
CLOCK_SKEW: Final = timedelta(seconds=5)
HASH_EXCLUDED: Final = (
    "candidate_hash", "validator_result", "decision_code", "decision_reason", "reason_codes",
)  # fmt: skip
"""The hash covers the inputs and every number worked out from them. The verdict is left
out: the validator can overturn it, and the final decision is its own signed Passport event."""
SCORE_VERSION: Final = "voro-score@1"
SCORE_STATEMENT: Final = (
    "A measure for comparing candidates, from estimates under three scenarios of the "
    "forecast. It is not a forecast of profit, not a guarantee and not an approval."
)
_LATER_FIELDS: Final = (
    "price_sources", "sharing_notice", "short_sale", "available_quantity", "financing",
    "settlement_currency", "fx_quote", "venue_precision", "size_breaches", "cost_coverage",
    "opportunity_score",
)  # fmt: skip
"""Fields added after the first records were signed. A candidate without one of them does
not carry the key at all, so an old record replays to the hash it was signed with."""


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
    if sub.short_sale and sub.side is not models.Side.SELL:
        raise ApiError.validation("short_sale is for a SELL.")
    if sub.available_quantity is not None and sub.available_quantity < 0:
        raise ApiError.validation("available_quantity cannot be negative.")
    sizes = sub.venue_precision
    if sizes is not None and any(
        value is not None and value <= 0
        for value in (sizes.lot_size, sizes.min_quantity, sizes.min_notional)
    ):
        raise ApiError.validation("venue_precision values must be more than zero.")


def _size_breaches(sub: models.OpportunitySubmission, mid: Decimal | None) -> list[str]:
    """Why an order of this size could not be placed at all."""
    found: list[str] = []
    sizes = sub.venue_precision
    if sizes is not None:
        if sizes.lot_size is not None and sub.quantity % sizes.lot_size != 0:
            found.append("LOT_SIZE")
        if sizes.min_quantity is not None and sub.quantity < sizes.min_quantity:
            found.append("MIN_QUANTITY")
        if sizes.min_notional is not None and mid is not None:
            multiplier = sub.contract_multiplier if sub.contract_multiplier is not None else 1
            if sub.quantity * multiplier * mid < sizes.min_notional:
                found.append("MIN_NOTIONAL")
    if (
        sub.side is models.Side.SELL
        and not sub.short_sale
        and sub.available_quantity is not None
        and sub.quantity > sub.available_quantity
    ):
        found.append("INVENTORY")
    return found


def score_of(
    *,
    conservative: Decimal,
    notional: Decimal,
    confidence: Decimal,
    participation: Decimal,
    max_participation: Decimal,
) -> tuple[Decimal, Decimal]:
    """The score and the liquidity headroom it used. Rounded down, never up."""
    headroom = max(Decimal(0), 1 - divide(participation, max_participation, 6, Rounding.CEILING))
    rate = divide(conservative, notional, 10, Rounding.FLOOR)
    if rate <= 0:
        return rate, headroom
    return (rate * confidence * headroom).quantize(
        Decimal("1e-10"), rounding="ROUND_FLOOR"
    ), headroom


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
            short_sale=bool(sub.short_sale),
            financing_rate=sub.financing.rate if sub.financing else None,
            financing_interval_seconds=sub.financing.interval_seconds if sub.financing else None,
            settlement_currency=sub.settlement_currency,
            settlement_required=policy.settlement_required,
            fx_bid=sub.fx_quote.bid if sub.fx_quote else None,
            fx_ask=sub.fx_quote.ask if sub.fx_quote else None,
        ),
        schedules.for_venue(sub.venue_id),
    )

    reasons: list[models.ReasonCode] = []

    def reason(code: models.ReasonCode) -> None:
        if code not in reasons:
            reasons.append(code)

    code = D.PROPOSED
    stale = False
    mid = (
        (quote.bid + quote.ask) / 2
        if quote is not None and quote.bid is not None and quote.ask is not None
        else None
    )
    breaches = _size_breaches(sub, mid)
    if sub.expiry_time <= now:
        code = D.EXPIRED
        reason(R.EXPIRED)
    elif eligibility == "INELIGIBLE" or breaches:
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
        if sub.fx_quote is not None and sub.settlement_currency not in (None, currency):
            fx_age = now - sub.fx_quote.as_of
            # A recorded rate is not a live quote: the ledger says when it is too old.
            too_old = (
                bool(sub.fx_quote.stale)
                if sub.fx_quote.basis is not None and sub.fx_quote.basis.value == "RECORDED_RATE"
                else fx_age > timedelta(seconds=policy.max_quote_age_seconds)
            )
            if too_old or fx_age < -CLOCK_SKEW:
                stale = True
                reason(R.STALE_DATA)
        if (
            policy.inventory_required
            and sub.side is models.Side.SELL
            and not sub.short_sale
            and sub.available_quantity is None
        ):
            # A sale has to show the holding it sells from, or say that it is a short sale.
            absent("available_quantity")
            reason(R.INCOMPLETE_EVIDENCE)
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
    score: dict[str, Any] | None = None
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
            if (
                policy.scored
                and sub.confidence is not None
                and participation is not None
                and cost.notional.amount > 0
            ):
                favourable = forecast.high if direction > 0 else forecast.low
                points = (("ADVERSE", adverse), ("EXPECTED", forecast.expected), ("FAVOURABLE", favourable))  # fmt: skip
                scenarios = []
                for name, price in points:
                    left = (
                        _money((price - reference) * direction * units, currency, Rounding.FLOOR)
                        - cost.total
                    )
                    scenarios.append(
                        {
                            "name": name,
                            "price": format_decimal(price),
                            "net_edge": left.to_wire(),
                            "net_edge_rate": format_decimal(
                                divide(left.amount, cost.notional.amount, 10, Rounding.FLOOR)
                            ),
                        }
                    )
                figure, headroom = score_of(
                    conservative=conservative.amount,
                    notional=cost.notional.amount,
                    confidence=sub.confidence,
                    participation=participation,
                    max_participation=policy.max_participation,
                )
                score = {
                    "version": SCORE_VERSION,
                    "score": format_decimal(figure),
                    "scenarios": scenarios,
                    "confidence": format_decimal(sub.confidence),
                    "liquidity_headroom": format(headroom.normalize(), "f"),
                    "statement": SCORE_STATEMENT,
                }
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
        "short_sale": sub.short_sale,
        "available_quantity": _decimal_text(sub.available_quantity),
        "financing": sub.financing.to_wire() if sub.financing else None,
        "settlement_currency": sub.settlement_currency,
        "fx_quote": sub.fx_quote.to_wire() if sub.fx_quote else None,
        "venue_precision": sub.venue_precision.to_wire() if sub.venue_precision else None,
        "size_breaches": breaches or None,
        "cost_coverage": list(cost.coverage) if cost.available and cost.coverage else None,
        "opportunity_score": score,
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
    # A field added later is not carried when it has nothing to say, so a candidate without
    # it reads exactly as it always has and an old record replays to the same hash.
    for name in _LATER_FIELDS:
        if candidate.get(name) is None:
            candidate.pop(name, None)
    costs = candidate.get("cost_breakdown")
    if costs is not None and costs.get("execution_failure") is None:
        costs.pop("execution_failure", None)  # a line only later schedules have
    conversion = candidate.get("fx_quote")
    if conversion is not None:
        for name in ("basis", "fx_rate_id", "origin", "stale"):  # only a recorded rate has them
            if conversion.get(name) is None:
                conversion.pop(name, None)
    candidate["candidate_hash"] = candidate_hash(candidate)
    return Evaluation(candidate, cost, policy)


def rank(candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Proposed candidates, best first: conservative net edge per unit of notional.

    Candidates in different currencies are comparable because the measure is a ratio.
    Declined candidates are not ranked: there is nothing to choose between.
    """

    def score(candidate: Mapping[str, Any]) -> Decimal:
        scored = candidate.get("opportunity_score")
        if scored:
            return Decimal(scored["score"])
        edge = Decimal(candidate["conservative_net_edge"]["amount"])
        return edge / Decimal(candidate["liquidity_snapshot"]["notional"])

    proposed = [
        c
        for c in candidates
        if c["decision_code"] == D.PROPOSED.value and c.get("conservative_net_edge")
    ]
    return sorted(proposed, key=lambda c: (-score(c), str(c["candidate_id"])))
