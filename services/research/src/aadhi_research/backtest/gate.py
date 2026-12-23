"""The research gate: what a backtest result is allowed to claim.

Version 3.0 section 25.1 (G1): compare with a fixed simple baseline and with holding cash
over the same period, after realistic costs, and do not promote when the evidence is
uncertain or the baseline is stronger. The gate is deliberately hard to pass. Passing it
means "worth testing on paper", never "will be profitable".

The thresholds are fixed here, before any result is seen, and carry a version. Changing
one means a new version.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from aadhi_contracts import models

__all__ = ["GATE_VERSION", "assess"]

GATE_VERSION: Final = "research-gate@1"
MIN_FILLS: Final = 30
MIN_BARS: Final = 60
OVERFIT_KEEP: Final = Decimal("0.25")
"""Out-of-sample must keep at least this share of the in-sample return per bar."""

V = models.BacktestVerdict

_TEXT: Final = {
    "NOT_PROFITABLE_AFTER_COSTS": "After costs the strategy did not beat leaving the money in cash.",
    "BASELINE_STRONGER": "Simply buying and holding did at least as well over the same period, for no more risk.",
    "COST_FRAGILE": "The result turns into a loss when costs are doubled, so it depends on costs being exactly as assumed.",
    "LIKELY_OVERFIT": "The strategy did far worse on data it was not tuned on than on the data it was tuned on.",
    "NO_OUT_OF_SAMPLE": "This was a single run over data the strategy may have been shaped on. Run a walk-forward test to get out-of-sample evidence.",
    "TOO_FEW_TRADES": f"Fewer than {MIN_FILLS} trades: too few to tell skill from luck.",
    "TOO_SHORT": f"Fewer than {MIN_BARS} bars were tested.",
    "UNCERTAIN": "The range of likely results includes a loss.",
}
_ORDER: Final = (
    ("NOT_PROFITABLE_AFTER_COSTS", V.NOT_PROFITABLE_AFTER_COSTS),
    ("BASELINE_STRONGER", V.BASELINE_STRONGER),
    ("COST_FRAGILE", V.COST_FRAGILE),
    ("LIKELY_OVERFIT", V.LIKELY_OVERFIT),
    ("NO_OUT_OF_SAMPLE", V.NOT_ENOUGH_EVIDENCE),
    ("TOO_FEW_TRADES", V.NOT_ENOUGH_EVIDENCE),
    ("TOO_SHORT", V.NOT_ENOUGH_EVIDENCE),
    ("UNCERTAIN", V.NOT_ENOUGH_EVIDENCE),
)
_CAVEAT: Final = " A backtest is a research estimate in simulation, not a forecast of profit."


def assess(
    in_sample: models.BacktestMetrics, out_of_sample: models.BacktestMetrics | None
) -> models.BacktestAssessment:
    judged = out_of_sample or in_sample
    reasons: set[str] = set()
    result = judged.return_pct or Decimal(0)
    cash = judged.cash_return_pct or Decimal(0)
    beats_cash = result > cash
    if not beats_cash:
        reasons.add("NOT_PROFITABLE_AFTER_COSTS")
    beats_benchmark: bool | None = None
    if judged.benchmark_return_pct is not None:
        better_return = result > judged.benchmark_return_pct
        better_risk = (
            judged.sharpe is not None
            and judged.benchmark_sharpe is not None
            and judged.sharpe > judged.benchmark_sharpe
        )
        beats_benchmark = better_return or better_risk
        if not beats_benchmark:
            reasons.add("BASELINE_STRONGER")
    if judged.stressed_net_pnl is None or judged.stressed_net_pnl.amount <= 0:
        reasons.add("COST_FRAGILE")
    if out_of_sample is None:
        reasons.add("NO_OUT_OF_SAMPLE")
    elif in_sample.bars and out_of_sample.bars and (in_sample.return_pct or 0) > 0:
        tuned = (in_sample.return_pct or Decimal(0)) / in_sample.bars
        fresh = result / out_of_sample.bars
        if fresh < tuned * OVERFIT_KEEP:
            reasons.add("LIKELY_OVERFIT")
    if judged.trades < MIN_FILLS:
        reasons.add("TOO_FEW_TRADES")
    if (judged.bars or 0) < MIN_BARS:
        reasons.add("TOO_SHORT")
    if judged.return_low_pct is None or judged.return_low_pct <= 0:
        reasons.add("UNCERTAIN")

    ordered = [code for code, _ in _ORDER if code in reasons]
    if not ordered:
        verdict = V.PASSES_RESEARCH_GATE
        plain = (
            "On data it was not tuned on, and after costs, the strategy beat both cash and "
            "buy and hold, held up when costs were doubled, and the range of likely results "
            "stayed above zero. It may go on to paper trading review."
        )
    else:
        verdict = dict(_ORDER)[ordered[0]]
        plain = " ".join(_TEXT[code] for code in ordered)
    return models.BacktestAssessment(
        verdict=verdict,
        reasons=ordered,
        plain_reason=plain + _CAVEAT,
        judged_on="OUT_OF_SAMPLE" if out_of_sample is not None else "IN_SAMPLE_ONLY",
        beats_cash=beats_cash,
        beats_benchmark=beats_benchmark,
        gate_version=GATE_VERSION,
    )
