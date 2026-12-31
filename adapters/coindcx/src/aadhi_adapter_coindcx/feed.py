"""CoinDCX public prices as a ``MarketDataAdapter`` (decision record 0015).

What this module may do is deliberately small:

- It sends ``GET`` requests to three public, unauthenticated endpoints: the ticker, the
  market details and the candles. It holds no API key and sends no credentials.
- It has no order, account, balance or withdrawal call. ``tests/guards`` checks that no
  such endpoint appears anywhere in the repository.
- Everything it returns is marked ``EXCHANGE_PUBLIC_INTERNAL``. The exchange's terms do not
  let us show its market data to other people, so the data service serves these prices only
  to a caller holding the internal scope, and the feed is switched off unless configured.

Numbers are read from the response text as ``Decimal``. A binary float never holds a price.
When the exchange is slow, wrong or down, the feed raises ``FeedUnavailable`` and stops
calling for a while. The data service then keeps the last good quotes and marks them stale.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from aadhi_contracts import models
from aadhi_sdk.adapters import CapabilityManifest

__all__ = ["VENUE", "CoinDCXFeed", "FeedUnavailable", "Settings"]

VENUE = "COINDCX"
API_BASE = "https://api.coindcx.com"
PUBLIC_BASE = "https://public.coindcx.com"
TICKER_PATH = "/exchange/ticker"
MARKETS_PATH = "/exchange/v1/markets_details"
CANDLES_PATH = "/market_data/candles"

_INTERVALS: dict[models.CandleInterval, tuple[str, timedelta]] = {
    models.CandleInterval.field_1m: ("1m", timedelta(minutes=1)),
    models.CandleInterval.field_5m: ("5m", timedelta(minutes=5)),
    models.CandleInterval.field_15m: ("15m", timedelta(minutes=15)),
    models.CandleInterval.field_1h: ("1h", timedelta(hours=1)),
    models.CandleInterval.field_1d: ("1d", timedelta(days=1)),
}
_PAGE = 1000  # the most candles the exchange returns for one request
# Intervals the exchange refuses although it documents them (status 422 for 5m, seen from
# the beta server on 2026-12-24). They are built here from a finer interval it does serve.
_BUILT_FROM: dict[models.CandleInterval, models.CandleInterval] = {
    models.CandleInterval.field_5m: models.CandleInterval.field_1m,
}
_MAX_WINDOWS = 8  # empty windows skipped before a page is returned as it is


# Instrument, interval, and the starts of the first and the last candle that can be in it.
_Span = tuple[str, models.CandleInterval, datetime, datetime]


class FeedUnavailable(Exception):
    """The exchange did not give a usable answer. Carries no response content."""


@dataclass(frozen=True, slots=True)
class Settings:
    timeout_seconds: float = 4.0
    ticker_max_age: timedelta = timedelta(seconds=2)  # one ticker call serves every symbol
    markets_max_age: timedelta = timedelta(hours=1)
    max_response_bytes: int = 16 * 1024 * 1024
    backoff_first: timedelta = timedelta(seconds=2)
    backoff_longest: timedelta = timedelta(minutes=2)
    rate_limit_longest: timedelta = timedelta(minutes=10)
    poll_seconds: float = 2.0
    candles_max_age: timedelta = timedelta(minutes=10)  # or one candle, if that is shorter
    candle_settles: timedelta = timedelta(seconds=15)  # its last trades can reach us late
    built_candle_settles: timedelta = timedelta(minutes=1)
    candles_kept: int = 20_000  # over all remembered answers


def _decimal(value: Any) -> Decimal | None:
    """A finite decimal, or None. Floats are refused: they have already lost the digits."""
    if value is None or isinstance(value, (bool, float)):
        return None
    try:
        number = Decimal(value) if isinstance(value, (str, int, Decimal)) else None
    except InvalidOperation:
        return None
    return number if number is not None and number.is_finite() else None


def _positive(value: Any) -> Decimal | None:
    number = _decimal(value)
    return number if number is not None and number > 0 else None


def _moment(value: Any) -> datetime | None:
    """Exchange timestamps come in seconds on the ticker and milliseconds on candles."""
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    seconds = number / 1000 if number >= 100_000_000_000 else number
    try:
        return datetime.fromtimestamp(float(seconds), UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _system_clock() -> datetime:
    return datetime.now(UTC)


class CoinDCXFeed:
    """Implements ``aadhi_sdk.adapters.MarketDataAdapter`` for venue ``COINDCX``."""

    def __init__(
        self,
        instruments: Sequence[models.Instrument],
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] = _system_clock,
        settings: Settings | None = None,
    ) -> None:
        for instrument in instruments:
            if (
                instrument.venue != VENUE
                or instrument.data_source is not models.DataSource.EXCHANGE_PUBLIC_INTERNAL
            ):
                raise ValueError(
                    f"{instrument.venue}:{instrument.symbol} is not an internal CoinDCX instrument"
                )
        self._instruments = {i.instrument_id: i for i in instruments}
        self._settings = settings or Settings()
        self._clock = clock
        self._client = client or httpx.AsyncClient(
            timeout=self._settings.timeout_seconds,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "market-data-client"},
        )
        self._owns_client = client is None
        self._ticker: dict[str, Mapping[str, Any]] = {}
        self._ticker_at: datetime | None = None
        self._pairs: dict[str, str] = {}
        self._pairs_at: datetime | None = None
        self._answers: dict[_Span, tuple[datetime, list[models.Candle]]] = {}
        self._on_grid: dict[tuple[str, models.CandleInterval], bool] = {}
        self._looked: set[tuple[str, models.CandleInterval]] = set()
        self._failures = 0
        self._closed_until: datetime | None = None
        self._lock = asyncio.Lock()
        self._manifest = CapabilityManifest(
            adapter="coindcx",
            version="1",
            venue=VENUE,
            kind="MARKET_DATA",
            asset_classes=frozenset({models.AssetClass.CRYPTO_SPOT}),
            countries=frozenset({"IN"}),
            supports_streaming=False,
            data_source=models.DataSource.EXCHANGE_PUBLIC_INTERNAL,
            simulated=False,
            notes="Public prices for internal testing only. No orders, accounts or keys.",
            extra={"candle_intervals": ",".join(code for code, _ in _INTERVALS.values())},
        )

    @property
    def manifest(self) -> CapabilityManifest:
        return self._manifest

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # -- transport --------------------------------------------------------------------

    async def _get(self, base: str, path: str, params: Mapping[str, str] | None = None) -> Any:
        """One GET with a time limit, a size limit and a circuit breaker."""
        now = self._clock()
        if self._closed_until is not None and now < self._closed_until:
            raise FeedUnavailable("waiting before calling the exchange again")
        try:
            response = await self._client.get(
                base + path, params=params, timeout=self._settings.timeout_seconds
            )
        except httpx.HTTPError as error:
            self._failed()
            raise FeedUnavailable(type(error).__name__) from None
        if response.status_code == 429:
            self._failed(self._retry_after(response))
            raise FeedUnavailable("rate limited")
        if response.status_code != 200:
            self._failed()
            raise FeedUnavailable(f"status {response.status_code}")
        if len(response.content) > self._settings.max_response_bytes:
            self._failed()
            raise FeedUnavailable("response too large")
        try:
            payload = json.loads(response.content, parse_float=Decimal, parse_constant=_refuse)
        except (ValueError, RecursionError):
            self._failed()
            raise FeedUnavailable("response is not JSON") from None
        self._failures = 0
        self._closed_until = None
        return payload

    def _retry_after(self, response: httpx.Response) -> timedelta | None:
        header = response.headers.get("Retry-After", "")
        if not header.isdigit():
            return None
        return min(timedelta(seconds=int(header)), self._settings.rate_limit_longest)

    def _failed(self, wait: timedelta | None = None) -> None:
        """Wait longer after each failure in a row, so a struggling exchange is left alone."""
        self._failures += 1
        backoff = self._settings.backoff_first * (2 ** min(self._failures - 1, 16))
        backoff = min(backoff, self._settings.backoff_longest)
        self._closed_until = self._clock() + max(backoff, wait or timedelta(0))

    # -- instruments ------------------------------------------------------------------

    async def list_instruments(self) -> Sequence[models.Instrument]:
        return list(self._instruments.values())

    def _instrument(self, instrument_id: str) -> models.Instrument:
        try:
            return self._instruments[instrument_id]
        except KeyError:
            raise KeyError(f"{instrument_id} is not a CoinDCX instrument") from None

    async def _pair(self, symbol: str) -> str:
        """The exchange's pair code for a symbol, for example ``I-BTC_INR`` for ``BTCINR``."""
        now = self._clock()
        fresh = self._pairs_at is not None and now - self._pairs_at < self._settings.markets_max_age
        if not fresh:
            payload = await self._get(API_BASE, MARKETS_PATH)
            if not isinstance(payload, list):
                self._failed()
                raise FeedUnavailable("market details are not a list")
            pairs = {}
            for row in payload:
                if not isinstance(row, dict) or row.get("status") != "active":
                    continue
                name, pair = row.get("symbol") or row.get("coindcx_name"), row.get("pair")
                if isinstance(name, str) and isinstance(pair, str) and _is_pair(pair):
                    pairs[name] = pair
            self._pairs, self._pairs_at = pairs, now
        try:
            return self._pairs[symbol]
        except KeyError:
            raise FeedUnavailable("the exchange does not list this market as active") from None

    # -- quotes -----------------------------------------------------------------------

    async def _load_ticker(self) -> None:
        async with self._lock:
            now = self._clock()
            if (
                self._ticker_at is not None
                and now - self._ticker_at < self._settings.ticker_max_age
            ):
                return
            payload = await self._get(API_BASE, TICKER_PATH)
            if not isinstance(payload, list):
                self._failed()
                raise FeedUnavailable("ticker is not a list")
            self._ticker = {
                row["market"]: row
                for row in payload
                if isinstance(row, dict) and isinstance(row.get("market"), str)
            }
            self._ticker_at = now

    async def best_prices(self) -> dict[str, tuple[Decimal, Decimal]]:
        """Bid and ask of every market the ticker lists, for the price gap watch (decision
        record 0095). A market without both is left out, and so is one whose time is over a
        minute old or more than five seconds behind the newest: prices are compared with each
        other, so they have to be of one moment."""
        await self._load_ticker()
        times = {m: at for m, r in self._ticker.items() if (at := _moment(r.get("timestamp")))}
        if not times:
            return {}
        oldest = max(
            self._clock() - timedelta(minutes=1), max(times.values()) - timedelta(seconds=5)
        )
        found = {}
        for market, row in self._ticker.items():
            if market not in times or times[market] < oldest:
                continue
            bid, ask = _positive(row.get("bid")), _positive(row.get("ask"))
            if bid is not None and ask is not None and bid < ask:
                found[market] = (bid, ask)
        return found

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]:
        wanted = [self._instrument(i) for i in instrument_ids]
        await self._load_ticker()
        now = self._clock()
        quotes = []
        for instrument in wanted:
            quote = self._quote(instrument, self._ticker.get(instrument.symbol), now)
            if quote is not None:
                quotes.append(quote)
        return quotes

    @staticmethod
    def _quote(
        instrument: models.Instrument, row: Mapping[str, Any] | None, now: datetime
    ) -> models.Quote | None:
        """A quote from one ticker row, or None when the row cannot be trusted."""
        if row is None:
            return None
        as_of, last = _moment(row.get("timestamp")), _positive(row.get("last_price"))
        if as_of is None or last is None:
            return None
        volume = _decimal(row.get("volume"))
        return models.Quote(
            instrument_id=instrument.instrument_id,
            bid=_positive(row.get("bid")),
            ask=_positive(row.get("ask")),
            last=last,
            volume=volume if volume is not None and volume >= 0 else None,
            currency=instrument.quote_currency,
            as_of=as_of,
            received_at=now,
            stale=False,
            data_source=models.DataSource.EXCHANGE_PUBLIC_INTERNAL,
            sequence=int(as_of.timestamp() * 1000),
        )

    async def stream_quotes(self, instrument_ids: Sequence[str]) -> AsyncIterator[models.Quote]:
        """Polls the ticker. A failed poll is skipped: the next one may succeed."""
        sent: dict[str, int] = {}
        while True:
            try:
                quotes = await self.get_quotes(instrument_ids)
            except FeedUnavailable:
                quotes = []
            for quote in quotes:
                if sent.get(quote.instrument_id) != quote.sequence:
                    sent[quote.instrument_id] = quote.sequence
                    yield quote
            await asyncio.sleep(self._settings.poll_seconds)

    # -- candles ----------------------------------------------------------------------

    async def get_candles(
        self, instrument_id: str, interval: models.CandleInterval, start: datetime, end: datetime
    ) -> Sequence[models.Candle]:
        candles, _ = await self.get_candles_page(instrument_id, interval, start, end, limit=_PAGE)
        return candles

    async def get_candles_page(
        self,
        instrument_id: str,
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        *,
        limit: int,
    ) -> tuple[list[models.Candle], datetime | None]:
        """Finished candles from ``start``, oldest first, and where the next page begins.

        The exchange returns the newest candles of a time window. To page forward, each
        request asks for a window that can hold at most ``limit`` candles.

        A finished candle does not change, and a running bot asks for the same ones every few
        seconds. So a whole answer is remembered for a short time, and the exchange is not
        asked again until another candle can have finished.
        """
        instrument = self._instrument(instrument_id)
        _, step = _INTERVALS[interval]
        code, asked_step = _INTERVALS[_BUILT_FROM.get(interval, interval)]
        parts = step // asked_step  # finer candles in one candle of the interval asked for
        pair = await self._pair(instrument.symbol)
        limit = max(1, min(limit, _PAGE // parts))
        now = self._clock()
        end = min(end, now)
        span = _span(instrument_id, interval, step, start, end, now)
        _, _, first, last = span
        if start < end and first > last and (instrument_id, interval) not in self._looked:
            # No finished candle can be in this range, if candles start on whole steps. After a
            # start nothing has shown that yet, and ranges like this one never would, so the
            # last finished candle is looked at once.
            if (instrument_id, interval) not in self._on_grid:
                await self.get_candles_page(instrument_id, interval, last, last + step, limit=1)
            self._looked.add((instrument_id, interval))
        if (known := self._remembered(span, step, now)) is not None and len(known) <= limit:
            return known, None
        for _ in range(_MAX_WINDOWS):
            if start >= end:
                return [], None
            window_end = min(end, start + step * limit)
            payload = await self._get(
                PUBLIC_BASE,
                CANDLES_PATH,
                {
                    "pair": pair,
                    "interval": code,
                    "startTime": str(int(start.timestamp() * 1000)),
                    "endTime": str(int(window_end.timestamp() * 1000) - 1),
                    "limit": str(limit * parts),
                },
            )
            if not isinstance(payload, list):
                self._failed()
                raise FeedUnavailable("candles are not a list")
            fine: dict[datetime, models.Candle] = {}
            for row in payload:
                candle = _candle(row) if isinstance(row, dict) else None
                if candle is not None:
                    fine[candle.start] = candle
            found: dict[datetime, models.Candle] = {}
            for candle in fine.values() if parts == 1 else _joined(fine, step):
                if not start <= candle.start < window_end:
                    continue
                if candle.start + step > now:
                    continue  # still forming
                if parts > 1 and candle.start + step > window_end:
                    continue  # built from only part of its span: the range asked for ends in it
                found[candle.start] = candle
            following = window_end if window_end < end else None
            if found or following is None:
                items = [found[key] for key in sorted(found)]
                self._remember(span, step, items, now, whole=following is None)
                return items, following
            start = window_end
        return [], start

    def _remembered(self, span: _Span, step: timedelta, now: datetime) -> list[models.Candle] | None:  # fmt: skip
        """The finished candles of ``span`` without asking the exchange, or None."""
        instrument_id, interval, first, last = span
        if not self._on_grid.get((instrument_id, interval)):
            return None
        if first > last:
            return []  # no candle both starts in this range and has finished
        at, items = self._answers.get(span, (None, []))
        if at is None or not timedelta(0) <= now - at < min(step, self._settings.candles_max_age):
            return None
        return list(items)

    def _remember(
        self, span: _Span, step: timedelta, items: list[models.Candle], now: datetime, *, whole: bool
    ) -> None:  # fmt: skip
        instrument_id, interval, _, last = span
        if items:
            # Remembering relies on candles that start on whole steps, as the exchange's do.
            # If one ever does not, every request goes to the exchange again.
            on_grid = all((c.start - _EPOCH) % step == timedelta(0) for c in items)
            seen = self._on_grid.get((instrument_id, interval), True)
            self._on_grid[instrument_id, interval] = seen and on_grid
        # The last candle can be late. An answer without it is not remembered.
        if not whole or not items or items[-1].start != last:
            return
        # It can also be there before its last trades are. In a candle built from minutes, a
        # minute that is late looks the same as one without trades.
        built = interval in _BUILT_FROM
        settles = self._settings.built_candle_settles if built else self._settings.candle_settles
        if now - (last + step) < settles:
            return
        self._answers.pop(span, None)
        self._answers[span] = (now, list(items))
        kept = sum(len(held) for _, held in self._answers.values())
        while kept > self._settings.candles_kept:
            kept -= len(self._answers.pop(next(iter(self._answers)))[1])

    async def health(self) -> bool:
        return self._closed_until is None or self._clock() >= self._closed_until


def _refuse(_: str) -> Any:
    raise ValueError("not a number")


def _is_pair(pair: str) -> bool:
    return 0 < len(pair) <= 40 and all(c.isalnum() or c in "-_" for c in pair)


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _span(
    instrument_id: str, interval: models.CandleInterval, step: timedelta,
    start: datetime, end: datetime, now: datetime,
) -> _Span:  # fmt: skip
    """What a request comes down to: the first and the last candle that can answer it. Two
    requests with the same span have the same answer."""
    first = start + (_EPOCH - start) % step
    latest = min(end - timedelta(microseconds=1), now - step)
    return instrument_id, interval, first, latest - (latest - _EPOCH) % step


def _joined(fine: Mapping[datetime, models.Candle], step: timedelta) -> list[models.Candle]:
    """Candles of ``step`` built from finer ones: first open, last close, the highest high,
    the lowest low and the volumes added. A span in which nothing traded has no candle, as
    on the exchange itself."""
    groups: dict[datetime, list[models.Candle]] = {}
    for start in sorted(fine):
        groups.setdefault(start - (start - _EPOCH) % step, []).append(fine[start])
    return [
        models.Candle(
            start=start,
            open=group[0].open,
            high=max(c.high for c in group),
            low=min(c.low for c in group),
            close=group[-1].close,
            volume=sum((c.volume for c in group), Decimal(0)),
        )
        for start, group in groups.items()
    ]


def _candle(row: Mapping[str, Any]) -> models.Candle | None:
    start = _moment(row.get("time"))
    opening, high = _exact(row.get("open")), _exact(row.get("high"))
    low, close = _exact(row.get("low")), _exact(row.get("close"))
    volume = _exact(row.get("volume"), allow_zero=True)
    if start is None or opening is None or high is None or low is None or close is None:
        return None
    if volume is None or not low <= min(opening, close) <= max(opening, close) <= high:
        return None
    return models.Candle(start=start, open=opening, high=high, low=low, close=close, volume=volume)


def _exact(value: Any, *, allow_zero: bool = False) -> Decimal | None:
    """Candle numbers arrive as JSON numbers, which were parsed straight to ``Decimal``."""
    number = _decimal(value)
    if number is None or number < 0 or (number == 0 and not allow_zero):
        return None
    return number
