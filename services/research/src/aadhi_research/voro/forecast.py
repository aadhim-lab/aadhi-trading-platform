"""A forecast taken only from stored, tested evidence.

A signal from a strategy carries no forecast and no confidence of its own. VORO derives
both here from the out-of-sample trades of the strategy version's newest walk-forward run
that passed the research gate, and from nothing else. Nobody can supply or adjust a figure:
the input is the stored run, and the rules below are fixed and versioned.

For the instrument and side of the signal, over the out-of-sample trades:

- expected move: the average result of a trade before costs, as a fraction of the entry
  price. VORO takes its own costs off afterwards, so costs are not counted twice.
- range: the 5th and 95th percentile of that average over 2,000 resamples of the trades
  (a bootstrap), drawn with a seed fixed by the run, so the same run always gives the same
  range.
- horizon: the median time a trade was held.
- confidence: the lower end of the 90 % range (Wilson) of the share of trades that made
  money after costs. It is a statement about the tested past, not a probability that the
  next trade wins.

There is no forecast, and VORO says so, when no run of the version passed the gate, when
the stored trade list is not complete, or when there are fewer than 30 out-of-sample trades
for the instrument and side. What a backtest showed is no promise of what will happen.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from statistics import median
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.canonical import sha256_hex

__all__ = [
    "MIN_TRADES",
    "MODEL_VERSION",
    "RULE",
    "NoTestedForecast",
    "TestedForecast",
    "derive",
    "price_range",
    "used",
]

MODEL_VERSION: Final = "backtest-evidence@1"
MIN_TRADES: Final = 30
RESAMPLES: Final = 2000
_Z90: Final = Decimal("1.645")
_ONE: Final = Decimal(1)
_ZERO: Final = Decimal(0)
_RATE: Final = Decimal("0.00000001")
_SHARE: Final = Decimal("0.0001")
RULE: Final[dict[str, Any]] = {
    "version": MODEL_VERSION,
    "min_trades": MIN_TRADES,
    "resamples": RESAMPLES,
    "range_percentiles": ["5", "95"],
    "confidence_z": str(_Z90),
}
"""The rule with its settings, for the frozen copy of what a decision was based on. Any change to
how ``derive`` or ``price_range`` works needs a new version: a copy is checked only by its own."""


class NoTestedForecast(Exception):
    """The stored evidence does not support a forecast. ``str()`` says why, plainly."""


@dataclass(frozen=True, slots=True)
class TestedForecast:
    """Moves are fractions of the entry price in the direction of the trade: positive is
    a gain for the side of the signal."""

    backtest_id: str
    dataset_hash: str | None
    gate_version: str | None
    trades: int
    expected_move: Decimal
    low_move: Decimal
    high_move: Decimal
    horizon_seconds: int
    confidence: Decimal


def _wilson_lower(wins: int, n: int) -> Decimal:
    share = Decimal(wins) / n
    z2 = _Z90 * _Z90
    centre = share + z2 / (2 * n)
    margin = _Z90 * (share * (_ONE - share) / n + z2 / (4 * n * n)).sqrt()
    return max((centre - margin) / (_ONE + z2 / n), _ZERO)


def _bootstrap(moves: Sequence[Decimal], seed: str) -> tuple[Decimal, Decimal]:
    """5th and 95th percentile of the mean over resamples. The generator only picks which
    trades are drawn; every sum is exact."""
    picker = random.Random(int(seed[:16], 16))  # noqa: S311 (a fixed, replayable draw; not a secret)
    n = len(moves)
    means = sorted(
        sum((moves[picker.randrange(n)] for _ in range(n)), _ZERO) / n for _ in range(RESAMPLES)
    )
    return means[RESAMPLES // 20], means[RESAMPLES - RESAMPLES // 20 - 1]


def used(
    evidence: models.BacktestTrades, *, instrument_id: str, side: str
) -> models.BacktestTrades:
    """The same run with only the trades a forecast for this instrument and side reads."""
    trades = [
        trade
        for trade in evidence.trades
        if trade.sample == "OUT" and trade.instrument_id == instrument_id and trade.side.value == side
    ]  # fmt: skip
    return evidence.model_copy(update={"trades": trades})


def derive(
    evidence: models.BacktestTrades | None, *, instrument_id: str, side: str
) -> TestedForecast:
    if evidence is None:
        raise NoTestedForecast(
            "No walk-forward backtest of this strategy version has passed the research gate."
        )
    if evidence.verdict is not models.BacktestVerdict.PASSES_RESEARCH_GATE:
        raise NoTestedForecast("The backtest did not pass the research gate.")
    if evidence.trades_truncated:
        raise NoTestedForecast("The stored trade list of the backtest is not complete.")
    tested = used(evidence, instrument_id=instrument_id, side=side).trades
    if len(tested) < MIN_TRADES:
        raise NoTestedForecast(
            f"The backtest holds {len(tested)} out-of-sample trades for this instrument and "
            f"side. At least {MIN_TRADES} are needed."
        )
    moves = [trade.gross_return for trade in tested]
    seed = sha256_hex(
        {"backtest_id": evidence.backtest_id, "instrument_id": instrument_id, "side": side}
    )
    with localcontext() as context:
        context.prec = 34
        expected = sum(moves, _ZERO) / len(moves)
        low, high = _bootstrap(moves, seed)
        wins = sum(1 for trade in tested if trade.net_return > 0)
        confidence = _wilson_lower(wins, len(tested)).quantize(_SHARE)
        held = median((trade.exit_time - trade.entry_time).total_seconds() for trade in tested)
        return TestedForecast(
            backtest_id=evidence.backtest_id,
            dataset_hash=evidence.dataset_hash,
            gate_version=evidence.gate_version,
            trades=len(tested),
            expected_move=expected.quantize(_RATE),
            low_move=min(low, expected).quantize(_RATE),
            high_move=max(high, expected).quantize(_RATE),
            horizon_seconds=max(int(held), 1),
            confidence=confidence,
        )


def price_range(
    forecast: TestedForecast, *, side: str, reference: Decimal
) -> tuple[Decimal, Decimal, Decimal] | None:
    """Low, expected and high price per unit at the horizon, from ``reference``. A gain
    for a sale is a fall in price, so its range is mirrored. None when a price would not be
    positive: no forecast is made up in its place."""
    direction = _ONE if side == "BUY" else -_ONE
    prices = [
        reference * (_ONE + direction * move)
        for move in (forecast.low_move, forecast.expected_move, forecast.high_move)
    ]
    low, expected, high = (prices[0], prices[1], prices[2]) if direction > 0 else (prices[2], prices[1], prices[0])  # fmt: skip
    if low <= 0:
        return None
    return low, expected, high
