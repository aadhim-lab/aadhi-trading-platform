"""Turning a run into the figures a person reads.

Every figure is after costs. Ratios are computed in exact decimals and then rounded to a
fixed number of places, so that a result hashes the same everywhere.
"""

from __future__ import annotations

import decimal
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

from aadhi_research.backtest.engine import RunResult
from aadhi_research.strategy.indicators import CONTEXT

__all__ = ["MIN_DAYS_FOR_STATISTICS", "Segment", "build_metrics", "daily_returns"]

MIN_DAYS_FOR_STATISTICS = 20
_RESAMPLES = 400
_BLOCK = 5
_MAX_RESAMPLE_WORK = 400_000
_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_RATIO = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class Segment:
    """One stretch of trading: a whole run, or the test windows of a walk-forward chained."""

    start: datetime
    end: datetime
    initial: Decimal
    runs: Sequence[RunResult]

    @property
    def equity(self) -> list[tuple[datetime, Decimal]]:
        return [point for run in self.runs for point in run.equity]

    @property
    def final(self) -> Decimal:
        return self.runs[-1].final_equity if self.runs else self.initial


def _ratio(value: Decimal) -> Decimal:
    return value.quantize(_RATIO, context=CONTEXT)


def _pct(numerator: Decimal, denominator: Decimal) -> Decimal:
    return _ratio(CONTEXT.divide(numerator * _HUNDRED, denominator))


def daily_returns(equity: Sequence[tuple[datetime, Decimal]], initial: Decimal) -> list[Decimal]:
    """Return of each calendar day (UTC) that has at least one bar."""
    closes: dict[object, Decimal] = {}
    for at, value in equity:
        closes[at.date()] = value
    out = []
    previous = initial
    for value in closes.values():
        out.append(CONTEXT.divide(value, previous) - _ONE if previous > 0 else _ZERO)
        previous = value
    return out


def _max_drawdown_pct(equity: Sequence[tuple[datetime, Decimal]], initial: Decimal) -> Decimal:
    peak = initial
    worst = _ZERO
    for _, value in equity:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, CONTEXT.divide(peak - value, peak))
    return _ratio(worst * _HUNDRED)


def _sharpe(returns: Sequence[Decimal], periods_per_year: int) -> Decimal | None:
    """Mean over deviation of daily returns, annualised, against a zero cash rate."""
    if len(returns) < MIN_DAYS_FOR_STATISTICS:
        return None
    n = Decimal(len(returns))
    mean = CONTEXT.divide(sum(returns, _ZERO), n)
    variance = CONTEXT.divide(sum(((r - mean) * (r - mean) for r in returns), _ZERO), n - 1)
    if variance <= 0:
        return None
    return _ratio(mean / variance.sqrt(CONTEXT) * Decimal(periods_per_year).sqrt(CONTEXT))


def _draw(seed: int, counter: int, modulus: int) -> int:
    # A hash, not a library generator, so the draw is the same on every platform and version.
    digest = hashlib.sha256(f"{seed}:{counter}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % modulus


def _return_range(returns: Sequence[Decimal], seed: int) -> tuple[Decimal, Decimal] | None:
    """90% range of the total return, by resampling blocks of days (keeps short streaks)."""
    n = len(returns)
    if n < MIN_DAYS_FOR_STATISTICS:
        return None
    factors = [_ONE + r for r in returns]
    resamples = max(100, min(_RESAMPLES, _MAX_RESAMPLE_WORK // n))
    blocks = -(-n // _BLOCK)
    totals = []
    counter = 0
    for _ in range(resamples):
        total = _ONE
        taken = 0
        for _ in range(blocks):
            start = _draw(seed, counter, n)
            counter += 1
            for offset in range(min(_BLOCK, n - taken)):
                total = CONTEXT.multiply(total, factors[(start + offset) % n])
            taken += _BLOCK
        totals.append(total)
    totals.sort()
    low = totals[resamples * 5 // 100]
    high = totals[min(resamples - 1, resamples * 95 // 100)]
    return _ratio((low - _ONE) * _HUNDRED), _ratio((high - _ONE) * _HUNDRED)


def _money(amount: Decimal, currency: str) -> models.Money:
    step = Decimal(1).scaleb(-currency_exponent(currency))
    return models.Money(
        amount=quantize_to_step(amount, step, Rounding.HALF_EVEN), currency=currency
    )


def build_metrics(
    segment: Segment,
    *,
    currency: str,
    periods_per_year: int,
    seed: int,
    benchmark: Segment | None,
    stressed: Segment | None,
    fee_schedule_version: str,
) -> models.BacktestMetrics:
    with decimal.localcontext(CONTEXT):
        equity = segment.equity
        net = segment.final - segment.initial
        costs: dict[str, Decimal] = {}
        for run in segment.runs:
            for bucket, amount in run.costs.items():
                costs[bucket] = costs.get(bucket, _ZERO) + amount
        total_costs = sum(costs.values(), _ZERO)
        fills = [fill for run in segment.runs for fill in run.fills]
        closed = [fill.realised for fill in fills if fill.realised is not None]
        returns = daily_returns(equity, segment.initial)
        spread = _return_range(returns, seed)
        bars = sum(run.bars for run in segment.runs)
        exposed = sum(run.bars_exposed for run in segment.runs)
        benchmark_returns = daily_returns(benchmark.equity, benchmark.initial) if benchmark else []

        def part(bucket: str) -> Decimal:
            return _money(costs.get(bucket, _ZERO), currency).amount

        return models.BacktestMetrics.model_validate(
            {
                "net_pnl": _money(net, currency),
                "gross_pnl": _money(net + total_costs, currency),
                "total_costs": _money(total_costs, currency),
                "return_pct": _pct(net, segment.initial),
                "benchmark_return_pct": (
                    _pct(benchmark.final - benchmark.initial, benchmark.initial) if benchmark else None
                ),
                "cash_return_pct": _ZERO,
                "max_drawdown_pct": _max_drawdown_pct(equity, segment.initial),
                "sharpe": _sharpe(returns, periods_per_year),
                "win_rate_pct": (
                    _pct(Decimal(sum(1 for r in closed if r > 0)), Decimal(len(closed)))
                    if closed else None
                ),
                "trades": len(fills),
                "closed_trades": len(closed),
                "from": segment.start,
                "to": segment.end,
                "bars": bars,
                "final_equity": _money(segment.final, currency),
                "cost_breakdown": models.CostBreakdown(
                    currency=currency,
                    brokerage=part("BROKERAGE"),
                    exchange_fees=part("EXCHANGE_FEES"),
                    taxes=part("TAXES"),
                    stamp_duty=part("STAMP_DUTY"),
                    regulatory_fees=part("REGULATORY_FEES"),
                    spread=part("SPREAD"),
                    slippage=part("SLIPPAGE"),
                    total=_money(total_costs, currency).amount,
                    fee_schedule_version=fee_schedule_version,
                ),
                "benchmark_max_drawdown_pct": (
                    _max_drawdown_pct(benchmark.equity, benchmark.initial) if benchmark else None
                ),
                "benchmark_sharpe": _sharpe(benchmark_returns, periods_per_year) if benchmark else None,
                "return_low_pct": spread[0] if spread else None,
                "return_high_pct": spread[1] if spread else None,
                "stressed_net_pnl": (
                    _money(stressed.final - stressed.initial, currency) if stressed else None
                ),
                "exposure_pct": _pct(Decimal(exposed), Decimal(bars)) if bars else None,
            }
        )  # fmt: skip
