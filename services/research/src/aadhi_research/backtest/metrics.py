"""Turning a run into the figures a person reads.

Every figure is after costs. Ratios are computed in exact decimals and then rounded to a
fixed number of places, so that a result hashes the same everywhere.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import lru_cache

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

from aadhi_research.backtest.engine import RunResult
from aadhi_research.strategy.contracts import FORCED, ROLL
from aadhi_research.strategy.indicators import CONTEXT, exact
from aadhi_research.strategy.sdk import Fill

__all__ = ["MIN_DAYS_FOR_STATISTICS", "Segment", "build_metrics", "daily_returns", "round_trips"]

MIN_DAYS_FOR_STATISTICS = 20
_RESAMPLES = 400
_BLOCK = 5
_MAX_RESAMPLE_WORK = 400_000
_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_RATIO = Decimal("0.0001")
_RETURN_STEP = Decimal("0.00000001")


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


def _volatility_pct(returns: Sequence[Decimal], periods_per_year: int) -> Decimal | None:
    if len(returns) < MIN_DAYS_FOR_STATISTICS:
        return None
    n = Decimal(len(returns))
    mean = CONTEXT.divide(sum(returns, _ZERO), n)
    variance = CONTEXT.divide(sum(((r - mean) * (r - mean) for r in returns), _ZERO), n - 1)
    return _ratio(variance.sqrt(CONTEXT) * Decimal(periods_per_year).sqrt(CONTEXT) * _HUNDRED)


def _sortino(returns: Sequence[Decimal], periods_per_year: int) -> Decimal | None:
    """Mean daily return over the deviation of the losing days only, annualised, against a
    zero target. Every day counts in the divisor, so a few bad days are not hidden."""
    if len(returns) < MIN_DAYS_FOR_STATISTICS:
        return None
    n = Decimal(len(returns))
    mean = CONTEXT.divide(sum(returns, _ZERO), n)
    downside = CONTEXT.divide(sum((r * r for r in returns if r < 0), _ZERO), n)
    if downside <= 0:
        return None
    return _ratio(mean / downside.sqrt(CONTEXT) * Decimal(periods_per_year).sqrt(CONTEXT))


def _profit_factor(closed: Sequence[Decimal]) -> Decimal | None:
    lost = -sum((r for r in closed if r < 0), _ZERO)
    if lost <= 0:
        return None
    return _ratio(CONTEXT.divide(sum((r for r in closed if r > 0), _ZERO), lost))


def _turnover(segment: Segment) -> Decimal | None:
    equity = segment.equity
    if not equity:
        return None
    average = CONTEXT.divide(sum((value for _, value in equity), _ZERO), Decimal(len(equity)))
    if average <= 0:
        return None
    traded = sum((f.quantity * f.price for run in segment.runs for f in run.fills), _ZERO)
    return _ratio(CONTEXT.divide(traded, average))


def _capacity(segment: Segment, cap_pct: Decimal) -> tuple[Decimal | None, Decimal | None]:
    """Peak share of a bar's volume taken, in percent, and the capital at which that share
    would reach ``cap_pct`` if every order grew with the capital."""
    peak = max((run.peak_participation for run in segment.runs), default=_ZERO)
    if peak <= 0:
        return None, None
    room = min(
        CONTEXT.divide(run.initial_cash * cap_pct / _HUNDRED, run.peak_participation)
        for run in segment.runs
        if run.peak_participation > 0
    )
    return _ratio(peak * _HUNDRED), room


def round_trips(run: RunResult, *, fold: int | None, sample: str) -> list[models.BacktestTrade]:
    """The completed trades of one run: each sale matched with the oldest units still held.

    A purchase sold in two parts gives two trades. Units still held when the run ends give
    none. The gross return compares the prices before spread and slippage; the net return
    uses the prices paid and received and takes off each side's share of the fees.

    In futures and options one position is one trade, over all the contracts it was held in.
    """
    if any(fill.tag in FORCED for fill in run.fills):
        return _moved_positions(run, fold=fold, sample=sample)
    lots: dict[str, list[list[Decimal | datetime]]] = {}
    trades: list[models.BacktestTrade] = []
    with exact():
        for fill in run.fills:
            fee_per_unit = (
                fill.costs - abs(fill.price - fill.reference_price) * fill.quantity
            ) / fill.quantity
            held = lots.setdefault(fill.instrument_id, [])
            if fill.side == "BUY":
                held.append(
                    [fill.quantity, fill.price, fill.reference_price, fee_per_unit, fill.at]
                )
                continue
            left = fill.quantity
            while left > 0 and held:
                lot = held[0]
                size, paid, reference, fee, at = lot
                assert isinstance(size, Decimal) and isinstance(paid, Decimal)
                assert isinstance(reference, Decimal) and isinstance(fee, Decimal)
                quantity = min(size, left)
                entry_value = quantity * reference
                gross = quantity * (fill.reference_price - reference)
                net = quantity * (fill.price - paid) - quantity * (fee + fee_per_unit)
                trades.append(
                    models.BacktestTrade.model_validate(
                        {
                            "instrument_id": fill.instrument_id,
                            "side": "BUY",
                            "entry_time": at,
                            "exit_time": fill.at,
                            "entry_price": paid,
                            "exit_price": fill.price,
                            "quantity": quantity,
                            "net_return": (net / entry_value).quantize(_RETURN_STEP),
                            "gross_return": (gross / entry_value).quantize(_RETURN_STEP),
                            "fold": fold,
                            "sample": sample,
                        }
                    )
                )
                left -= quantity
                if quantity == size:
                    held.pop(0)
                else:
                    lot[0] = size - quantity
    return trades


def _moved_positions(
    run: RunResult, *, fold: int | None, sample: str
) -> list[models.BacktestTrade]:
    """The positions of a run that holds one contract at a time and moves on to the next. A
    move is no trade of its own: its costs and results belong to the position. The returns are
    on the value of the first contract; the contract and the last price are those of the last."""
    trades: list[models.BacktestTrade] = []
    first: Fill | None = None
    last: Fill | None = None
    entered = held = gross = net = _ZERO

    def finish() -> None:
        nonlocal first
        if first is not None and last is not None:
            trades.append(
                models.BacktestTrade.model_validate(
                    {
                        "instrument_id": last.instrument_id, "side": "BUY",
                        "entry_time": first.at, "exit_time": last.at,
                        "entry_price": first.price, "exit_price": last.price, "quantity": first.quantity,
                        "net_return": (net / entered).quantize(_RETURN_STEP),
                        "gross_return": (gross / entered).quantize(_RETURN_STEP),
                        "fold": fold, "sample": sample,
                    }
                )
            )  # fmt: skip
        first = None

    with exact():
        for fill in run.fills:
            buys = fill.side == "BUY"
            if buys and held == 0 and fill.tag != ROLL:
                finish()  # one that ended with its contract and was not moved on
            if first is None:
                first, last = fill, None
                entered = gross = net = _ZERO
            if buys and fill.tag != ROLL:
                entered += fill.quantity * fill.reference_price
            sign = -1 if buys else 1
            fees = fill.costs - abs(fill.price - fill.reference_price) * fill.quantity
            gross += sign * fill.quantity * fill.reference_price
            net += sign * fill.quantity * fill.price - fees
            held -= sign * fill.quantity
            if not buys:
                last = fill
                if held == 0 and fill.tag not in FORCED:
                    finish()
        if held == 0:
            finish()
    return trades


@lru_cache(maxsize=16)
def _draws(seed: int, count: int) -> tuple[int, ...]:
    # A hash, not a library generator, so the draw is the same on every platform and version.
    # Kept, because every window of a run and every run with the same seed draws the same.
    return tuple(
        int.from_bytes(hashlib.sha256(f"{seed}:{n}".encode()).digest()[:8], "big")
        for n in range(count)
    )


def _return_range(returns: Sequence[Decimal], seed: int) -> tuple[Decimal, Decimal] | None:
    """90% range of the total return, by resampling blocks of days (keeps short streaks)."""
    n = len(returns)
    if n < MIN_DAYS_FOR_STATISTICS:
        return None
    factors = [_ONE + r for r in returns]

    def grown(length: int) -> list[Decimal]:
        """The growth over ``length`` days from each day on, running on from the last to the first."""
        out = factors
        for offset in range(1, length):
            out = [CONTEXT.multiply(g, factors[(at + offset) % n]) for at, g in enumerate(out)]
        return out

    resamples = max(100, min(_RESAMPLES, _MAX_RESAMPLE_WORK // n))
    blocks = -(-n // _BLOCK)
    whole, last = grown(_BLOCK), grown(n - (blocks - 1) * _BLOCK)
    draws = _draws(seed, resamples * blocks)
    totals = []
    for first in range(0, len(draws), blocks):
        total = last[draws[first + blocks - 1] % n]
        for draw in draws[first : first + blocks - 1]:
            total = CONTEXT.multiply(total, whole[draw % n])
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
    participation_cap_pct: Decimal | None = None,
) -> models.BacktestMetrics:
    with exact():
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

        peak_pct, room = (
            _capacity(segment, participation_cap_pct) if participation_cap_pct else (None, None)
        )
        return_pct = _pct(net, segment.initial)
        benchmark_pct = (
            _pct(benchmark.final - benchmark.initial, benchmark.initial) if benchmark else None
        )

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
                # Moving to the next contract and settling one are no decisions of the rules.
                "trades": sum(1 for fill in fills if fill.tag not in FORCED),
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
                "volatility_pct": _volatility_pct(returns, periods_per_year),
                "sortino": _sortino(returns, periods_per_year),
                "profit_factor": _profit_factor(closed),
                "turnover": _turnover(segment),
                "cost_burden_pct": _pct(total_costs, segment.initial),
                "benchmark_excess_pct": (
                    return_pct - benchmark_pct if benchmark_pct is not None else None
                ),
                "peak_participation_pct": peak_pct,
                "capacity_estimate": _money(room, currency) if room is not None else None,
                "unpaid_purchases": sum(run.too_small for run in segment.runs) or None,
            }
        )  # fmt: skip
