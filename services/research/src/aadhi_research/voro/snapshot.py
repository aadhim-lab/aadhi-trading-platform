"""The frozen copy of what a decision was based on (decision record 0054).

Before VORO decides, everything it is about to use is written down once: the candidate with
its served quote and forecast, the tested trades behind that forecast, every value of the
policy and the cost schedule's version. The copy is stored under the hash of its content,
before anything is signed. The candidate carries that hash as ``feature_snapshot_id``, so
the first signed event of the decision vouches for the copy.

The trades are a content of their own. A strategy's signals share them, so they are stored
once however many decisions they serve.

``check`` reads a copy the other way round: the content against its hash, the hash against
the signed record, the inputs against the signed candidate, and the trades against the
forecast. A name that a strategy gave its own data is kept as it was sent; VORO has not
seen that data and says nothing about it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.canonical import sha256_hex

from aadhi_research.voro import forecast
from aadhi_research.voro.policy import VoroPolicy

__all__ = ["PREFIX", "SCHEMA_VERSION", "Frozen", "check", "content_hash_of", "freeze"]

Record = dict[str, Any]
SCHEMA_VERSION: Final = "feature-snapshot@1"
PREFIX: Final = "features:"
_SAME_IN_BOTH: Final = (
    "strategy_version", "side", "quantity", "asset_class", "currency", "quote", "forecast_range",
    "confidence", "calibration_ref", "model_version", "funding_rate", "funding_interval_seconds",
    "source_signal_id", "benchmark_ref", "feature_pipeline_hash", "original_model_output_ref",
    "observation_time", "expiry_time", "mode",
)  # fmt: skip
"""Inputs the signed candidate repeats word for word. ``_inputs_agree`` compares the rest."""


@dataclass(frozen=True, slots=True)
class Frozen:
    snapshot_id: str
    contents: dict[str, Record]
    """Every content to store, by its hash."""


def content_hash_of(snapshot_id: str | None) -> str | None:
    """The hash in a ``feature_snapshot_id``; None for a name that is not a frozen copy."""
    if snapshot_id is None or not snapshot_id.startswith(PREFIX):
        return None
    return snapshot_id.removeprefix(PREFIX)


def _missing(
    sub: models.OpportunitySubmission,
    trades: models.BacktestTrades | None,
    named: Sequence[Mapping[str, Any]],
) -> list[Record]:
    """What the decision itself ``named`` as absent, then what it had no occasion to ask for:
    an expired candidate is declined before its quote is looked at."""
    quote, eligibility = sub.quote, sub.eligibility_status
    known = None if eligibility is None or eligibility.value == "UNKNOWN" else eligibility
    held = {
        "quote": quote,
        "quote.bid": quote and quote.bid,
        "quote.ask": quote and quote.ask,
        "quote.bid_size": quote and quote.bid_size,
        "quote.ask_size": quote and quote.ask_size,
        "forecast_range": sub.forecast_range,
        "confidence": sub.confidence,
        "eligibility_status": known,
        "tested_trades": trades,
    }
    absent = [name for name, value in held.items() if value is None]
    if quote is None:  # one absence, not five
        absent = [name for name in absent if not name.startswith("quote.")]
    already = {absence["field"] for absence in named}
    return [dict(absence) for absence in named] + [
        {"field": name, "reason": "NOT_PROVIDED"} for name in absent if name not in already
    ]


def freeze(
    sub: models.OpportunitySubmission,
    *,
    tenant_id: str,
    candidate_id: str,
    decision_id: str,
    now: datetime,
    policy: VoroPolicy,
    cost_schedule_version: str | None,
    absences: Sequence[Mapping[str, Any]],
    trades: models.BacktestTrades | None,
) -> Frozen:
    """The copy for one candidate. ``trades`` are those its forecast was derived from, and
    no others; None when the forecast came with the candidate. ``cost_schedule_version`` and
    ``absences`` are the decision's own: a venue's schedule may not cover the trade."""
    contents: dict[str, Record] = {}
    tested: str | None = None
    if trades is not None:
        kept = trades.to_wire()
        tested = sha256_hex(kept)
        contents[tested] = kept
    snapshot = models.FeatureSnapshot.model_validate(
        {
            "schema_version": SCHEMA_VERSION,
            "tenant_id": tenant_id,
            "candidate_id": candidate_id,
            "decision_id": decision_id,
            "observed_at": sub.observation_time,
            "known_at": now,
            # The strategy's own name is kept beside the inputs: in them it would read as ours.
            "inputs": sub.model_copy(update={"feature_snapshot_id": None}).model_dump(),
            "source_snapshot_ref": sub.feature_snapshot_id,
            "tested_trades_hash": tested,
            "dataset_hash": trades.dataset_hash if trades is not None else None,
            "forecast_rule": forecast.RULE if trades is not None else None,
            "policy": policy.to_wire(),
            "cost_schedule_version": cost_schedule_version,
            "missing": _missing(sub, trades, absences),
            "simulated": True,
        }
    ).to_wire()
    own = sha256_hex(snapshot)
    contents[own] = snapshot
    return Frozen(f"{PREFIX}{own}", contents)


def _line(name: str, passed: bool | None, good: str, bad: str) -> Record:
    result = "NOT_APPLICABLE" if passed is None else "PASSED" if passed else "FAILED"
    return {"name": name, "result": result, "detail": bad if passed is False else good}


def _inputs_agree(snapshot: models.FeatureSnapshot, signed: Mapping[str, Any]) -> list[str]:
    candidate = models.OpportunityCandidate.model_validate(signed)
    inputs = snapshot.inputs
    differ = [n for n in _SAME_IN_BOTH if getattr(inputs, n) != getattr(candidate, n)]
    multiplier, eligibility = inputs.contract_multiplier, inputs.eligibility_status
    # The signed record names only the sources whose prices are not for sharing.
    restricted = [
        source.to_wire()
        for source in inputs.price_sources or []
        if sharing.is_restricted(source.to_wire())
    ]
    for name, frozen, recorded in (
        ("account", inputs.account_id, candidate.account_scope),
        ("instrument", [inputs.instrument_id], candidate.instrument_ids),
        ("venue", [inputs.venue_id], candidate.venue_ids),
        (
            "contract_multiplier",
            Decimal(1) if multiplier is None else multiplier,
            candidate.contract_multiplier,
        ),
        (
            "eligibility_status",
            "UNKNOWN" if eligibility is None else eligibility.value,
            candidate.eligibility_status.value,
        ),
        ("price_sources", restricted, [s.to_wire() for s in candidate.price_sources or []]),
        ("policy_version", snapshot.policy.get("version"), candidate.policy_version),
        ("cost_schedule_version", snapshot.cost_schedule_version, candidate.assumptions_id),
        ("candidate_id", snapshot.candidate_id, candidate.candidate_id),
        ("decision_id", snapshot.decision_id, candidate.decision_id),
    ):
        if frozen != recorded:
            differ.append(name)
    return differ


def _forecast_agrees(snapshot: models.FeatureSnapshot, trades: Record) -> bool:
    """Whether the frozen trades, put through the rule again, give the forecast used."""
    inputs = snapshot.inputs
    try:
        again = forecast.derive(
            models.BacktestTrades.model_validate(trades),
            instrument_id=inputs.instrument_id,
            side=inputs.side.value,
        )
    except (forecast.NoTestedForecast, ValueError):
        return False
    if (again.confidence, again.backtest_id) != (inputs.confidence, inputs.calibration_ref):
        return False
    used = inputs.forecast_range
    quote = inputs.quote
    if quote is None or quote.bid is None or quote.ask is None:
        return used is None
    prices = forecast.price_range(
        again, side=inputs.side.value, reference=(quote.bid + quote.ask) / 2
    )
    if used is None or prices is None:
        return used is None and prices is None
    return (used.low, used.expected, used.high, used.horizon_seconds) == (
        *prices,
        again.horizon_seconds,
    )


def check(
    snapshot_id: str, snapshot: Record, trades: Record | None, signed: Mapping[str, Any] | None
) -> list[Record]:
    """The four checks of a stored copy. ``signed`` is the candidate as the Passport service
    signed it, never as this service keeps it."""
    parsed = models.FeatureSnapshot.model_validate(snapshot)
    whole = (
        f"{PREFIX}{sha256_hex(snapshot)}" == snapshot_id
        and (sha256_hex(trades) if trades is not None else None) == parsed.tested_trades_hash
    )
    differ = _inputs_agree(parsed, signed) if signed is not None else ["the whole record"]
    # A forecast can be made again only by the rule that made it. A later rule says nothing
    # about an old copy, neither that it is right nor that it was changed.
    same_rule = parsed.forecast_rule == forecast.RULE
    if trades is None:
        unasked = "The forecast came with the candidate, so there are no trades to check it on."
    else:
        unasked = "The forecast was made by an earlier version of the rule, which is not run again."
    again = _forecast_agrees(parsed, trades) if trades is not None and same_rule else None
    return [
        _line(
            "CONTENT", whole,
            "The copy still has the hash it was frozen under.",
            "The copy does not have the hash it was frozen under.",
        ),
        _line(
            "SIGNED_RECORD",
            signed is not None and signed.get("feature_snapshot_id") == snapshot_id,
            "The signed record of the decision names this copy.",
            "The signed record of the decision does not name this copy.",
        ),
        _line(
            "INPUTS", not differ,
            "The copy holds the same inputs as the signed record.",
            f"The copy and the signed record differ in: {', '.join(differ)}.",
        ),
        _line(
            "FORECAST",
            again,
            unasked if again is None else "The frozen trades give the same forecast again.",
            "The frozen trades do not give the forecast that was used.",
        ),
    ]  # fmt: skip
