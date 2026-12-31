"""Deterministic synthetic market generator.

Every price is a pure function of (generator version, seed, instrument, time), so the same
request returns the same answer on any machine at any time. That is what makes a backtest
reproducible (AT-04) and lets a test pin a price.

How a price is made, in short:

1. Each trading day gets a daily log-return from a hash of the day, scaled by the
   instrument's volatility and by the week's regime (calm, trending up, trending down,
   volatile), with a weak pull towards the instrument's base price so that years of history
   stay in a sensible range.
2. Inside a day, the minute-by-minute path is a random walk pinned at both ends (a Brownian
   bridge) from the day's open to its close. Venues with a closing bell open with a gap.
3. Wider candles are built from the one-minute bars, so every interval agrees exactly.

All random numbers come from SHAKE-256 and all arithmetic is integer or ``Decimal``. No
float is involved, so results do not depend on the processor or the C library.

The generator knows its own future. Nothing here is ever returned for a time after ``now``:
only bars that have completed are served.

These prices are made up. They say nothing about any real market, and results obtained on
them are not evidence that a strategy works on one.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from enum import StrEnum
from itertools import accumulate, pairwise
from math import isqrt

from aadhi_contracts import models
from aadhi_sdk.calendars import Session, TradingCalendar, get_calendar
from aadhi_sdk.money import Rounding, quantize_to_step

from aadhi_data.instruments import SyntheticProfile

__all__ = ["ANCHOR", "GENERATOR_VERSION", "INTERVAL_MINUTES", "Regime", "SyntheticMarket"]

GENERATOR_VERSION = 1
"""Part of every hash. Raise it whenever a change would alter a generated price."""

ANCHOR = date(2022, 1, 3)
"""First day of synthetic history. Nothing exists before it."""

INTERVAL_MINUTES: dict[models.CandleInterval, int | None] = {
    models.CandleInterval.field_1m: 1,
    models.CandleInterval.field_5m: 5,
    models.CandleInterval.field_15m: 15,
    models.CandleInterval.field_1h: 60,
    models.CandleInterval.field_1d: None,  # the whole session
}

_SCALE = 10**12  # log-prices are integers in units of 1e-12
_CTX = Context(prec=28, rounding=ROUND_HALF_EVEN)
_Z_BYTES, _Z_MEAN, _Z_SD = 12, 1530, 256  # sum of 12 bytes: mean 1530, deviation about 256
_MINUTE_BYTES = _Z_BYTES + 3
_MEAN_REVERSION_PPM = 4000
_PATH_CACHE_DAYS = 48
_MINUTE = timedelta(minutes=1)
_GAP_WINDOW = 30
"""Minutes of a session in which at most one gap between two exchanges opens and closes."""
_GAP_ODDS = 6
"""One window in this many has a gap. The number is ours, not measured anywhere (ADR 0094)."""


class Regime(StrEnum):
    CALM = "CALM"
    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    VOLATILE = "VOLATILE"


_REGIME_WHEEL = (
    Regime.CALM, Regime.CALM, Regime.CALM, Regime.CALM,
    Regime.TREND_UP, Regime.TREND_DOWN, Regime.VOLATILE, Regime.VOLATILE,
)  # fmt: skip
_VOLATILITY_PERMILLE = {
    Regime.CALM: 700, Regime.TREND_UP: 1000, Regime.TREND_DOWN: 1000, Regime.VOLATILE: 1800,
}  # fmt: skip
_DRIFT_PERMILLE = {
    Regime.CALM: 0,
    Regime.TREND_UP: 250,
    Regime.TREND_DOWN: -250,
    Regime.VOLATILE: 0,
}


def _z(buffer: bytes, offset: int) -> int:
    """A roughly normal integer with mean 0 and deviation ``_Z_SD``."""
    return sum(buffer[offset : offset + _Z_BYTES]) - _Z_MEAN


@dataclass(frozen=True, slots=True)
class _DayPath:
    """One trading day in log-price integers and lots."""

    session: Session
    x: list[int]  # minute boundaries, len minutes + 1
    high: list[int]  # per one-minute bar
    low: list[int]
    lots: list[int]
    lots_before: list[int]  # volume before each minute, len minutes + 1
    step: int  # one-minute deviation


@dataclass(frozen=True, slots=True)
class _DayBar:
    open: int
    high: int
    low: int
    close: int
    lots: int


class _Series:
    """Everything derived for one instrument."""

    def __init__(
        self,
        seed: str,
        instrument: models.Instrument,
        profile: SyntheticProfile,
        origin: _Series | None = None,
    ) -> None:
        if instrument.calendar is None:
            raise ValueError("a synthetic instrument needs a calendar")
        if (origin is None) != (profile.mirrors is None):
            raise ValueError("a mirrored instrument needs the series it follows")
        self._origin = origin
        self._gap = int((profile.gap_pct * _SCALE / 100).to_integral_value())
        self.instrument = instrument
        self.calendar: TradingCalendar = get_calendar(instrument.calendar)
        self.tick = instrument.tick_size
        self.lot = instrument.lot_size
        self._key = f"{GENERATOR_VERSION}|{seed}|{instrument.instrument_id}|".encode()
        self._base = int(_CTX.ln(profile.base_price).scaleb(12).to_integral_value())
        self._sigma = int((profile.daily_volatility * _SCALE).to_integral_value())
        self._gap_ppm = int((profile.overnight_gap_ratio * 10**6).to_integral_value())
        self._spread_bps = profile.spread_bps
        self._base_lots = max(1, int((profile.volume_per_minute / self.lot).to_integral_value()))
        self._closes: list[int] = []
        self._paths: OrderedDict[int, _DayPath] = OrderedDict()
        self._bars: dict[int, _DayBar] = {}
        self._lock = threading.Lock()

    # -- randomness -------------------------------------------------------------------

    def draw(self, tag: str, size: int) -> bytes:
        return hashlib.shake_256(self._key + tag.encode()).digest(size)

    def regime(self, index: int) -> Regime:
        return _REGIME_WHEEL[self.draw(f"W{index // 7}", 1)[0] % len(_REGIME_WHEEL)]

    def _day_sigma(self, index: int) -> int:
        return self._sigma * _VOLATILITY_PERMILLE[self.regime(index)] // 1000

    def seconds(self, index: int, minute: int) -> bytes:
        """The small moves within a minute: those of the exchange it follows, if it follows
        one, so that nothing but the gap sets the two prices apart."""
        source = self._origin if self._origin is not None else self
        return source.draw(f"Q{index}|{minute}", 62)

    # -- daily closes -----------------------------------------------------------------

    def _close(self, index: int) -> int:
        """Log close of day ``index`` (days since the anchor); the base price before it."""
        if self._origin is not None:
            return self._origin._close(index)
        if index < 0:
            return self._base
        with self._lock:
            closes = self._closes
            while len(closes) <= index:
                i = len(closes)
                previous = closes[-1] if closes else self._base
                if not self.calendar.is_trading_day(ANCHOR + timedelta(days=i)):
                    closes.append(previous)
                    continue
                sigma = self._day_sigma(i)
                drift = sigma * _DRIFT_PERMILLE[self.regime(i)] // 1000
                shock = sigma * _z(self.draw(f"D{i}", _Z_BYTES), 0) // _Z_SD
                pull = (previous - self._base) * _MEAN_REVERSION_PPM // 10**6
                closes.append(previous + drift + shock - pull)
            return closes[index]

    # -- one day ----------------------------------------------------------------------

    def path(self, index: int) -> _DayPath | None:
        session = self.calendar.session(ANCHOR + timedelta(days=index)) if index >= 0 else None
        if session is None:
            return None
        with self._lock:
            cached = self._paths.get(index)
            if cached is not None:
                self._paths.move_to_end(index)
                return cached
        built = self._build(index, session)
        with self._lock:
            self._paths[index] = built
            while len(self._paths) > _PATH_CACHE_DAYS:
                self._paths.popitem(last=False)
        return built

    def _away(self, index: int, n: int) -> list[int]:
        """How far this exchange's price is from the one it follows, at each minute boundary.
        Most of the time next to nothing. Now and then a gap opens, for a few minutes. A
        session starts and ends without one, so the two agree on every opening and close."""
        noise = self.draw(f"N{index}", n + 1)
        away = [(b - 128) * self._gap // (128 * 100) for b in noise]
        for window in range(n // _GAP_WINDOW):
            odds, begins, lasts, size, side = self.draw(f"A{index}|{window}", 5)
            if odds % _GAP_ODDS:
                continue
            length = 3 + lasts % 6
            first = window * _GAP_WINDOW + 1 + begins % (_GAP_WINDOW - length - 1)
            peak = self._gap * (64 + size * 3 // 4) // 256 * (1 if side % 2 else -1)
            for k in range(length + 1):
                # Opens within a minute and closes little by little.
                away[first + k] += peak * (length - k) // length if k else 0
        away[0] = away[n] = 0
        return away

    def _follow(self, index: int, session: Session) -> _DayPath:
        """A day of an instrument that is the same thing as another, on a second exchange."""
        assert self._origin is not None
        path = self._origin.path(index)
        assert path is not None
        away = self._away(index, session.minutes)
        pairs = list(pairwise(away))
        return _DayPath(
            session,
            [x + d for x, d in zip(path.x, away, strict=True)],
            [h + max(pair) for h, pair in zip(path.high, pairs, strict=True)],
            [low + min(pair) for low, pair in zip(path.low, pairs, strict=True)],
            path.lots,
            path.lots_before,
            path.step,
        )

    def _build(self, index: int, session: Session) -> _DayPath:
        if self._origin is not None:
            return self._follow(index, session)
        n = session.minutes
        sigma = self._day_sigma(index)
        previous, close = self._close(index - 1), self._close(index)
        gap = sigma * self._gap_ppm * _z(self.draw(f"G{index}", _Z_BYTES), 0) // (_Z_SD * 10**6)
        opening = previous + gap
        buffer = self.draw(f"M{index}", n * _MINUTE_BYTES)
        size = _MINUTE_BYTES
        steps = [sum(buffer[o : o + _Z_BYTES]) - _Z_MEAN for o in range(0, n * size, size)]
        walk = [0, *accumulate(steps)]
        total = walk[n]
        unit = sigma // isqrt(n)
        span = close - opening
        x = [
            opening + k * span // n + unit * (walk[k] - k * total // n) // _Z_SD
            for k in range(n + 1)
        ]
        up, down, noise = (
            buffer[_Z_BYTES::size],
            buffer[_Z_BYTES + 1 :: size],
            buffer[_Z_BYTES + 2 :: size],
        )
        highs = [max(a, b) + unit * w // 512 for a, b, w in zip(x, x[1:], up, strict=False)]
        lows = [min(a, b) - unit * w // 512 for a, b, w in zip(x, x[1:], down, strict=False)]
        # Busier at the open and close of a session; flat on a venue that never closes.
        if self.calendar.continuous:
            shape = [100] * n
        else:
            shape = [60 + 180 * abs(2 * k - (n - 1)) // max(n - 1, 1) for k in range(n)]
        scale = self._base_lots * _VOLATILITY_PERMILLE[self.regime(index)]
        lots = [
            scale * s * (256 + 4 * abs(z)) * (128 + v) // (100 * 1056 * 256 * 1000)
            for s, z, v in zip(shape, steps, noise, strict=True)
        ]
        before = [0, *accumulate(lots)]
        return _DayPath(session, x, highs, lows, lots, before, unit)

    def day_bar(self, index: int) -> _DayBar | None:
        cached = self._bars.get(index)
        if cached is not None:
            return cached
        path = self.path(index)
        if path is None:
            return None
        bar = _DayBar(path.x[0], max(path.high), min(path.low), path.x[-1], path.lots_before[-1])
        self._bars[index] = bar
        return bar

    # -- prices -----------------------------------------------------------------------

    def price(self, log_price: int, rounding: Rounding = Rounding.HALF_EVEN) -> Decimal:
        raw = _CTX.exp(Decimal(log_price).scaleb(-12, _CTX))
        return max(self.tick, quantize_to_step(raw, self.tick, rounding))

    def candle(
        self, start: datetime, opening: int, high: int, low: int, close: int, lots: int
    ) -> models.Candle:
        return models.Candle(
            start=start,
            open=self.price(opening),
            high=self.price(high, Rounding.UP),
            low=self.price(low, Rounding.DOWN),
            close=self.price(close),
            volume=self.lot * lots,
        )

    def half_spread_ticks(self, last: Decimal) -> int:
        ticks = (last * self._spread_bps / (20000 * self.tick)).to_integral_value(ROUND_HALF_EVEN)
        return max(1, int(ticks))

    @property
    def depth_lots(self) -> int:
        return max(1, self._base_lots // 50)


class SyntheticMarket:
    """Candles and quotes for synthetic instruments. Safe to share between requests."""

    def __init__(self, seed: str = "aadhi-synthetic-market") -> None:
        self._seed = seed
        self._origins: dict[str, tuple[models.Instrument, SyntheticProfile]] = {}
        self._series: dict[str, _Series] = {}
        self._lock = threading.Lock()

    def know(self, instrument: models.Instrument, profile: SyntheticProfile) -> None:
        """Name an instrument that others mirror, before any of those is priced."""
        self._origins[instrument.instrument_id] = (instrument, profile)

    def _get(self, instrument: models.Instrument, profile: SyntheticProfile) -> _Series:
        if instrument.data_source is not models.DataSource.SYNTHETIC:
            # Rule: synthetic prices exist only for instruments declared synthetic.
            raise ValueError(
                f"{instrument.venue}:{instrument.symbol} is not a synthetic instrument"
            )
        origin = None
        if profile.mirrors is not None:
            origin = self._get(*self._origins[profile.mirrors])
        with self._lock:
            series = self._series.get(instrument.instrument_id)
            if series is None:
                series = _Series(self._seed, instrument, profile, origin)
                self._series[instrument.instrument_id] = series
            return series

    @staticmethod
    def _index(day: date) -> int:
        return (day - ANCHOR).days

    def regime_at(
        self, instrument: models.Instrument, profile: SyntheticProfile, moment: datetime
    ) -> Regime:
        """The regime in force at ``moment``. For tests and diagnostics; not served."""
        series = self._get(instrument, profile)
        return series.regime(max(0, self._index(series.calendar.local_date(moment))))

    def candles(
        self,
        instrument: models.Instrument,
        profile: SyntheticProfile,
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        *,
        now: datetime,
        limit: int = 500,
    ) -> tuple[list[models.Candle], datetime | None]:
        """Completed candles whose start is in ``[start, end)``, oldest first.

        Returns at most ``limit`` candles and, when more exist, the start of the next one.
        A candle is included only if it had closed by ``now``.
        """
        series = self._get(instrument, profile)
        anchor_open = datetime(ANCHOR.year, ANCHOR.month, ANCHOR.day, tzinfo=UTC) - timedelta(
            days=1
        )
        start = max(start, anchor_open)
        end = min(end, now)
        minutes = INTERVAL_MINUTES[interval]
        found: list[models.Candle] = []
        for session in series.calendar.sessions_between(start, end):
            index = self._index(session.trading_date)
            if index < 0:
                continue
            if minutes is None:
                if not (start <= session.open < end and session.close <= now):
                    continue
                bar = series.day_bar(index)
                if bar is None:  # pragma: no cover - the session exists
                    continue
                found.append(
                    series.candle(session.open, bar.open, bar.high, bar.low, bar.close, bar.lots)
                )
            else:
                path = series.path(index)
                if path is None:  # pragma: no cover - the session exists
                    continue
                n = session.minutes
                first = max(0, int((start - session.open).total_seconds() + 59) // 60)
                bucket = (first + minutes - 1) // minutes
                while bucket * minutes < n and len(found) <= limit:
                    a, b = bucket * minutes, min((bucket + 1) * minutes, n)
                    opened = session.open + a * _MINUTE
                    if opened >= end or session.open + b * _MINUTE > now:
                        break
                    found.append(
                        series.candle(
                            opened,
                            path.x[a],
                            max(path.high[a:b]),
                            min(path.low[a:b]),
                            path.x[b],
                            path.lots_before[b] - path.lots_before[a],
                        )
                    )
                    bucket += 1
            if len(found) > limit:
                break
        if len(found) > limit:
            return found[:limit], found[limit].start
        return found, None

    def quote(
        self, instrument: models.Instrument, profile: SyntheticProfile, *, now: datetime
    ) -> models.Quote | None:
        """The quote at ``now``, to the second. None before the first session ever opened.

        While the venue is closed the quote is the last close, timed at that close, with no
        bid or ask: there is no book to trade against.
        """
        series = self._get(instrument, profile)
        now = now.astimezone(UTC).replace(microsecond=0)
        session = series.calendar.session_at(now)
        bid = ask = bid_size = ask_size = None
        if session is not None and self._index(session.trading_date) >= 0:
            path = series.path(self._index(session.trading_date))
            assert path is not None
            elapsed = int((now - session.open).total_seconds())
            k, second = divmod(elapsed, 60)
            jitter = series.draw(f"Q{self._index(session.trading_date)}|{k}", 62)
            log_price = path.x[k] + (path.x[k + 1] - path.x[k]) * second // 60
            if second:
                moves = series.seconds(self._index(session.trading_date), k)
                log_price += path.step * (moves[second] - 128) // 1024
            log_price = min(path.high[k], max(path.low[k], log_price))
            last = series.price(log_price)
            half = series.half_spread_ticks(last) * series.tick
            bid, ask = max(series.tick, last - half), last + half
            bid_size = series.lot * series.depth_lots * (1 + jitter[60] % 16)
            ask_size = series.lot * series.depth_lots * (1 + jitter[61] % 16)
            lots = path.lots_before[k]
            # A venue that never closes says what traded in the last 24 hours, as real ones do.
            # Counted from midnight, the market would look empty at the start of every day.
            if series.calendar.continuous and (index := self._index(session.trading_date)) > 0:
                before = series.path(index - 1)
                assert before is not None
                lots += before.lots_before[-1] - before.lots_before[k]
            volume = series.lot * lots
            as_of = now
        else:
            closed = series.calendar.last_session_closed_by(now, not_before=ANCHOR)
            if closed is None:
                return None
            bar = series.day_bar(self._index(closed.trading_date))
            assert bar is not None
            last, volume, as_of = series.price(bar.close), series.lot * bar.lots, closed.close
        return models.Quote(
            instrument_id=instrument.instrument_id,
            bid=bid,
            ask=ask,
            last=last,
            bid_size=bid_size,
            ask_size=ask_size,
            volume=volume,
            currency=instrument.quote_currency,
            as_of=as_of,
            received_at=now,
            stale=False,
            data_source=models.DataSource.SYNTHETIC,
            sequence=int(as_of.timestamp()),
        )
