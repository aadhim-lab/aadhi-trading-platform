"""Comparing two versions of a strategy for a reviewer.

Three things, all worked out by fixed rules and none by a model: which values of the
specification differ, what each version's tests showed, and cues for what to look at
first. A cue points at something; it never says a version is better, and nothing here
says a strategy is or will be profitable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

from aadhi_contracts import models

from aadhi_research import marks
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.spec import StrategySpec, tuning_combinations

__all__ = ["CUES", "changes", "compare", "evidence"]

CUES: Final = {
    "STOP_REMOVED": "The later version has no stop-loss where the earlier one had one.",
    "STOP_WIDENED": "The later version lets a position lose more before the stop closes it.",
    "TRAILING_STOP_REMOVED": "The later version has no trailing stop where the earlier one had one.",
    "LARGEST_LOSS_RAISED": "The later version may be allowed a larger loss than the earlier one.",
    "MARKET_CHANGED": "The later version is written for another market.",
    "INTERVAL_CHANGED": "The candle size changed, so the two versions do not trade on the same bars.",
    "MORE_TUNING": "The later version lets a walk-forward test choose between more parameter combinations, which makes a good-looking result easier to find by chance.",
    "LATER_VERSION_UNTESTED": "The later version has no successful backtest.",
    "NO_OUT_OF_SAMPLE": "The later version was only tested on data it may have been shaped on. Run a walk-forward test.",
    "GATE_NOT_PASSED": "The later version's newest test did not pass the research gate.",
    "RESULTS_NOT_COMPARABLE": "The two versions were tested on different instruments, periods, capital, cost models or modes, so their figures cannot be set against each other.",
    "NOT_EVALUATED_ON_HELD_OUT_DATA": "The later version has no locked evaluation on held-out data.",
}  # fmt: skip


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, separators=(",", ":"))  # fmt: skip


def _leaves(tree: Any, prefix: str = "") -> dict[str, str]:
    """Every value of a specification by its dotted path. Lists are one value."""
    if isinstance(tree, Mapping):
        out: dict[str, str] = {}
        for key in tree:
            out.update(_leaves(tree[key], f"{prefix}.{key}" if prefix else str(key)))
        return out
    return {} if tree is None else {prefix: _text(tree)}


def changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[models.StrategyVersionChange]:  # fmt: skip
    """The values that differ, in path order."""
    old, new = _leaves(before), _leaves(after)
    return [
        models.StrategyVersionChange(path=path, before=old.get(path), after=new.get(path))
        for path in sorted(old.keys() | new.keys())
        if old.get(path) != new.get(path)
    ]


def _pick(runs: Sequence[models.Backtest], version_id: str) -> models.Backtest | None:
    """The newest successful backtest of the version, a walk-forward one when there is any.
    ``runs`` is newest first."""
    mine = [
        run for run in runs
        if run.request.strategy_version_id == version_id and run.status.value == "SUCCEEDED"
    ]  # fmt: skip
    return next((run for run in mine if run.out_of_sample is not None), mine[0] if mine else None)


def evidence(
    version: models.StrategyVersion,
    spec: StrategySpec,
    runs: Sequence[models.Backtest],
    evaluations: Sequence[models.ExperimentResult],
) -> tuple[models.StrategyVersionEvidence, models.Backtest | None]:
    run = _pick(runs, version.strategy_version_id)
    judged = next(
        (e for e in evaluations if e.protocol.strategy_version_id == version.strategy_version_id),
        None,
    )
    found = models.StrategyVersionEvidence(
        strategy_version_id=version.strategy_version_id,
        version=version.version,
        spec_hash=version.spec_hash,
        summary=summarise(spec),
        backtest_id=run.backtest_id if run else None,
        judged_on=run.assessment.judged_on if run and run.assessment else None,
        verdict=run.assessment.verdict if run and run.assessment else None,
        metrics=(run.out_of_sample or run.in_sample) if run else None,
        evaluation_id=judged.evaluation_id if judged else None,
        evaluation_status=judged.status.value if judged else None,
    )
    return found, run


def _same_test(first: models.Backtest | None, second: models.Backtest | None) -> bool:
    if first is None or second is None:
        return False
    a, b = first.request, second.request
    return (
        sorted(a.instrument_ids) == sorted(b.instrument_ids)
        and a.from_ == b.from_
        and first.effective_to == second.effective_to
        and a.initial_capital == b.initial_capital
        and a.cost_model_version == b.cost_model_version
        and a.mode == b.mode
        and a.walk_forward_folds == b.walk_forward_folds
    )


def compare(
    strategy_id: str,
    before: tuple[models.StrategyVersion, StrategySpec],
    after: tuple[models.StrategyVersion, StrategySpec],
    runs: Sequence[models.Backtest],
    evaluations: Sequence[models.ExperimentResult],
) -> models.StrategyVersionComparison:
    """``runs`` and ``evaluations`` are the strategy's own, newest first."""
    old, old_run = evidence(*before, runs, evaluations)
    new, new_run = evidence(*after, runs, evaluations)
    was, now = before[1], after[1]
    comparable = _same_test(old_run, new_run)
    cues = []
    if was.risk.stop_loss_pct is not None and now.risk.stop_loss_pct is None:
        cues.append("STOP_REMOVED")
    elif was.risk.stop_loss_pct is not None and now.risk.stop_loss_pct is not None and now.risk.stop_loss_pct > was.risk.stop_loss_pct:  # fmt: skip
        cues.append("STOP_WIDENED")
    if was.risk.trailing_stop_pct is not None and now.risk.trailing_stop_pct is None:
        cues.append("TRAILING_STOP_REMOVED")
    if was.goal is not None and now.goal is not None:
        if now.goal.market is not was.goal.market:
            cues.append("MARKET_CHANGED")
        elif now.goal.max_loss.currency == was.goal.max_loss.currency and now.goal.max_loss.amount > was.goal.max_loss.amount:  # fmt: skip
            cues.append("LARGEST_LOSS_RAISED")
    if was.interval != now.interval:
        cues.append("INTERVAL_CHANGED")
    if len(tuning_combinations(now)) > len(tuning_combinations(was)):
        cues.append("MORE_TUNING")
    if new_run is None:
        cues.append("LATER_VERSION_UNTESTED")
    else:
        if new_run.out_of_sample is None:
            cues.append("NO_OUT_OF_SAMPLE")
        if new.verdict is not models.BacktestVerdict.PASSES_RESEARCH_GATE:
            cues.append("GATE_NOT_PASSED")
        if old_run is not None and not comparable:
            cues.append("RESULTS_NOT_COMPARABLE")
    if new.evaluation_id is None:
        cues.append("NOT_EVALUATED_ON_HELD_OUT_DATA")
    return models.StrategyVersionComparison.model_validate(
        {
            "strategy_id": strategy_id,
            "sharing_notice": marks.line(old_run, new_run),
            "from": old,
            "to": new,
            "changes": changes(before[0].spec, after[0].spec),
            "review_cues": [models.StrategyReviewCue(code=code, text=CUES[code]) for code in cues],
            "results_comparable": comparable,
            "simulated": True,
        }
    )
