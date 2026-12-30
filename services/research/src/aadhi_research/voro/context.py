"""Market context: the regime of each instrument and how the instruments move together.

Everything here is a description of the bars named in the answer, worked out by fixed,
versioned rules (Version 3.0 sections 7.3 and 9.15). It is not a forecast and gives no
advice. Each figure comes with its uncertainty, the version of the rules and a hash of the
bars it was worked out from, so the same bars always give the same answer.

Regime of one instrument, from the returns between consecutive bars:

- trend: UP or DOWN when the average return differs from zero by more than its 90 % range,
  otherwise SIDEWAYS.
- volatility: the spread of the most recent third of the returns over the spread of all of
  them. HIGH from 1.5, LOW up to 0.67, otherwise NORMAL. The ratio is the drift measure.

Correlation of two instruments, from returns over the bars both have at the same times:

- the correlation with its 90 % range (Fisher's transformation);
- its decay: the correlation of the earlier half and of the recent half, and whether the
  two differ by more than chance allows.

Indicators of one instrument, at its latest bar, from the same closes: the moving averages,
RSI, rate of change and Bollinger bands of ``INDICATORS``, worked out by the strategy
library (``strategy/indicators.py``) so a chart, a strategy and this answer agree.

Events of one instrument (``events``): corporate actions and headlines as the market data
service gave them, each with where it came from and when it was seen. They are shown beside
the figures and never enter one. Headlines read too long ago are held back as stale.

A feed that cannot be compared is blocked, with the reason, and no figure is given: one of
the two is stale, the two come from different kinds of source, or too few of their bars
fall at the same times. Nothing is filled in.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import combinations, pairwise
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import canonical

from aadhi_research.strategy import indicators as library

__all__ = [
    "INDICATORS",
    "INTERVAL",
    "MIN_RETURNS",
    "MODEL_VERSION",
    "STATEMENT",
    "Series",
    "correlation",
    "describe",
    "events",
    "indicators",
    "regime",
]

MODEL_VERSION: Final = "market-context@2"
INDICATORS: Final = (
    ("SMA", 20),
    ("EMA", 20),
    ("RSI", 14),
    ("ROC", 10),
    ("BOLLINGER_UPPER", 20),
    ("BOLLINGER_LOWER", 20),
)
"""Kind and period. The bands are two standard deviations wide. Indicators that need the
high and low of a bar are left out: only closes are read here."""
NEWS_STALE_AFTER: Final = timedelta(hours=24)
"""Headlines read from their source longer ago than this are not shown."""
MIN_RETURNS: Final = 30
"""Fewer returns than this give no regime and no correlation."""
MIN_HALF: Final = 15
MIN_OVERLAP: Final = Decimal("0.8")
"""Share of the longer series' bars that must fall at the same times in both."""
HIGH_VOLATILITY: Final = Decimal("1.5")
LOW_VOLATILITY: Final = Decimal("0.67")
INTERVAL: Final = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "1d": timedelta(days=1),
}
_STALE_AFTER: Final = {
    **{name: 3 * size for name, size in INTERVAL.items()},
    "1d": timedelta(days=5),
}
"""How long after its end the latest bar still counts as current. Daily bars allow for a
weekend and a holiday."""
_Z90: Final = Decimal("1.645")
_PLACES: Final = Decimal("0.000001")
_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
STATEMENT: Final = (
    "A description of the bars named here, by fixed rules. It is not a forecast and not "
    "advice, and it says nothing about what any strategy will earn. Events are shown with "
    "their source and are not used in any figure; headlines are third-party text."
)


@dataclass(frozen=True, slots=True)
class Series:
    instrument_id: str
    data_source: str
    bars: tuple[tuple[datetime, Decimal], ...]
    """Bar start and close, oldest first."""

    @property
    def data_version(self) -> str:
        """A hash of exactly the bars used."""
        return canonical.sha256_hex(
            {
                "instrument_id": self.instrument_id,
                "data_source": self.data_source,
                "bars": [[start.isoformat(), format(close, "f")] for start, close in self.bars],
            }
        )


def rounded_text(value: Decimal, places: Decimal = _PLACES) -> str:
    """Rounded, and never "-0.000000": a signed record must read like the answer it is about."""
    rounded = value.quantize(places)
    return format(abs(rounded) if rounded.is_zero() else rounded, "f")


def _returns(closes: Sequence[Decimal]) -> list[Decimal]:
    return [b / a - _ONE for a, b in pairwise(closes) if a > 0]


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, _ZERO) / len(values)


def _spread(values: Sequence[Decimal]) -> Decimal:
    """Sample standard deviation."""
    mean = _mean(values)
    return (sum(((v - mean) ** 2 for v in values), _ZERO) / (len(values) - 1)).sqrt()


def _stale(series: Series, interval: str, now: datetime) -> bool:
    if not series.bars:
        return True
    return now - (series.bars[-1][0] + INTERVAL[interval]) > _STALE_AFTER[interval]


def indicators(series: Series) -> list[dict[str, Any]]:
    """Each indicator of ``INDICATORS`` at the latest bar. None when the bars are too few."""
    closes = [close for _, close in series.bars]
    found = []
    for kind, period in INDICATORS:
        values = library.compute(kind, period, source=closes, high=closes, low=closes, close=closes)
        latest = values[-1] if values else None
        found.append(
            {
                "kind": kind,
                "period": period,
                "bar": series.bars[-1][0] if series.bars else None,
                "value": format(latest, "f") if latest is not None else None,
            }
        )
    return found


def events(
    series: Series,
    interval: str,
    now: datetime,
    actions: Sequence[models.CorporateAction] | None,
    news: models.NewsList | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The events of one instrument and the state of the two feeds they came from.

    ``None`` for a feed means it could not be read. Nothing is filled in for it.
    """
    first = series.bars[0][0] if series.bars else None
    last = series.bars[-1][0] + INTERVAL[interval] if series.bars else None
    rows: list[dict[str, Any]] = []
    feeds: list[dict[str, Any]] = []

    def feed(name: str, reason: str | None, as_of: datetime | None = None) -> None:
        feeds.append(
            {
                "instrument_id": series.instrument_id,
                "feed": name,
                "available": reason is None,
                "reason": reason,
                "as_of": as_of,
            }
        )

    if actions is None:
        feed("CORPORATE_ACTIONS", "SOURCE_UNAVAILABLE")
    else:
        feed("CORPORATE_ACTIONS", None, now)
        for action in actions:
            day: date = action.ex_date
            rows.append(
                {
                    "instrument_id": series.instrument_id,
                    "kind": action.type.value,
                    "date": day,
                    "seen_at": action.recorded_at,
                    "origin": action.origin.value,
                    "source": action.data_source.value,
                    "reference": action.corporate_action_id,
                    "publisher": None,
                    "title": None,
                    "simulated": action.simulated,
                    "in_window": first is not None
                    and last is not None
                    and first.date() <= day <= last.date(),
                }
            )
    if news is None:
        feed("NEWS", "SOURCE_UNAVAILABLE")
    elif not news.available:
        feed("NEWS", news.reason or "SOURCE_UNAVAILABLE", news.as_of)
    elif news.source is None or news.as_of is None or now - news.as_of > NEWS_STALE_AFTER:
        # Without a named source or a reading time there is no provenance to show.
        feed("NEWS", "STALE_FEED" if news.source and news.as_of else "NO_PROVENANCE", news.as_of)
    else:
        feed("NEWS", None, news.as_of)
        for item in news.items:
            seen = item.seen_at.astimezone(UTC)
            rows.append(
                {
                    "instrument_id": series.instrument_id,
                    "kind": "NEWS",
                    "date": seen.date(),
                    "seen_at": seen,
                    "origin": "PUBLISHER",
                    "source": news.source.name,
                    "reference": item.url,
                    "publisher": item.publisher,
                    "title": item.title,
                    "simulated": False,
                    "in_window": first is not None and last is not None and first <= seen <= last,
                }
            )
    rows.sort(key=lambda row: (row["date"], row["kind"], row["reference"] or ""))
    return rows, feeds


def regime(series: Series, interval: str, now: datetime) -> dict[str, Any]:
    closes = [close for _, close in series.bars]
    returns = _returns(closes)
    stale = _stale(series, interval, now)
    answer: dict[str, Any] = {
        "instrument_id": series.instrument_id,
        "data_source": series.data_source,
        "data_version": series.data_version,
        "bars": len(series.bars),
        "first_bar": series.bars[0][0] if series.bars else None,
        "last_bar": series.bars[-1][0] if series.bars else None,
        "stale": stale,
        "trend": None,
        "mean_return": None,
        "mean_return_low": None,
        "mean_return_high": None,
        "volatility": None,
        "volatility_regime": None,
        "volatility_ratio": None,
        "indicators": indicators(series),
        "reasons": ["STALE_FEED"] if stale else [],
    }
    if len(returns) < MIN_RETURNS:
        answer["reasons"].append("NOT_ENOUGH_DATA")
        return answer
    with localcontext() as context:
        context.prec = 34
        mean, spread = _mean(returns), _spread(returns)
        half = _Z90 * spread / Decimal(len(returns)).sqrt()
        low, high = rounded_text(mean - half), rounded_text(mean + half)
        answer |= {
            # Judged on the figures as published. A range that starts at 0 shows no rise, also
            # when an unpublished digit is above it.
            "trend": "UP" if Decimal(low) > 0 else "DOWN" if Decimal(high) < 0 else "SIDEWAYS",
            "mean_return": rounded_text(mean),
            "mean_return_low": low,
            "mean_return_high": high,
            "volatility": rounded_text(spread),
        }
        if spread == 0:
            answer["reasons"].append("NO_VARIATION")
            return answer
        ratio = _spread(returns[-max(len(returns) // 3, 2) :]) / spread
        answer |= {
            "volatility_ratio": rounded_text(ratio),
            "volatility_regime": (
                "HIGH" if ratio >= HIGH_VOLATILITY else "LOW" if ratio <= LOW_VOLATILITY else "NORMAL"
            ),
        }  # fmt: skip
    return answer


def _atanh(r: Decimal) -> Decimal:
    return ((_ONE + r) / (_ONE - r)).ln() / 2


def _tanh(z: Decimal) -> Decimal:
    doubled = (2 * z).exp()
    return (doubled - _ONE) / (doubled + _ONE)


def _pearson(a: Sequence[Decimal], b: Sequence[Decimal]) -> Decimal | None:
    """None when either side does not vary: there is then no correlation to speak of."""
    mean_a, mean_b = _mean(a), _mean(b)
    da, db = [x - mean_a for x in a], [y - mean_b for y in b]
    var_a, var_b = sum((x * x for x in da), _ZERO), sum((y * y for y in db), _ZERO)
    if var_a == 0 or var_b == 0:
        return None
    r = sum((x * y for x, y in zip(da, db, strict=True)), _ZERO) / (var_a * var_b).sqrt()
    return max(min(r, _ONE), -_ONE)


def _range(r: Decimal, n: int) -> tuple[Decimal, Decimal]:
    if abs(r) == 1:
        return r, r
    z, half = _atanh(r), _Z90 / Decimal(n - 3).sqrt()
    return _tanh(z - half), _tanh(z + half)


def _decay(a: Sequence[Decimal], b: Sequence[Decimal]) -> dict[str, Any]:
    middle = len(a) // 2
    blank = {"earlier": None, "recent": None, "change": None}
    if middle < MIN_HALF:
        return {**blank, "drift": "NOT_ENOUGH_DATA"}
    earlier, recent = _pearson(a[:middle], b[:middle]), _pearson(a[middle:], b[middle:])
    if earlier is None or recent is None:
        return {**blank, "drift": "NOT_ENOUGH_DATA"}
    shown = {
        "earlier": rounded_text(earlier),
        "recent": rounded_text(recent),
        "change": rounded_text(recent - earlier),
    }
    if abs(earlier) == 1 or abs(recent) == 1:
        return {**shown, "drift": "STABLE" if earlier == recent else "DRIFT"}
    chance = _Z90 * (_ONE / (middle - 3) + _ONE / (len(a) - middle - 3)).sqrt()
    moved = abs(_atanh(recent) - _atanh(earlier)) > chance
    return {**shown, "drift": "DRIFT" if moved else "STABLE"}


def correlation(a: Series, b: Series, interval: str, now: datetime) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "instrument_ids": [a.instrument_id, b.instrument_id],
        "aligned_bars": 0,
        "first_bar": None,
        "last_bar": None,
        "correlation": None,
        "low": None,
        "high": None,
        "earlier": None,
        "recent": None,
        "change": None,
        "drift": None,
        "blocked": True,
        "reasons": [],
    }
    reasons: list[str] = answer["reasons"]
    if _stale(a, interval, now) or _stale(b, interval, now):
        reasons.append("STALE_FEED")
    if a.data_source != b.data_source:
        reasons.append("MISMATCHED_SOURCE")
    closes_b = dict(b.bars)
    shared = [(start, close, closes_b[start]) for start, close in a.bars if start in closes_b]
    answer["aligned_bars"] = len(shared)
    if shared:
        answer["first_bar"], answer["last_bar"] = shared[0][0], shared[-1][0]
    longest = max(len(a.bars), len(b.bars))
    if longest == 0 or Decimal(len(shared)) / longest < MIN_OVERLAP:
        reasons.append("MISALIGNED_FEEDS")
    if reasons:
        return answer
    # Returns between consecutive shared bars, so both sides cover the same moments.
    pairs = [
        (close_a / last_a - _ONE, close_b / last_b - _ONE)
        for (_, last_a, last_b), (_, close_a, close_b) in pairwise(shared)
        if last_a > 0 and last_b > 0
    ]
    answer["blocked"] = False
    if len(pairs) < MIN_RETURNS:
        reasons.append("NOT_ENOUGH_DATA")
        return answer
    side_a, side_b = [x for x, _ in pairs], [y for _, y in pairs]
    with localcontext() as context:
        context.prec = 34
        r = _pearson(side_a, side_b)
        if r is None:
            reasons.append("NO_VARIATION")
            return answer
        low, high = _range(r, len(pairs))
        answer |= {
            "correlation": rounded_text(r),
            "low": rounded_text(low),
            "high": rounded_text(high),
        }
        answer |= _decay(side_a, side_b)
    return answer


def describe(
    series: Sequence[Series],
    interval: str,
    now: datetime,
    found: Sequence[tuple[Sequence[models.CorporateAction] | None, models.NewsList | None]] = (),
) -> dict[str, Any]:
    """``found`` holds, per series, what the two event feeds gave. Left out, no feed was read."""
    rows: list[dict[str, Any]] = []
    feeds: list[dict[str, Any]] = []
    for one, (actions, news) in zip(series, found or [(None, None)] * len(series), strict=True):
        more_rows, more_feeds = events(one, interval, now, actions, news)
        rows += more_rows
        feeds += more_feeds
    return {
        "model_version": MODEL_VERSION,
        "interval": interval,
        "as_of": now,
        "instruments": [regime(one, interval, now) for one in series],
        "correlations": [correlation(a, b, interval, now) for a, b in combinations(series, 2)],
        "events": rows,
        "event_feeds": feeds,
        "statement": STATEMENT,
    }
