"""Post-trade learning: what trades cost, set against what VORO's cost model expects.

Cost analysis reports what an executed order cost. For each report this module works out
what VORO's current cost model would have estimated for the same trade, one way, and keeps
the two side by side. Over a window the differences are summarised per cohort (venue,
instrument class, currency and cost model version) with their uncertainty, and a fixed,
versioned rule says whether the model has drifted.

Nothing here changes a rate. A summary is evidence for a person to review; new rates are a
new schedule version, written, reviewed and released like any other change (Version 3.0
sections 9.21 and 28.11).

What is compared:

- explicit costs (brokerage, exchange fees, taxes, stamp duty, regulatory and depository
  charges): the fees recorded with the fills against the model's figure for the same side
  and turnover. A report whose costs were themselves estimated from a schedule is not an
  observation of anything and is left out of this comparison.
- slippage: the measured arrival slippage against the model's base slippage rate. The
  report does not carry the book at arrival, so the model's spread and size terms cannot
  be recomputed and are not in the expected figure. This is said with every summary.
- failure: the share of the intended quantity that was not executed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Final

from aadhi_research.voro.costs import Schedule, ScheduleBook

__all__ = [
    "DRIFT_RULE",
    "MIN_OBSERVATIONS",
    "TOLERANCE_BPS",
    "Cohort",
    "Observation",
    "Spread",
    "Summary",
    "expected_one_way",
    "summarise",
]

DRIFT_RULE: Final = "cost-drift@1"
MIN_OBSERVATIONS: Final = 30
"""Fewer comparisons than this cannot tell a wrong model from chance."""
TOLERANCE_BPS: Final = Decimal(1)
"""An average error below one basis point of turnover is not called drift."""
_Z90: Final = Decimal("1.645")
_BPS: Final = Decimal(10000)
_PLACES: Final = Decimal("0.0001")
_ZERO: Final = Decimal(0)

SLIPPAGE_NOTE: Final = (
    "Expected slippage is the model's base rate only. The report does not carry the book "
    "at arrival, so the model's spread and size terms are not in the expected figure."
)


@dataclass(frozen=True, slots=True)
class Cohort:
    venue_id: str
    asset_class: str
    currency: str


@dataclass(frozen=True, slots=True)
class Observation:
    """One executed order as cost analysis reported it, with the model's figure beside it.
    Holds no account, order or person: only what the comparison needs."""

    cohort: Cohort
    side: str
    turnover: Decimal
    executed_at: datetime
    cost_model_version: str | None
    expected_explicit: Decimal | None
    actual_explicit: Decimal | None
    expected_slippage: Decimal | None
    actual_slippage: Decimal | None
    intended_quantity: Decimal | None
    executed_quantity: Decimal
    simulated: bool


@dataclass(frozen=True, slots=True)
class Spread:
    """An average with its 90 % range, in basis points of turnover."""

    observations: int
    mean: Decimal | None
    low: Decimal | None
    high: Decimal | None


@dataclass(frozen=True, slots=True)
class Summary:
    cohort: Cohort
    cost_model_version: str | None
    observations: int
    turnover: Decimal
    expected_explicit: Decimal
    actual_explicit: Decimal
    explicit_error_bps: Spread
    expected_slippage_bps: Decimal | None
    actual_slippage_bps: Spread
    fill_rate: Decimal | None
    drift: str
    drift_reasons: tuple[str, ...]
    simulated: bool


def expected_one_way(
    schedule: Schedule | None, *, side: str, turnover: Decimal, asset_class: str, currency: str
) -> tuple[str | None, Decimal | None, Decimal | None]:
    """The model's version, explicit costs and base slippage for one order of ``turnover``.
    All three are None when no schedule covers the trade: nothing is assumed in its place."""
    if schedule is None or not schedule.covers(asset_class, currency) or turnover <= 0:
        return None, None, None
    explicit = sum(schedule.explicit_costs([side], turnover).values(), _ZERO)
    return schedule.version, explicit, turnover * schedule.slippage_base_rate


def model_for(venue_id: str) -> Schedule | None:
    return ScheduleBook().for_venue(venue_id)


def _bps(amount: Decimal, turnover: Decimal) -> Decimal:
    return amount / turnover * _BPS


def _spread(values: Sequence[Decimal]) -> Spread:
    n = len(values)
    if n == 0:
        return Spread(0, None, None, None)
    with localcontext() as context:
        context.prec = 34
        mean = sum(values, _ZERO) / n
        if n == 1:
            return Spread(1, mean.quantize(_PLACES), None, None)
        variance = sum(((v - mean) ** 2 for v in values), _ZERO) / (n - 1)
        half = _Z90 * (variance / n).sqrt()
        return Spread(
            n, mean.quantize(_PLACES), (mean - half).quantize(_PLACES), (mean + half).quantize(_PLACES)
        )  # fmt: skip


def _drift(explicit: Spread, model: str | None) -> tuple[str, tuple[str, ...]]:
    if model is None:
        return "NO_MODEL", ("NO_FEE_SCHEDULE",)
    if explicit.observations < MIN_OBSERVATIONS or explicit.low is None or explicit.high is None:
        return "NOT_ENOUGH_DATA", ("TOO_FEW_OBSERVATIONS",)
    assert explicit.mean is not None
    excludes_zero = explicit.low > 0 or explicit.high < 0
    if excludes_zero and abs(explicit.mean) >= TOLERANCE_BPS:
        return "DRIFT", ("MODEL_TOO_LOW" if explicit.mean > 0 else "MODEL_TOO_HIGH",)
    return "WITHIN_RANGE", ()


def summarise(observations: Iterable[Observation]) -> list[Summary]:
    """One summary per cohort and cost model version, in a stable order."""
    groups: dict[tuple[Cohort, str | None], list[Observation]] = {}
    for observation in observations:
        if observation.turnover <= 0:
            continue
        groups.setdefault((observation.cohort, observation.cost_model_version), []).append(
            observation
        )
    summaries: list[Summary] = []
    for (cohort, model), group in sorted(
        groups.items(),
        key=lambda item: (
            item[0][0].venue_id,
            item[0][0].asset_class,
            item[0][0].currency,
            item[0][1] or "",
        ),
    ):
        # (actual, expected, turnover) for the orders whose fees were recorded.
        compared = [
            (o.actual_explicit, o.expected_explicit, o.turnover)
            for o in group
            if o.actual_explicit is not None and o.expected_explicit is not None
        ]
        explicit = _spread(
            [_bps(actual - expected, turnover) for actual, expected, turnover in compared]
        )
        slipped = [
            _bps(o.actual_slippage, o.turnover) for o in group if o.actual_slippage is not None
        ]
        expected_slippage = [
            _bps(o.expected_slippage, o.turnover) for o in group if o.expected_slippage is not None
        ]
        intended = [
            (o.executed_quantity, o.intended_quantity)
            for o in group
            if o.intended_quantity is not None and o.intended_quantity > 0
        ]
        fill_rate = (
            (
                sum((done for done, _ in intended), _ZERO)
                / sum((asked for _, asked in intended), _ZERO)
            ).quantize(_PLACES)
            if intended
            else None
        )
        drift, reasons = _drift(explicit, model)
        summaries.append(
            Summary(
                cohort=cohort,
                cost_model_version=model,
                observations=len(group),
                turnover=sum((o.turnover for o in group), _ZERO),
                expected_explicit=sum((expected for _, expected, _ in compared), _ZERO),
                actual_explicit=sum((actual for actual, _, _ in compared), _ZERO),
                explicit_error_bps=explicit,
                expected_slippage_bps=(
                    (sum(expected_slippage, _ZERO) / len(expected_slippage)).quantize(_PLACES)
                    if expected_slippage
                    else None
                ),
                actual_slippage_bps=_spread(slipped),
                fill_rate=fill_rate,
                drift=drift,
                drift_reasons=reasons,
                simulated=all(o.simulated for o in group),
            )
        )
    return summaries
