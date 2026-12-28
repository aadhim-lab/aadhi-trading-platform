"""One gentle check of the price feed against the live exchange.

    python -m aadhi_adapter_coindcx.check
    python -m aadhi_adapter_coindcx.check --history

Run it on a machine that may reach the exchange, before the feed is switched on and after
the exchange changes its API. It makes about ten public ``GET`` requests, two seconds
apart, with no key, and prints one JSON report. It exits 0 when every check passed.

The report holds counts, ages and pass or fail, and on a failure the names of the fields
the exchange sent. It holds no prices: the exchange's terms do not allow its market data to
be passed on, and a report tends to be pasted into a ticket.

With ``--history`` it reports instead how far back the daily candles of every seeded market
go: the first and last day, how many days there are and how many are missing between them.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from aadhi_adapter_coindcx.feed import VENUE, CoinDCXFeed, FeedUnavailable

__all__ = ["MARKETS", "history", "run"]

# The markets in the data service's seed: symbol, base and quote currency.
MARKETS = (
    ("BTCINR", "BTC", "INR"), ("ETHINR", "ETH", "INR"), ("SOLINR", "SOL", "INR"),
    ("XRPINR", "XRP", "INR"), ("BTCUSDT", "BTC", "USDT"), ("ETHUSDT", "ETH", "USDT"),
)  # fmt: skip
PAUSE_SECONDS = 2.0
MAX_QUOTE_AGE = timedelta(minutes=10)
HISTORY_YEARS = 10  # the longest range the data service accepts
MAX_HISTORY_PAGES = 12
MAX_GAP_TO_CANDLE = Decimal("0.05")  # the ticker and the newest candle are one market


def _instruments() -> list[models.Instrument]:
    return [
        models.Instrument.model_validate(
            {
                "instrument_id": new_id("instrument"), "symbol": symbol, "venue": VENUE,
                "asset_class": "CRYPTO_SPOT", "base_currency": base, "quote_currency": quote,
                "tick_size": "0.0001", "lot_size": "0.00001", "calendar": "24x7",
                "status": "ACTIVE", "data_source": "EXCHANGE_PUBLIC_INTERNAL",
            }
        )
        for symbol, base, quote in MARKETS
    ]  # fmt: skip


def _candles_sound(candles: Sequence[models.Candle], step: timedelta, now: datetime) -> str | None:
    if not candles:
        return "no candles came back"
    starts = [c.start for c in candles]
    if starts != sorted(set(starts)):
        return "candles are not in order or repeat"
    if candles[-1].start + step > now + timedelta(seconds=5):
        return "a candle that is still forming was returned"
    for c in candles:
        if not (c.low <= min(c.open, c.close) and max(c.open, c.close) <= c.high and c.low > 0):
            return "a candle's prices do not agree"
    return None


async def run(
    feed: CoinDCXFeed,
    instruments: Sequence[models.Instrument],
    *,
    clock: Callable[[], datetime],
    pause: Callable[[], Awaitable[None]],
) -> dict[str, Any]:
    """Run every check. Never raises for something the exchange did: it is in the report."""
    checks: list[dict[str, Any]] = []
    by_id = {i.instrument_id: i for i in instruments}

    async def check(name: str, body: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        entry: dict[str, Any] = {"check": name, "passed": False}
        try:
            entry.update(await body())
        except FeedUnavailable as error:
            entry["problem"] = f"the exchange gave no usable answer: {error}"
        checks.append(entry)
        await pause()
        return entry

    quotes: dict[str, models.Quote] = {}

    async def quote_all() -> dict[str, Any]:
        now = clock()
        found = await feed.get_quotes(list(by_id))
        quotes.update({by_id[q.instrument_id].symbol: q for q in found})
        missing = sorted(i.symbol for i in instruments if i.symbol not in quotes)
        old = sorted(s for s, q in quotes.items() if now - q.as_of > MAX_QUOTE_AGE)
        ahead = sorted(s for s, q in quotes.items() if q.as_of > now + timedelta(seconds=30))
        crossed = sorted(
            s for s, q in quotes.items()
            if q.bid is not None and q.ask is not None and q.bid >= q.ask
        )  # fmt: skip
        ages = [int((now - q.as_of).total_seconds()) for q in quotes.values()]
        return {
            "passed": not (missing or old or ahead or crossed),
            "markets_quoted": len(quotes), "markets_asked": len(instruments),
            "missing": missing, "older_than_limit": old, "ahead_of_clock": ahead,
            "bid_not_below_ask": crossed, "oldest_quote_age_seconds": max(ages, default=None),
            "with_bid_and_ask": sum(1 for q in quotes.values() if q.bid and q.ask),
        }  # fmt: skip

    await check("quotes for every seeded market", quote_all)

    async def quote_again() -> dict[str, Any]:
        found = {by_id[q.instrument_id].symbol: q for q in await feed.get_quotes(list(by_id))}
        back = sorted(
            s for s, q in found.items()
            if s in quotes and (q.as_of < quotes[s].as_of or q.sequence < quotes[s].sequence)
        )  # fmt: skip
        return {"passed": bool(found) and not back, "went_backwards": back}

    await check("a second reading does not go back in time", quote_again)

    target = instruments[0]
    for interval, span in (
        (models.CandleInterval.field_1m, timedelta(minutes=30)),
        (models.CandleInterval.field_5m, timedelta(hours=3)),
        (models.CandleInterval.field_15m, timedelta(hours=8)),
        (models.CandleInterval.field_1h, timedelta(days=2)),
        (models.CandleInterval.field_1d, timedelta(days=20)),
    ):
        step = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}[interval.value]

        async def candles(
            interval: models.CandleInterval = interval, span: timedelta = span, step: int = step
        ) -> dict[str, Any]:
            now = clock()
            page, _ = await feed.get_candles_page(
                target.instrument_id, interval, now - span, now, limit=500
            )
            problem = _candles_sound(page, timedelta(seconds=step), now)
            result: dict[str, Any] = {"passed": problem is None, "candles": len(page)}
            if problem:
                result["problem"] = problem
            elif interval is models.CandleInterval.field_1m and target.symbol in quotes:
                last, close = quotes[target.symbol].last, page[-1].close
                apart = last is None or abs(last - close) > close * MAX_GAP_TO_CANDLE
                result["newest_candle_age_seconds"] = int((now - page[-1].start).total_seconds())
                if apart:
                    result.update(passed=False, problem="the ticker and the newest candle are far apart: wrong market?")  # fmt: skip
            return result

        await check(f"{interval.value} candles for {target.symbol}", candles)

    return {
        "adapter": "coindcx", "checked_at": clock().isoformat(), "requests_are": "public GET, no key",
        "passed": all(c["passed"] for c in checks), "checks": checks,
    }  # fmt: skip


async def history(
    feed: CoinDCXFeed,
    instruments: Sequence[models.Instrument],
    *,
    clock: Callable[[], datetime],
    pause: Callable[[], Awaitable[None]],
) -> dict[str, Any]:
    """How far back each market's daily candles go. Days and counts only, no prices."""
    day = timedelta(days=1)
    now = clock()
    markets: list[dict[str, Any]] = []
    for instrument in instruments:
        entry: dict[str, Any] = {"market": instrument.symbol, "passed": False}
        days: set[datetime] = set()
        start: datetime | None = now - timedelta(days=365 * HISTORY_YEARS)
        try:
            for _ in range(MAX_HISTORY_PAGES):
                if start is None:
                    break
                page, start = await feed.get_candles_page(
                    instrument.instrument_id, models.CandleInterval.field_1d, start, now, limit=1000
                )
                days.update(c.start for c in page)
                await pause()
            if start is not None:
                entry["problem"] = "the history was not read to its end"
            elif not days:
                entry["problem"] = "no candles came back"
            else:
                first, last = min(days), max(days)
                entry.update(
                    passed=True, first_day=first.date().isoformat(),
                    last_day=last.date().isoformat(), days=len(days),
                    days_missing_between=(last - first) // day + 1 - len(days),
                )  # fmt: skip
        except FeedUnavailable as error:
            entry["problem"] = f"the exchange gave no usable answer: {error}"
        markets.append(entry)
    return {
        "adapter": "coindcx", "checked_at": now.isoformat(), "requests_are": "public GET, no key",
        "interval": "1d", "passed": all(m["passed"] for m in markets), "markets": markets,
    }  # fmt: skip


async def _main(arguments: Sequence[str]) -> int:
    if any(a != "--history" for a in arguments):
        sys.stderr.write("usage: python -m aadhi_adapter_coindcx.check [--history]\n")
        return 2
    instruments = _instruments()
    feed = CoinDCXFeed(instruments)
    report_of = history if arguments else run
    try:
        report = await report_of(
            feed, instruments,
            clock=lambda: datetime.now(UTC), pause=lambda: asyncio.sleep(PAUSE_SECONDS),
        )  # fmt: skip
    finally:
        await feed.aclose()
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
