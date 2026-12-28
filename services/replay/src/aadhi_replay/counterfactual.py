"""Counterfactual replay: what an alternative to a recorded decision would have been.

It answers one question: had the person chosen this instead, with what was known at that
moment, what would the same rules have decided and expected? Version 3.0 section 27.3 asks
that it can never borrow from the future, so an alternative is limited to

- doing nothing (the no-trade baseline),
- the size or the side, which were the person's to choose, and
- trusting the recorded forecast *less*: a lower confidence, or a part of the expected move.

Prices, sizes shown, costs, rules and a better forecast stay as recorded. Someone who types
in a price or a forecast afterwards already knows how it went, and the answer would only
repeat that knowledge back as if it had been foresight.

An alternative is worked out only when the record itself is reproduced first. If the original
decision cannot be re-made from the record, a change to it means nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import format_decimal, models
from aadhi_research.voro import validator
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.money import Money, Rounding, divide

from aadhi_replay.engine import Recorded, ReplayOutcome, final_verdict, read_recorded
from aadhi_replay.results import COUNTERFACTUAL_LABEL

__all__ = ["ENGINE_VERSION", "FILL_MODEL", "LIMITS", "Alternative", "work_out"]

ENGINE_VERSION: Final = "counterfactual-replay@1"
FILL_MODEL: Final = "recorded-touch@1"
LIMITS: Final = (
    "It uses only what was recorded at the time of the decision. It does not say what the "
    "market did afterwards.",
    "Only the opportunity rules were run again. The risk check, the cash and the holdings of "
    "that moment were not.",
    "Filling is estimated from the size shown at the best price. Waiting time, a place in the "
    "queue and the cost of borrowing to sell are not included.",
)
_CHOICES: Final = ("quantity", "side", "confidence", "expected_move_share")


@dataclass(frozen=True, slots=True)
class Alternative:
    """A checked alternative and its hash."""

    kind: str
    quantity: Decimal | None = None
    side: str | None = None
    confidence: Decimal | None = None
    expected_move_share: Decimal | None = None

    @classmethod
    def from_request(cls, body: models.ReplayRequest) -> Alternative:
        given = body.alternative
        if given is None:
            raise ApiError.validation("A counterfactual replay needs an alternative.")
        wire = given.to_wire()
        named = [name for name in _CHOICES if wire.get(name) is not None]
        if wire["kind"] == "NO_TRADE" and named:
            raise ApiError.validation("The no-trade baseline takes no other field.")
        if wire["kind"] == "CHANGED_INPUTS" and not named:
            raise ApiError.validation("Name at least one input to change.")
        if given.quantity is not None and given.quantity <= 0:
            raise ApiError.validation("quantity must be more than zero.")
        for name in ("confidence", "expected_move_share"):
            value = getattr(given, name)
            if value is not None and not 0 <= value <= 1:
                raise ApiError.validation(f"{name} is a number between 0 and 1.")
        made = cls(
            wire["kind"],
            given.quantity,
            wire.get("side"),
            given.confidence,
            given.expected_move_share,
        )
        if body.alternative_artifact_hash not in (None, made.hash):
            raise ApiError.validation("alternative_artifact_hash is not that of the alternative.")
        return made

    def to_wire(self) -> dict[str, Any]:
        """Only what was set. Equal numbers read the same: 100 and 100.0 are one alternative."""
        wire: dict[str, Any] = {"kind": self.kind}
        for name in _CHOICES:
            value = getattr(self, name)
            if value is not None:
                wire[name] = value if isinstance(value, str) else format_decimal(value.normalize())
        return wire

    @property
    def hash(self) -> str:
        return sha256_hex(self.to_wire())


def _changes(alternative: Alternative, recorded: Recorded) -> dict[str, Any]:
    """The submission fields that differ from the record."""
    was = recorded.submission
    changes: dict[str, Any] = {}
    if alternative.quantity is not None and alternative.quantity != was.quantity:
        changes["quantity"] = format_decimal(alternative.quantity)
    if alternative.side is not None and alternative.side != was.side.value:
        changes["side"] = alternative.side
    if alternative.confidence is not None and was.confidence is not None:
        if alternative.confidence > was.confidence:
            raise ApiError.validation(
                "confidence can only be lowered from the recorded "
                f"{format_decimal(was.confidence)}. Raising it afterwards would be hindsight."
            )
        if alternative.confidence != was.confidence:
            changes["confidence"] = format_decimal(alternative.confidence)
    share, forecast = alternative.expected_move_share, was.forecast_range
    if share is not None and share != 1 and forecast is not None:
        middle = Decimal(recorded.payload["reference_price"])
        expected = middle + (forecast.expected - middle) * share
        changes["forecast_range"] = {
            **forecast.to_wire(),
            # The range stays as forecast, stretched only if the nearer figure falls outside it.
            "low": format_decimal(min(forecast.low, expected)),
            "expected": format_decimal(expected),
            "high": format_decimal(max(forecast.high, expected)),
        }
    return changes


def _fill(quote: models.QuoteSnapshot | None, side: str, quantity: Decimal) -> dict[str, Any]:
    shown = None if quote is None else quote.ask_size if side == "BUY" else quote.bid_size
    text = format_decimal(quantity)
    if not shown:
        return {
            "model": FILL_MODEL, "state": "NONE", "requested_quantity": text,
            "fillable_quantity": "0", "share_of_shown_size": None,
            "statement": "The record shows no size at the best price.",
        }  # fmt: skip
    filled = min(quantity, shown)
    return {
        "model": FILL_MODEL,
        "state": "FULL" if filled == quantity else "PARTIAL",
        "requested_quantity": text,
        "fillable_quantity": format_decimal(filled),
        "share_of_shown_size": format_decimal(divide(quantity, shown, 6, Rounding.UP)),
        "statement": f"{format_decimal(shown)} was shown at the best price at that moment.",
    }


_NO_FILL: Final[Mapping[str, Any]] = {
    "model": FILL_MODEL, "state": "NOT_NEEDED", "requested_quantity": None,
    "fillable_quantity": None, "share_of_shown_size": None,
    "statement": "The alternative was not to trade.",
}  # fmt: skip


def _total(candidate: Mapping[str, Any]) -> Money:
    costs = candidate["cost_breakdown"]
    return Money(Decimal(costs["total"]), str(costs["currency"]))


def _ends(candidate: Mapping[str, Any]) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """The forecast result after costs at the worse and at the better end of the range."""
    forecast = candidate.get("forecast_range")
    if not forecast:
        return None, None
    currency = str(candidate["currency"])
    units = Decimal(candidate["quantity"]) * Decimal(candidate["contract_multiplier"])
    signed = units if candidate["side"] == "BUY" else -units
    middle, total = Decimal(candidate["reference_price"]), _total(candidate)
    ends = [
        Money((Decimal(forecast[end]) - middle) * signed, currency).round(Rounding.FLOOR) - total
        for end in ("low", "high")
    ]
    worse, better = sorted(ends, key=lambda money: money.amount)
    return worse.to_wire(), better.to_wire()


def work_out(
    events: Sequence[Mapping[str, Any]],
    evidence: ReplayOutcome,
    alternative: Alternative,
    seed: int = 0,
) -> tuple[ReplayOutcome, dict[str, Any]]:
    """The outcome and the ``ReplayCounterfactual`` of one alternative.

    ``evidence`` is the evidence replay of the same events. Raises ``ApiError`` for an
    alternative that is no alternative to this record, or that needs hindsight.
    """
    manifest_hash = sha256_hex(
        {
            "engine": ENGINE_VERSION,
            "evidence_manifest_hash": evidence.input_manifest_hash,
            "alternative_hash": alternative.hash,
            "fill_model": FILL_MODEL,
            "seed": seed,
        }
    )
    first = events[0] if events else {}
    payload: Mapping[str, Any] = first.get("payload") or {}
    found: dict[str, Any] = {
        "alternative": alternative.to_wire(),
        "alternative_artifact_hash": alternative.hash,
        "changed": [],
        "decision_changed": None,
        "reason_codes": [],
        "as_of": first.get("event_time"),
        "policy_version": payload.get("policy_version"),
        "fee_schedule_version": payload.get("assumptions_id"),
        "benchmark_ref": payload.get("benchmark_ref"),
        "estimated_cost": None,
        "fill_estimate": dict(_NO_FILL),
        "net_edge_low": None,
        "net_edge_high": None,
        "limits": list(LIMITS),
        "label": COUNTERFACTUAL_LABEL,
        "simulated": True,
    }

    def cannot(reason: str, detail: str) -> tuple[ReplayOutcome, dict[str, Any]]:
        return (
            ReplayOutcome(
                "UNVERIFIABLE", manifest_hash, detail, unverifiable_reason=reason,
                original_decision_code=evidence.original_decision_code,
                account_scope=evidence.account_scope,
            ),
            found,
        )  # fmt: skip

    if evidence.status != "MATCHED":
        return cannot(
            evidence.unverifiable_reason or "UNVERIFIABLE",
            f"No alternative was worked out, because the record itself does not hold: {evidence.detail}",
        )

    original = evidence.original_decision_code
    if alternative.kind == "NO_TRADE":
        zero = Money(Decimal(0), str(payload["currency"])).to_wire()
        found |= {
            "changed": ["trade"],
            "decision_changed": original == "PROPOSED",
            "estimated_cost": zero,
            "net_edge_low": zero,
            "net_edge_high": zero,
        }
        outcome = ReplayOutcome(
            "MATCHED", manifest_hash,
            "The record was reproduced. Doing nothing costs nothing and expects nothing.",
            original_decision_code=original, replayed_decision_code="NO_TRADE",
            account_scope=evidence.account_scope,
            replayed={"currency": payload["currency"], "gross_edge": zero, "net_edge": zero, "conservative_net_edge": zero},
        )  # fmt: skip
        return outcome, found

    recorded = read_recorded(events)
    assert isinstance(recorded, Recorded)  # it was reproduced a moment ago
    was = recorded.submission
    if alternative.confidence is not None and was.confidence is None:
        return cannot("NOT_PROVIDED", "The record holds no confidence to lower.")
    if alternative.expected_move_share is not None and (
        was.forecast_range is None or payload.get("reference_price") is None
    ):
        return cannot("NOT_PROVIDED", "The record holds no forecast and price to scale.")
    changes = _changes(alternative, recorded)
    if not changes:
        raise ApiError.validation("The alternative is the same as what was recorded.")
    candidate = recorded.evaluate(changes)
    found["changed"] = sorted(changes)
    if candidate.get("cost_breakdown") is None:
        lacking = ", ".join(str(item["field"]) for item in candidate["absences"])
        return cannot(
            "NOT_PROVIDED", f"The record lacks what the estimate needs: {lacking or 'costs'}."
        )

    attestation = validator.attest(candidate, recorded.policy, recorded.decided_at)
    code, reasons = final_verdict(candidate, attestation)
    worse, better = _ends(candidate)
    found |= {
        "decision_changed": code != original,
        "reason_codes": reasons,
        "estimated_cost": _total(candidate).to_wire(),
        "fill_estimate": _fill(was.quote, candidate["side"], Decimal(candidate["quantity"])),
        "net_edge_low": worse,
        "net_edge_high": better,
    }
    said = "decide the same" if code == original else "decide otherwise"
    outcome = ReplayOutcome(
        "MATCHED", manifest_hash,
        f"The record was reproduced. With the change, the same rules {said}.",
        original_decision_code=original, replayed_decision_code=code,
        account_scope=evidence.account_scope, replayed=candidate,
    )  # fmt: skip
    return outcome, found
