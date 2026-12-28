"""One backtest from loaded data to a finished result.

``SINGLE`` runs the strategy once over the whole period. That shows how the rules behave,
and it is all in-sample: the result cannot pass the research gate.

``WALK_FORWARD`` cuts the period into equal parts. For each step the tunable values are
chosen on everything before a part (the training window) and then run once, unchanged, on
that part (the test window). The out-of-sample result is the test windows chained
together, with the money carried from one to the next. The training data of a step never
includes its test window, so the choice cannot have seen the result.

This module is pure: no clock, no network, no randomness beyond the seeded resampling.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.canonical import sha256_hex

from aadhi_research.backtest import ENGINE_VERSION
from aadhi_research.backtest.contracts import ContractMarket, run_contracts
from aadhi_research.backtest.costs import CostModel
from aadhi_research.backtest.engine import RunResult, run
from aadhi_research.backtest.gate import assess
from aadhi_research.backtest.metrics import Segment, build_metrics, round_trips
from aadhi_research.strategy.builtin import BuyAndHold, RuleStrategy, build_strategy
from aadhi_research.strategy.contracts import ContractStrategy
from aadhi_research.strategy.sdk import Bar, InstrumentRules
from aadhi_research.strategy.spec import (
    RulesParams,
    Scalar,
    StrategySpec,
    tuning_combinations,
    with_parameters,
)

__all__ = ["MIN_BARS_PER_WINDOW", "BacktestError", "Inputs", "Outcome", "dataset_hash", "evaluate", "execute", "planned_work"]  # fmt: skip

MIN_BARS_PER_WINDOW = 20
STRESS_FACTOR = Decimal(2)


class BacktestError(Exception):
    """The backtest cannot be run as asked. The message is safe to show."""


@dataclass(frozen=True, slots=True)
class Inputs:
    spec: StrategySpec
    rules: Mapping[str, InstrumentRules]
    bars: Mapping[str, Sequence[Bar]]
    currency: str
    initial_capital: Decimal
    cost: CostModel
    mode: str
    folds: int | None
    seed: int
    start: datetime
    end: datetime
    contracts: ContractMarket | None = None
    """Given exactly when the specification trades futures or options."""


@dataclass(slots=True)
class Outcome:
    in_sample: models.BacktestMetrics
    out_of_sample: models.BacktestMetrics | None
    folds: list[models.BacktestFold]
    assessment: models.BacktestAssessment
    segment: str
    points: list[models.EquityPoint] = field(default_factory=list)
    fills: list[models.BacktestFill] = field(default_factory=list)
    trades: list[models.BacktestTrade] = field(default_factory=list)

    def result_hash(self, fingerprint: str) -> str:
        return sha256_hex(
            {
                "fingerprint": fingerprint,
                "in_sample": self.in_sample,
                "out_of_sample": self.out_of_sample,
                "folds": self.folds,
                "assessment": self.assessment,
                "segment": self.segment,
                "points": self.points,
                "fills": self.fills,
                "trades": self.trades,
            }
        )


def dataset_hash(
    bars: Mapping[str, Sequence[Bar]], interval: str, sources: Mapping[str, str],
    adjustments: Mapping[str, str] | None = None,
) -> str:  # fmt: skip
    """Fingerprint of exactly the prices a run read.

    ``adjustments`` names, per instrument, the splits and bonus issues its prices were
    restated for. An instrument without any is left out, so its fingerprint is the one it
    had when prices were read as they traded: for it the two are the same prices.
    """
    content: dict[str, object] = {
        "interval": interval,
        "instruments": [
            {
                "instrument_id": instrument_id,
                "data_source": sources[instrument_id],
                "candles": [
                    [b.start.isoformat(), b.open, b.high, b.low, b.close, b.volume]
                    for b in bars[instrument_id]
                ],
            }
            for instrument_id in sorted(bars)
        ],
    }
    if adjustments:
        content["price_adjustments"] = {k: adjustments[k] for k in sorted(adjustments)}
    return sha256_hex(content)


CONTRACT_WORK: Final = 8
"""How many ordinary bars one bar takes when contracts are priced and chosen (measured)."""


def planned_work(spec: StrategySpec, mode: str, folds: int | None, bars: int) -> int:
    """Bars the engine will step through, counting every run. Used to refuse oversized jobs."""
    if spec.contracts is not None:
        bars *= CONTRACT_WORK
    if mode != "WALK_FORWARD" or not folds:
        return bars * 3
    return bars * (folds * (len(tuning_combinations(spec)) + 2) + 4)


def _periods_per_year(rules: Mapping[str, InstrumentRules]) -> int:
    crypto = (models.AssetClass.CRYPTO_SPOT, models.AssetClass.CRYPTO_DERIVATIVE)
    return 365 if all(r.asset_class in crypto for r in rules.values()) else 252


class _Runner:
    def __init__(self, inputs: Inputs) -> None:
        self.inputs = inputs
        self.ids = list(inputs.rules)
        self.timeline = sorted(
            {b.start for series in inputs.bars.values() for b in series if b.start < inputs.end}
        )
        self.periods = _periods_per_year(inputs.rules)
        self.stress_cost = inputs.cost.scaled(STRESS_FACTOR)

    def strategy_run(
        self,
        chosen: Mapping[str, Scalar],
        cost: CostModel,
        *,
        cash: Decimal,
        trade_from: datetime | None,
        end: datetime | None,
    ) -> RunResult:
        spec = with_parameters(self.inputs.spec, chosen)
        market = self.inputs.contracts
        if spec.contracts is not None:
            assert market is not None and isinstance(spec.params, RulesParams)
            [underlying] = self.ids
            inner = build_strategy(spec, self.ids)
            assert isinstance(inner, RuleStrategy)
            return run_contracts(
                ContractStrategy(inner, spec.params, spec.risk, spec.contracts, underlying, market.listed, market.closes),
                underlying, self.inputs.bars[underlying], self.inputs.rules[underlying], market, cost,
                initial_cash=cash, currency=self.inputs.currency, trade_from=trade_from, end=end,
            )  # fmt: skip
        return run(
            build_strategy(spec, self.ids), self.inputs.bars, self.inputs.rules, cost,
            initial_cash=cash, currency=self.inputs.currency, trade_from=trade_from, end=end,
        )  # fmt: skip

    def baseline_run(self, *, cash: Decimal, trade_from: datetime | None, end: datetime | None) -> RunResult:  # fmt: skip
        market = self.inputs.contracts
        return run(
            BuyAndHold(self.ids), self.inputs.bars, self.inputs.rules,
            market.baseline_cost if market is not None else self.inputs.cost,
            initial_cash=cash, currency=self.inputs.currency, trade_from=trade_from, end=end,
        )  # fmt: skip

    def metrics(
        self,
        runs: Sequence[RunResult],
        *,
        initial: Decimal,
        start: datetime,
        end: datetime,
        stressed: Sequence[RunResult] | None,
        baseline: RunResult | None,
    ) -> models.BacktestMetrics:
        return build_metrics(
            Segment(start, end, initial, runs),
            currency=self.inputs.currency,
            periods_per_year=self.periods,
            seed=self.inputs.seed,
            benchmark=Segment(start, end, initial, [baseline]) if baseline else None,
            stressed=Segment(start, end, initial, stressed) if stressed else None,
            fee_schedule_version=self.inputs.cost.version,
            participation_cap_pct=self.inputs.cost.participation_cap_pct,
        )

    def window(self, chosen: Mapping[str, Scalar], *, trade_from: datetime | None, end: datetime | None) -> models.BacktestMetrics:  # fmt: skip
        """Full figures for one continuous window: the run, its stress run and its baseline."""
        capital = self.inputs.initial_capital
        kwargs: dict[str, Any] = {"cash": capital, "trade_from": trade_from, "end": end}
        main = self.strategy_run(chosen, self.inputs.cost, **kwargs)
        return self.metrics(
            [main],
            initial=capital,
            start=trade_from or self.timeline[0],
            end=end or self.inputs.end,
            stressed=[self.strategy_run(chosen, self.stress_cost, **kwargs)],
            baseline=self.baseline_run(**kwargs),
        )


def _enough_money(runs: Sequence[RunResult]) -> None:
    """An empty test because the money never paid for one lot is no result about the rules."""
    if any(run_.too_small for run_ in runs) and not any(run_.fills for run_ in runs):
        raise BacktestError(
            "One lot of the contract costs more than the money of this test, so nothing could be "
            "bought. Use more starting capital."
        )


def _curve(
    runs: Sequence[RunResult], baseline: RunResult | None, currency: str
) -> tuple[list[models.EquityPoint], list[models.BacktestFill]]:
    reference = dict(baseline.equity) if baseline else {}
    points = [
        models.EquityPoint(at=at, equity=value, benchmark_equity=reference.get(at))
        for run_ in runs
        for at, value in run_.equity
    ]
    fills = [
        models.BacktestFill(
            at=f.at, instrument_id=f.instrument_id, side=f.side, quantity=f.quantity,
            price=f.price, reference_price=f.reference_price, costs=f.costs,
            order_type=f.order_type, reason=f.reason, partial=f.partial,
        )
        for run_ in runs
        for f in run_.fills
    ]  # fmt: skip
    return points, fills


def execute(inputs: Inputs) -> Outcome:
    runner = _Runner(inputs)
    timeline = runner.timeline
    capital = inputs.initial_capital
    if len(timeline) < MIN_BARS_PER_WINDOW:
        raise BacktestError(
            f"Only {len(timeline)} bars of price history in this period; at least "
            f"{MIN_BARS_PER_WINDOW} are needed."
        )
    if inputs.spec.contracts is not None and len(runner.ids) != 1:
        raise BacktestError("A strategy in futures or options reads exactly one instrument.")
    try:
        build_strategy(inputs.spec, runner.ids)
    except ValueError as error:
        raise BacktestError(str(error).capitalize() + ".") from None

    if inputs.mode != "WALK_FORWARD":
        main = runner.strategy_run({}, inputs.cost, cash=capital, trade_from=None, end=inputs.end)
        _enough_money([main])
        baseline = runner.baseline_run(cash=capital, trade_from=None, end=inputs.end)
        stressed = runner.strategy_run({}, runner.stress_cost, cash=capital, trade_from=None, end=inputs.end)  # fmt: skip
        in_sample = runner.metrics(
            [main], initial=capital, start=timeline[0], end=inputs.end,
            stressed=[stressed], baseline=baseline,
        )  # fmt: skip
        points, fills = _curve([main], baseline, inputs.currency)
        return Outcome(
            in_sample, None, [], assess(in_sample, None), "IN_SAMPLE", points, fills,
            round_trips(main, fold=None, sample="IN"),
        )  # fmt: skip

    folds = inputs.folds or 0
    size = len(timeline) // (folds + 1)
    if folds < 2 or size < MIN_BARS_PER_WINDOW:
        raise BacktestError(
            f"{len(timeline)} bars cannot be cut into {folds + 1} windows of at least "
            f"{MIN_BARS_PER_WINDOW} bars. Use fewer folds, a longer period or smaller candles."
        )
    combinations = tuning_combinations(inputs.spec)
    tests: list[RunResult] = []
    stress_tests: list[RunResult] = []
    records: list[models.BacktestFold] = []
    cash = stress_cash = capital
    chosen: dict[str, Scalar] = {}
    for fold in range(1, folds + 1):
        test_from = timeline[fold * size]
        test_end = timeline[(fold + 1) * size] if fold < folds else inputs.end
        # Choose on the training window only: every bar strictly before the test window.
        best: tuple[Decimal, dict[str, Scalar]] | None = None
        for combination in combinations:
            trial = runner.strategy_run(combination, inputs.cost, cash=capital, trade_from=None, end=test_from)  # fmt: skip
            if best is None or trial.net_pnl > best[0]:
                best = (trial.net_pnl, combination)
        assert best is not None
        chosen = best[1]
        test = runner.strategy_run(chosen, inputs.cost, cash=cash, trade_from=test_from, end=test_end)  # fmt: skip
        stress = runner.strategy_run(chosen, runner.stress_cost, cash=stress_cash, trade_from=test_from, end=test_end)  # fmt: skip
        records.append(
            models.BacktestFold(
                fold=fold,
                train_from=timeline[0],
                train_to=test_from,
                test_from=test_from,
                test_to=test_end,
                chosen_parameters=dict(chosen),
                combinations_tried=len(combinations),
                train=runner.window(chosen, trade_from=None, end=test_from),
                test=runner.metrics(
                    [test], initial=cash, start=test_from, end=test_end, stressed=[stress],
                    baseline=runner.baseline_run(cash=cash, trade_from=test_from, end=test_end),
                ),
            )
        )  # fmt: skip
        tests.append(test)
        stress_tests.append(stress)
        cash, stress_cash = test.final_equity, stress.final_equity
        if cash <= 0:
            break
    _enough_money(tests)
    first_test = timeline[size]
    baseline = runner.baseline_run(cash=capital, trade_from=first_test, end=inputs.end)
    out_of_sample = runner.metrics(
        tests, initial=capital, start=first_test, end=inputs.end, stressed=stress_tests,
        baseline=baseline,
    )  # fmt: skip
    in_sample = records[-1].train
    points, fills = _curve(tests, baseline, inputs.currency)
    return Outcome(
        in_sample, out_of_sample, records, assess(in_sample, out_of_sample), "OUT_OF_SAMPLE",
        points, fills,
        [
            trade
            for record, test in zip(records, tests, strict=True)
            for trade in round_trips(test, fold=record.fold, sample="OUT")
        ],
    )  # fmt: skip


def evaluate(
    inputs: Inputs, trade_from: datetime, *, buy_and_hold: bool
) -> tuple[models.BacktestMetrics, RunResult]:
    """One run of the specification exactly as frozen, trading from ``trade_from`` only.

    Bars before ``trade_from`` warm the indicators up and are never traded. Nothing is
    tuned: this is the single look at held-out data that a locked evaluation allows.
    """
    runner = _Runner(inputs)
    if inputs.spec.contracts is not None and len(runner.ids) != 1:
        raise BacktestError("A strategy in futures or options reads exactly one instrument.")
    try:
        build_strategy(inputs.spec, runner.ids)
    except ValueError as error:
        raise BacktestError(str(error).capitalize() + ".") from None
    if not any(at >= trade_from for at in runner.timeline):
        raise BacktestError("There is no price history in the held-out period.")
    kwargs: dict[str, Any] = {"cash": inputs.initial_capital, "trade_from": trade_from, "end": inputs.end}  # fmt: skip
    main = runner.strategy_run({}, inputs.cost, **kwargs)
    _enough_money([main])
    figures = runner.metrics(
        [main], initial=inputs.initial_capital, start=trade_from, end=inputs.end,
        stressed=[runner.strategy_run({}, runner.stress_cost, **kwargs)],
        baseline=runner.baseline_run(**kwargs) if buy_and_hold else None,
    )  # fmt: skip
    return figures, main


def fingerprint(
    *, spec_hash: str, data_hash: str, settings: Mapping[str, Any], cost_model_hash: str
) -> str:
    """Hash of everything that decides a result. Change any one and it changes."""
    return sha256_hex(
        {
            "spec_hash": spec_hash,
            "dataset_hash": data_hash,
            "settings": dict(settings),
            "cost_model_hash": cost_model_hash,
            "engine_version": ENGINE_VERSION,
        }
    )
