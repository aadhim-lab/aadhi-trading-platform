"""Walk-forward testing, the baseline comparison and the research gate."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest.costs import COST_MODELS
from aadhi_research.backtest.gate import GATE_VERSION, assess
from aadhi_research.backtest.runner import BacktestError, Inputs, dataset_hash, execute
from aadhi_research.strategy.sdk import Bar
from aadhi_research.strategy.spec import parse_spec

from .conftest import TREND_SPEC, D, make_bars, rules_for

INS = "ins_" + "0" * 26
V = models.BacktestVerdict
pytestmark = [pytest.mark.req("V3-08.05", "V3-25.02"), pytest.mark.at("AT-04", "AT-14")]


def inputs(bars: list[Bar], *, mode: str = "WALK_FORWARD", folds: int | None = 4, spec: dict[str, Any] | None = None, seed: int = 0, cost: str = "in-equity-delivery-v1") -> Inputs:  # fmt: skip
    return Inputs(
        spec=parse_spec({"kind": "TREND_FOLLOWING", **(spec or TREND_SPEC)}),
        rules={INS: rules_for(INS)}, bars={INS: bars}, currency="INR",
        initial_capital=D(1_000_000), cost=COST_MODELS[cost], mode=mode,
        folds=folds if mode == "WALK_FORWARD" else None, seed=seed,
        start=bars[0].start, end=bars[-1].start + timedelta(days=1),
    )  # fmt: skip


def test_walk_forward_windows_follow_each_other_and_training_never_overlaps_its_test() -> None:
    """Each test window starts where its training window ends, and the next one where it stops."""
    bars = make_bars(900)
    outcome = execute(inputs(bars))
    assert [fold.fold for fold in outcome.folds] == [1, 2, 3, 4]
    for fold in outcome.folds:
        assert fold.train_from == bars[0].start and fold.train_to == fold.test_from < fold.test_to
        assert fold.combinations_tried == 3
        assert fold.chosen_parameters["params.indicators.fast.period"] in (5, 10, 15)
    for earlier, later in zip(outcome.folds, outcome.folds[1:], strict=False):
        assert earlier.test_to == later.test_from
    assert outcome.out_of_sample is not None and outcome.segment == "OUT_OF_SAMPLE"
    assert outcome.out_of_sample.from_ == outcome.folds[0].test_from
    assert outcome.points[0].at == outcome.folds[0].test_from  # the curve shows unseen data only


def test_parameters_are_chosen_without_sight_of_the_window_they_are_tested_on() -> None:
    """Rewrite the prices of the last test window: every earlier choice and result stays put."""
    bars = make_bars(900)
    first = execute(inputs(bars))
    cut = first.folds[-1].test_from
    rewritten = [b if b.start < cut else Bar(b.start, b.open * 3, b.high * 3, b.low * 3, b.close * 3, b.volume) for b in bars]  # fmt: skip
    second = execute(inputs(rewritten))
    for before, after in zip(first.folds[:-1], second.folds[:-1], strict=True):
        assert before == after
    assert first.folds[-1].chosen_parameters == second.folds[-1].chosen_parameters
    assert first.folds[-1].train == second.folds[-1].train
    assert first.folds[-1].test != second.folds[-1].test


def test_out_of_sample_money_is_carried_from_one_test_window_to_the_next() -> None:
    outcome = execute(inputs(make_bars(900)))
    assert outcome.out_of_sample is not None
    total = sum((fold.test.net_pnl.amount for fold in outcome.folds), Decimal(0))
    assert outcome.out_of_sample.net_pnl.amount == total
    assert outcome.out_of_sample.trades == sum(fold.test.trades for fold in outcome.folds)
    assert outcome.out_of_sample.final_equity.amount == D(1_000_000) + total  # type: ignore[union-attr]


@pytest.mark.req("V3-13.06")
def test_the_same_inputs_give_the_same_result_bit_for_bit() -> None:
    bars = make_bars(600, seed=11)
    first, second = execute(inputs(bars, seed=7)), execute(inputs(bars, seed=7))
    assert first.result_hash("f" * 64) == second.result_hash("f" * 64)
    assert first.in_sample == second.in_sample and first.points == second.points
    other_seed = execute(inputs(bars, seed=8))
    assert other_seed.out_of_sample.net_pnl == first.out_of_sample.net_pnl  # type: ignore[union-attr]
    assert other_seed.out_of_sample.return_low_pct != first.out_of_sample.return_low_pct  # type: ignore[union-attr]
    sources = {INS: "SYNTHETIC"}
    assert dataset_hash({INS: bars}, "1d", sources) == dataset_hash(
        {INS: list(bars)}, "1d", sources
    )
    assert dataset_hash({INS: bars}, "1d", sources) != dataset_hash({INS: bars[:-1]}, "1d", sources)
    assert dataset_hash({INS: bars}, "1d", sources) != dataset_hash({INS: bars}, "1h", sources)


def test_figures_are_after_costs_and_come_with_the_baseline_a_range_and_a_stress_run() -> None:
    outcome = execute(inputs(make_bars(900), mode="SINGLE"))
    m = outcome.in_sample
    assert m.net_pnl.amount == m.gross_pnl.amount - m.total_costs.amount
    assert m.total_costs.amount > 0 and m.cost_breakdown is not None
    parts = m.cost_breakdown
    assert parts.total == sum(
        (parts.brokerage, parts.exchange_fees, parts.taxes, parts.stamp_duty, parts.regulatory_fees, parts.spread, parts.slippage),  # type: ignore[arg-type]
        Decimal(0),
    )  # fmt: skip
    assert parts.fee_schedule_version == "in-equity-delivery-v1"
    assert m.benchmark_return_pct is not None and m.cash_return_pct == 0
    assert m.return_low_pct is not None and m.return_high_pct is not None
    assert m.return_low_pct <= m.return_high_pct
    assert m.stressed_net_pnl is not None and m.stressed_net_pnl.amount < m.net_pnl.amount
    assert m.max_drawdown_pct >= 0 and 0 <= (m.exposure_pct or 0) <= 100
    assert outcome.out_of_sample is None and outcome.assessment.judged_on == "IN_SAMPLE_ONLY"


def test_too_little_history_is_refused_with_a_reason() -> None:
    with pytest.raises(BacktestError, match="at least 20"):
        execute(inputs(make_bars(12), mode="SINGLE"))
    with pytest.raises(BacktestError, match="cannot be cut into 11 windows"):
        execute(inputs(make_bars(100), folds=10))


def metrics(**overrides: Any) -> models.BacktestMetrics:
    money = {"amount": "1000", "currency": "INR"}
    values: dict[str, Any] = {
        "net_pnl": money, "gross_pnl": money, "total_costs": money, "max_drawdown_pct": "5",
        "trades": 80, "bars": 400, "return_pct": "12", "benchmark_return_pct": "6",
        "cash_return_pct": "0", "sharpe": "1.1", "benchmark_sharpe": "0.6", "return_low_pct": "2",
        "return_high_pct": "25", "stressed_net_pnl": {"amount": "400", "currency": "INR"},
    }  # fmt: skip
    values.update(overrides)
    return models.BacktestMetrics.model_validate(values)


@pytest.mark.req("V3-25.08")
def test_the_gate_passes_only_when_every_check_holds() -> None:
    """Out-of-sample, after costs, ahead of cash and of buy and hold, robust to doubled
    costs, with a range that stays above zero."""
    verdict = assess(metrics(), metrics())
    assert verdict.verdict is V.PASSES_RESEARCH_GATE and verdict.reasons == []
    assert verdict.gate_version == GATE_VERSION
    assert "not a forecast of profit" in verdict.plain_reason


@pytest.mark.req("V3-25.08")
@pytest.mark.parametrize(
    ("change", "verdict", "reason"),
    [
        ({"return_pct": "-1"}, V.NOT_PROFITABLE_AFTER_COSTS, "NOT_PROFITABLE_AFTER_COSTS"),
        ({"return_pct": "0"}, V.NOT_PROFITABLE_AFTER_COSTS, "NOT_PROFITABLE_AFTER_COSTS"),
        ({"benchmark_return_pct": "30", "benchmark_sharpe": "1.5"}, V.BASELINE_STRONGER, "BASELINE_STRONGER"),
        ({"stressed_net_pnl": {"amount": "-5", "currency": "INR"}}, V.COST_FRAGILE, "COST_FRAGILE"),
        ({"stressed_net_pnl": None}, V.COST_FRAGILE, "COST_FRAGILE"),
        ({"trades": 12}, V.NOT_ENOUGH_EVIDENCE, "TOO_FEW_TRADES"),
        ({"bars": 40}, V.NOT_ENOUGH_EVIDENCE, "TOO_SHORT"),
        ({"return_low_pct": "-3"}, V.NOT_ENOUGH_EVIDENCE, "UNCERTAIN"),
        ({"return_low_pct": None}, V.NOT_ENOUGH_EVIDENCE, "UNCERTAIN"),
    ],
)  # fmt: skip
def test_the_gate_rejects_inadequate_evidence(change: dict[str, Any], verdict: V, reason: str) -> None:  # fmt: skip
    """One failed check is enough, and it is named."""
    result = assess(metrics(), metrics(**change))
    assert result.verdict is verdict and reason in result.reasons


@pytest.mark.req("V3-25.08")
def test_the_gate_never_passes_a_single_run_and_flags_overfitting() -> None:
    single = assess(metrics(), None)
    assert single.verdict is V.NOT_ENOUGH_EVIDENCE and single.reasons == ["NO_OUT_OF_SAMPLE"]
    overfit = assess(metrics(return_pct="80"), metrics(return_pct="3"))
    assert overfit.verdict is V.LIKELY_OVERFIT
    better_risk = assess(metrics(), metrics(benchmark_return_pct="30", benchmark_sharpe="0.4"))
    assert (
        better_risk.beats_benchmark is True
    )  # lower return than the baseline, better for its risk


def test_a_strategy_that_only_churns_is_told_it_loses_to_costs() -> None:
    """On a flat, noisy path an always-trading rule pays costs for nothing, and the verdict says so."""
    churn = {
        "params": {
            "indicators": {"fast": {"type": "SMA", "period": 2}, "slow": {"type": "SMA", "period": 3}},
            "entry": {"left": {"indicator": "fast"}, "op": "GT", "right": {"indicator": "slow"}},
            "exit": {"left": {"indicator": "fast"}, "op": "LT", "right": {"indicator": "slow"}},
        }
    }  # fmt: skip
    outcome = execute(inputs(make_bars(500, swing=120), spec=churn))
    assert outcome.out_of_sample is not None
    assert outcome.out_of_sample.net_pnl.amount < 0 < outcome.out_of_sample.total_costs.amount
    assert outcome.assessment.verdict is V.NOT_PROFITABLE_AFTER_COSTS
