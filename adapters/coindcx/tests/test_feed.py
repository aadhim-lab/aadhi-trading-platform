"""The CoinDCX price feed against the documented response shapes. Evidence for V3-14.03
(crypto venue prices, internal use) and V3-07.02 (late, missing and broken data),
acceptance group AT-03. No test here reaches the network."""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import aadhi_adapter_coindcx
import httpx
import pytest
from aadhi_adapter_coindcx import CoinDCXFeed, FeedUnavailable, Settings
from aadhi_contracts import models
from aadhi_sdk.adapters import MarketDataAdapter
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.req("V3-14.03", "V3-07.02"), pytest.mark.at("AT-03")]

NOW = datetime(2026, 12, 23, 12, 0, 30, tzinfo=UTC)
M1 = models.CandleInterval.field_1m
STAMP = 1798027229  # seconds, as the ticker sends it


def instrument(symbol: str, quote: str = "INR", **changes: Any) -> models.Instrument:
    return models.Instrument.model_validate(
        {
            "instrument_id": new_id("instrument"),
            "symbol": symbol,
            "venue": "COINDCX",
            "asset_class": "CRYPTO_SPOT",
            "base_currency": symbol.removesuffix(quote),
            "quote_currency": quote,
            "tick_size": "0.01",
            "lot_size": "0.00001",
            "calendar": "24x7",
            "status": "ACTIVE",
            "data_source": "EXCHANGE_PUBLIC_INTERNAL",
        }
        | changes
    )


BTC, ETH, GONE = instrument("BTCINR"), instrument("ETHINR"), instrument("OLDINR")

# The documented shapes. Ticker numbers are strings; candle numbers are JSON numbers.
TICKER = """[
 {"market":"BTCINR","change_24_hour":"-1.2","high":"8650000.5","low":"8400000",
  "volume":"12.3456","last_price":"8512345.67","bid":"8512000.01","ask":"8512999.99",
  "timestamp":1798027229},
 {"market":"ETHINR","change_24_hour":"0.4","high":"301000","low":"295000","volume":"88",
  "last_price":"300000.10000000","bid":null,"ask":"0","timestamp":1798027229},
 {"market":"OLDINR","last_price":"NaN","bid":"1","ask":"2","timestamp":1798027229},
 "not a row"
]"""
MARKETS = json.dumps(
    [
        {"coindcx_name": "BTCINR", "symbol": "BTCINR", "pair": "I-BTC_INR", "status": "active"},
        {"coindcx_name": "ETHINR", "symbol": "ETHINR", "pair": "I-ETH_INR", "status": "active"},
        {"coindcx_name": "OLDINR", "symbol": "OLDINR", "pair": "I-OLD_INR", "status": "delisted"},
        {"coindcx_name": "BADINR", "symbol": "BADINR", "pair": "../x?y=1", "status": "active"},
    ]
)
PLAIN = '"open":0.1,"high":0.3,"low":0.1,"close":0.2,"volume":1.5'


def minute(n: int) -> datetime:
    return datetime(2026, 12, 23, 11, 0, tzinfo=UTC) + timedelta(minutes=n)


def candle_json(n: int, body: str = PLAIN) -> str:
    return "{" + body + f',"time":{int(minute(n).timestamp() * 1000)}' + "}"


def join(rows: Any) -> str:
    return "[" + ",".join(rows) + "]"


class Exchange:
    """A stand-in for the exchange: records every request and answers from a script."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.ticker: Any = TICKER
        self.markets: Any = MARKETS
        self.candles: Any = "[]"
        self.now = NOW

    def clock(self) -> datetime:
        return self.now

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = {
            "/exchange/ticker": self.ticker,
            "/exchange/v1/markets_details": self.markets,
            "/market_data/candles": self.candles,
        }[request.url.path]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, content=answer.encode())

    def feed(self, *instruments: models.Instrument, **settings: Any) -> CoinDCXFeed:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return CoinDCXFeed(
            instruments or (BTC, ETH, GONE),
            client=client,
            clock=self.clock,
            settings=Settings(**settings),
        )

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


@pytest.fixture
def exchange() -> Exchange:
    return Exchange()


def run(awaitable: Any) -> Any:
    return asyncio.run(awaitable)


def test_it_is_a_price_adapter_and_nothing_else(exchange: Exchange) -> None:
    feed = exchange.feed()
    assert isinstance(feed, MarketDataAdapter)
    manifest = feed.manifest
    assert (manifest.kind, manifest.venue) == ("MARKET_DATA", "COINDCX")
    assert manifest.data_source is models.DataSource.EXCHANGE_PUBLIC_INTERNAL
    assert not manifest.order_types and not manifest.time_in_force
    assert manifest.simulated is False
    assert [i.symbol for i in run(feed.list_instruments())] == ["BTCINR", "ETHINR", "OLDINR"]
    public = {name for name, _ in inspect.getmembers(feed) if not name.startswith("_")}
    assert public == {
        "manifest", "aclose", "list_instruments", "get_quotes", "best_prices", "stream_quotes",
        "get_candles", "get_candles_page", "health",
    }  # fmt: skip


def test_it_refuses_instruments_that_are_not_internal_exchange_records() -> None:
    with pytest.raises(ValueError, match="not an internal CoinDCX instrument"):
        CoinDCXFeed([instrument("BTCINR", venue="SIM")])
    with pytest.raises(ValueError, match="not an internal CoinDCX instrument"):
        CoinDCXFeed([instrument("BTCINR", data_source="SYNTHETIC")])


def test_requests_are_anonymous_reads_of_three_public_addresses(exchange: Exchange) -> None:
    feed = exchange.feed()
    run(feed.get_quotes([BTC.instrument_id]))
    run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(5)))
    assert {(r.method, r.url.host, r.url.path) for r in exchange.requests} == {
        ("GET", "api.coindcx.com", "/exchange/ticker"),
        ("GET", "api.coindcx.com", "/exchange/v1/markets_details"),
        ("GET", "public.coindcx.com", "/market_data/candles"),
    }
    for request in exchange.requests:
        assert request.url.scheme == "https" and not request.content
        sent = {name.lower() for name in request.headers}
        assert not sent & {"authorization", "cookie", "x-auth-apikey", "x-auth-signature"}
    source = Path(aadhi_adapter_coindcx.__file__).parent.joinpath("feed.py").read_text().lower()
    for word in (".post(", ".put(", ".delete(", "x-auth", "os.environ", "hmac"):
        assert word not in source


def test_quotes_keep_every_digit_and_are_marked_internal(exchange: Exchange) -> None:
    feed = exchange.feed()
    btc, eth = run(feed.get_quotes([BTC.instrument_id, ETH.instrument_id, GONE.instrument_id]))
    assert (str(btc.bid), str(btc.last), str(btc.ask)) == (
        "8512000.01", "8512345.67", "8512999.99",
    )  # fmt: skip
    assert btc.volume == Decimal("12.3456")
    assert btc.as_of == datetime.fromtimestamp(STAMP, UTC) and btc.received_at == NOW
    assert btc.sequence == STAMP * 1000 and btc.currency == "INR" and btc.stale is False
    assert btc.data_source is models.DataSource.EXCHANGE_PUBLIC_INTERNAL
    # A missing or zero side is left empty rather than guessed. A row with no usable last
    # price (OLDINR) gives no quote at all.
    assert (eth.bid, eth.ask, str(eth.last)) == (None, None, "300000.10000000")
    with pytest.raises(KeyError):
        run(feed.get_quotes(["ins_notours"]))


def test_best_prices_list_every_market_with_both_sides_and_a_fresh_time(exchange: Exchange) -> None:
    feed = exchange.feed()
    found = run(feed.best_prices())
    assert found["BTCINR"] == (Decimal("8512000.01"), Decimal("8512999.99"))
    assert "ETHINR" not in found  # it has no bid
    exchange.now += timedelta(minutes=2)
    assert run(feed.best_prices()) == {}  # the exchange's own time is too old


def test_one_ticker_call_serves_many_requests_for_a_short_time(exchange: Exchange) -> None:
    feed = exchange.feed()

    async def burst() -> None:
        await asyncio.gather(*(feed.get_quotes([BTC.instrument_id]) for _ in range(20)))

    run(burst())
    assert exchange.paths() == ["/exchange/ticker"]
    exchange.now += timedelta(seconds=3)
    run(feed.get_quotes([BTC.instrument_id]))
    assert exchange.paths() == ["/exchange/ticker"] * 2


NOT_A_LIST = '{"message":"not a list"}'


@pytest.mark.parametrize(
    "broken",
    [
        httpx.ConnectTimeout("slow"),
        httpx.ConnectError("down"),
        httpx.Response(500, content=b"oops"),
        httpx.Response(302, headers={"Location": "https://elsewhere.example/"}),
        "<html>maintenance</html>",
        NOT_A_LIST,
        '[{"market":"BTCINR","last_price":NaN}]',
        "[" * 100_000,
    ],
)
def test_a_broken_exchange_is_reported_and_then_left_alone(exchange: Exchange, broken: Any) -> None:
    feed = exchange.feed()
    exchange.ticker = broken
    with pytest.raises(FeedUnavailable) as caught:
        run(feed.get_quotes([BTC.instrument_id]))
    assert "maintenance" not in str(caught.value) and "oops" not in str(caught.value)
    assert run(feed.health()) is False
    with pytest.raises(FeedUnavailable, match="waiting"):
        run(feed.get_quotes([BTC.instrument_id]))
    assert len(exchange.requests) == 1  # the second attempt never left the process
    exchange.ticker = TICKER
    exchange.now += timedelta(seconds=3)
    assert len(run(feed.get_quotes([BTC.instrument_id]))) == 1
    assert run(feed.health()) is True


def test_waits_grow_with_repeated_failures_and_respect_the_rate_limit(
    exchange: Exchange,
) -> None:
    feed = exchange.feed()
    exchange.ticker = httpx.Response(503)
    waits = []
    for _ in range(8):
        with pytest.raises(FeedUnavailable):
            run(feed.get_quotes([BTC.instrument_id]))
        assert feed._closed_until is not None
        wait = feed._closed_until - exchange.now
        waits.append(wait.total_seconds())
        exchange.now += wait
    assert waits == [2, 4, 8, 16, 32, 64, 120, 120]

    limited = exchange.feed()
    exchange.ticker = httpx.Response(429, headers={"Retry-After": "45"})
    with pytest.raises(FeedUnavailable, match="rate limited"):
        run(limited.get_quotes([BTC.instrument_id]))
    assert limited._closed_until == exchange.now + timedelta(seconds=45)
    exchange.ticker = httpx.Response(429, headers={"Retry-After": "999999"})
    exchange.now += timedelta(seconds=45)
    with pytest.raises(FeedUnavailable):
        run(limited.get_quotes([BTC.instrument_id]))
    assert limited._closed_until == exchange.now + timedelta(minutes=10)


def test_an_oversized_answer_is_refused(exchange: Exchange) -> None:
    feed = exchange.feed(max_response_bytes=64)
    with pytest.raises(FeedUnavailable, match="too large"):
        run(feed.get_quotes([BTC.instrument_id]))


def test_candles_are_exact_ordered_finished_and_well_formed(exchange: Exchange) -> None:
    precise = (
        '"open":8500000.10,"high":8500100.30,"low":8499990.00,'
        '"close":8500050.25,"volume":0.12345678'
    )
    exchange.candles = join(
        [
            candle_json(29),  # outside the range asked for below
            candle_json(3, precise),
            candle_json(2),
            candle_json(2),  # sent twice
            candle_json(4, '"open":5,"high":4,"low":3,"close":4,"volume":1'),  # open above high
            candle_json(5, '"open":1,"high":2,"low":1,"close":2,"volume":-1'),
            candle_json(6, '"open":"1","high":"2","low":"1","close":"2"'),  # no volume
            '{"open":1,"high":2,"low":1,"close":2,"volume":1,"time":"soon"}',
            "7",
        ]
    )
    feed = exchange.feed()
    candles = run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(10)))
    assert [c.start for c in candles] == [minute(2), minute(3)]
    first, exact = candles
    assert [str(first.open), str(first.high), str(first.volume)] == ["0.1", "0.3", "1.5"]
    assert [str(v) for v in (exact.open, exact.high, exact.low, exact.close, exact.volume)] == [
        "8500000.10", "8500100.30", "8499990.00", "8500050.25", "0.12345678",
    ]  # fmt: skip
    assert dict(exchange.requests[-1].url.params) == {
        "pair": "I-BTC_INR", "interval": "1m", "limit": "1000",
        "startTime": str(int(minute(0).timestamp() * 1000)),
        "endTime": str(int(minute(10).timestamp() * 1000) - 1),
    }  # fmt: skip


def test_a_candle_still_forming_and_the_future_are_never_returned(exchange: Exchange) -> None:
    exchange.now = minute(5) + timedelta(seconds=30)
    exchange.candles = join(candle_json(n) for n in (9, 5, 4, 3))
    candles, following = run(
        exchange.feed().get_candles_page(BTC.instrument_id, M1, minute(0), minute(60), limit=100)
    )
    assert [c.start for c in candles] == [minute(3), minute(4)] and following is None
    asked_until = int(dict(exchange.requests[-1].url.params)["endTime"])
    assert asked_until < int(exchange.now.timestamp() * 1000)


def test_long_ranges_are_read_page_by_page_from_the_start(exchange: Exchange) -> None:
    exchange.now = minute(600)

    def answer(request: httpx.Request) -> str:
        first = datetime.fromtimestamp(int(request.url.params["startTime"]) / 1000, UTC)
        last = datetime.fromtimestamp((int(request.url.params["endTime"]) + 1) / 1000, UTC)
        count = int((last - first) / timedelta(minutes=1))
        offset = int((first - minute(0)) / timedelta(minutes=1))
        if offset < 100:
            return "[]"  # the market had not started trading yet
        return join(candle_json(offset + n) for n in reversed(range(count)))

    exchange.candles = answer
    feed = exchange.feed()
    iid = BTC.instrument_id
    page, following = run(feed.get_candles_page(iid, M1, minute(0), minute(300), limit=50))
    assert [c.start for c in page] == [minute(n) for n in range(100, 150)]
    assert following == minute(150)
    page, following = run(feed.get_candles_page(iid, M1, following, minute(300), limit=500))
    assert (page[0].start, page[-1].start, len(page)) == (minute(150), minute(299), 150)
    assert following is None
    # A range with nothing in it ends with a place to continue from, not an endless loop.
    exchange.candles = "[]"
    before = len(exchange.requests)
    page, following = run(feed.get_candles_page(iid, M1, minute(0), minute(500), limit=10))
    assert (page, following, len(exchange.requests) - before) == ([], minute(80), 8)


def asked_for_candles(exchange: Exchange) -> int:
    return sum(r.url.path == "/market_data/candles" for r in exchange.requests)


def test_finished_candles_are_asked_for_once(exchange: Exchange) -> None:
    """Forty bots on daily candles asked the exchange for the same history all day long."""
    feed, iid = exchange.feed(), BTC.instrument_id
    exchange.candles = join(candle_json(n) for n in range(56, 60))
    exchange.now = minute(60) + timedelta(seconds=16)

    def read(start: datetime | None = None) -> list[datetime]:
        page, following = run(
            feed.get_candles_page(iid, M1, start or minute(56), exchange.now, limit=500)
        )
        assert following is None
        return [c.start for c in page]

    whole = [minute(n) for n in range(56, 60)]
    assert read() == whole and asked_for_candles(exchange) == 1
    exchange.now += timedelta(seconds=20)
    assert read() == whole and read(minute(56) - timedelta(seconds=9)) == whole
    assert asked_for_candles(exchange) == 1, "the same four candles, whatever the seconds"
    # What is handed out is the caller's own list.
    run(feed.get_candles_page(iid, M1, minute(56), exchange.now, limit=500))[0].clear()
    assert read() == whole

    # No candle can both start in this range and have finished: nothing to ask for.
    assert read(exchange.now - timedelta(seconds=30)) == []
    assert asked_for_candles(exchange) == 1

    # The next candle has finished but the exchange does not send it yet: ask until it does.
    exchange.now = minute(61) + timedelta(seconds=16)
    assert read() == whole and read() == whole
    assert asked_for_candles(exchange) == 3
    exchange.candles = join(candle_json(n) for n in range(56, 61))
    assert read() == [*whole, minute(60)] == read()
    assert asked_for_candles(exchange) == 4

    # Another range is another question, and so is a page that would be cut.
    assert len(read(minute(58))) == 3
    assert asked_for_candles(exchange) == 5
    page, following = run(feed.get_candles_page(iid, M1, minute(56), exchange.now, limit=2))
    assert len(page) <= 2 or following is not None
    assert asked_for_candles(exchange) > 5


def test_a_range_without_a_finished_candle_is_not_asked_for_again(exchange: Exchange) -> None:
    """After a release the bots only look whether the shares changed, day after day of the last
    24 hours. No answer to that ever holds a candle, so nothing was learned from it."""
    D1, day = models.CandleInterval.field_1d, timedelta(days=1)
    midnight = datetime(2026, 12, 23, tzinfo=UTC)
    exchange.now = midnight + timedelta(minutes=30)
    before = int((midnight - day - minute(0)) / timedelta(minutes=1))
    exchange.candles = join([candle_json(before)])
    feed = exchange.feed()
    for _ in range(5):
        exchange.now += timedelta(seconds=16)
        assert run(feed.get_candles(BTC.instrument_id, D1, exchange.now - day, exchange.now)) == []
    assert asked_for_candles(exchange) == 1
    # When the exchange has no candle to learn from, it is asked as before, not twice each time.
    exchange.candles = "[]"
    for _ in range(3):
        run(feed.get_candles(ETH.instrument_id, D1, exchange.now - day, exchange.now))
    assert asked_for_candles(exchange) == 1 + 1 + 3


def test_remembered_candles_do_not_last_and_do_not_pile_up(exchange: Exchange) -> None:
    H1 = models.CandleInterval.field_1h
    feed = exchange.feed(candles_kept=2)
    hour = minute(0)
    exchange.now = hour + timedelta(minutes=61)
    exchange.candles = join(candle_json(-60 * n) for n in range(3))

    def read(back: int) -> int:
        start = hour - timedelta(hours=back)
        return len(run(feed.get_candles(BTC.instrument_id, H1, start, exchange.now)))

    assert (read(0), read(0), asked_for_candles(exchange)) == (1, 1, 1)
    exchange.now += timedelta(minutes=11)
    assert (read(0), asked_for_candles(exchange)) == (1, 2)  # a correction is seen in time
    # Two candles are kept at most: the older answer makes room for the newer one.
    assert (read(1), read(1), asked_for_candles(exchange)) == (2, 2, 3)
    assert (read(0), asked_for_candles(exchange)) == (1, 4)


def test_a_candle_is_remembered_only_once_it_has_settled(exchange: Exchange) -> None:
    feed, M5 = exchange.feed(), models.CandleInterval.field_5m

    def volume() -> Decimal:
        (candle,), _ = run(
            feed.get_candles_page(BTC.instrument_id, M5, minute(0), minute(5), limit=9)
        )
        return Decimal(candle.volume)

    # Four of its five minutes are there. The fifth comes a little later.
    exchange.now = minute(5) + timedelta(seconds=2)
    exchange.candles = join(candle_json(n) for n in range(4))
    assert volume() == Decimal("6.0")
    exchange.candles = join(candle_json(n) for n in range(5))
    exchange.now += timedelta(seconds=57)
    assert volume() == Decimal("7.5") == volume() and asked_for_candles(exchange) == 3
    exchange.now = minute(6)
    assert volume() == Decimal("7.5") == volume() and asked_for_candles(exchange) == 4

    # A candle the exchange makes itself settles sooner.
    exchange.now = minute(5) + timedelta(seconds=14)
    for asked in (5, 6):
        run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(5)))
        assert asked_for_candles(exchange) == asked
    exchange.now += timedelta(seconds=1)
    for _ in range(2):
        run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(5)))
        assert asked_for_candles(exchange) == 7


def test_candles_off_the_whole_step_are_never_remembered(exchange: Exchange) -> None:
    H1 = models.CandleInterval.field_1h
    feed = exchange.feed()
    exchange.now = minute(200)
    exchange.candles = join([candle_json(30)])  # an hour that starts at half past
    for _ in range(3):
        got = run(feed.get_candles(BTC.instrument_id, H1, minute(0), minute(121)))
        assert [c.start for c in got] == [minute(30)]
    assert asked_for_candles(exchange) == 3


def test_five_minute_candles_are_built_from_one_minute_candles(exchange: Exchange) -> None:
    """The exchange answers 422 for its own 5m interval, so it is never asked for it."""
    exchange.now = minute(60)

    def answer(request: httpx.Request) -> Any:
        if request.url.params["interval"] != "1m":
            return httpx.Response(422, content=b"{}")
        rows = {
            0: '"open":10,"high":12,"low":9,"close":11,"volume":1.5',
            1: '"open":11,"high":15.5,"low":11,"close":14,"volume":0.25',
            4: '"open":14,"high":14,"low":8.75,"close":9,"volume":2',
            # Nothing traded from minute 5 to minute 9: no candle for that span.
            10: '"open":9,"high":9.5,"low":9,"close":9.5,"volume":0.1',
            20: '"open":7,"high":7,"low":7,"close":7,"volume":1',  # the range ends inside it
        }
        return join(candle_json(n, body) for n, body in reversed(rows.items()))

    exchange.candles = answer
    feed = exchange.feed()
    M5 = models.CandleInterval.field_5m
    candles, following = run(
        feed.get_candles_page(BTC.instrument_id, M5, minute(0), minute(22), limit=500)
    )
    assert following is None
    assert [c.start for c in candles] == [minute(0), minute(10)]
    built = candles[0]
    assert [str(v) for v in (built.open, built.high, built.low, built.close, built.volume)] == [
        "10", "15.5", "8.75", "9", "3.75",
    ]  # fmt: skip
    asked = dict(exchange.requests[-1].url.params)
    assert (asked["interval"], asked["limit"]) == ("1m", "1000")

    # A long range is still read page by page: 200 five-minute candles per request at most.
    exchange.now = minute(5000)
    _, following = run(
        feed.get_candles_page(BTC.instrument_id, M5, minute(0), minute(4000), limit=500)
    )
    assert following == minute(1000)


def test_only_markets_the_exchange_lists_as_active_have_candles(exchange: Exchange) -> None:
    bad = instrument("BADINR")
    feed = exchange.feed(BTC, GONE, bad)
    for unlisted in (GONE, bad):
        with pytest.raises(FeedUnavailable, match="does not list"):
            run(feed.get_candles(unlisted.instrument_id, M1, minute(0), minute(5)))
    run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(5)))
    assert exchange.paths().count("/exchange/v1/markets_details") == 1  # once an hour
    exchange.now += timedelta(hours=1, seconds=1)
    run(feed.get_candles(BTC.instrument_id, M1, minute(0), minute(5)))
    assert exchange.paths().count("/exchange/v1/markets_details") == 2


def test_the_stream_sends_each_new_quote_once_and_survives_an_outage(exchange: Exchange) -> None:
    feed = exchange.feed(poll_seconds=0, ticker_max_age=timedelta(0), backoff_first=timedelta(0))
    answers = iter(
        [
            TICKER,
            TICKER,  # nothing new
            httpx.Response(502),
            TICKER.replace(str(STAMP), str(STAMP + 2)),
        ]
    )
    exchange.ticker = lambda _: next(answers)

    async def take() -> list[int]:
        seen = []
        async for quote in feed.stream_quotes([BTC.instrument_id]):
            seen.append(quote.sequence)
            if len(seen) == 2:
                break
        return seen

    assert run(take()) == [STAMP * 1000, (STAMP + 2) * 1000]


# -- the live check (run by hand on a server; here against the documented shapes) -------


async def test_the_live_check_reports_without_prices_and_only_reads(exchange: Exchange) -> None:
    from aadhi_adapter_coindcx import check

    exchange.candles = lambda request: json.dumps(
        [
            {"open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 3, "time": int(start.timestamp() * 1000)}
            for start in (
                NOW.replace(second=0, microsecond=0) - timedelta(minutes=m) for m in (1, 2, 3)
            )
        ]
        if request.url.params["interval"] == "1m"
        else []
    )  # fmt: skip
    feed = exchange.feed(BTC, ETH)
    pauses = 0

    async def pause() -> None:
        nonlocal pauses
        pauses += 1
        exchange.now += timedelta(seconds=2)

    report = await check.run(feed, [BTC, ETH], clock=exchange.clock, pause=pause)
    by_name = {c["check"]: c for c in report["checks"]}
    assert pauses == len(report["checks"]) == 7, "one pause after every check"
    assert {r.method for r in exchange.requests} == {"GET"}
    assert all(not r.content and "authorization" not in r.headers for r in exchange.requests)
    quoted = by_name["quotes for every seeded market"]
    assert quoted["markets_asked"] == 2 and quoted["markets_quoted"] >= 1
    assert by_name["15m candles for BTCINR"] == {
        "check": "15m candles for BTCINR", "passed": False, "candles": 0,
        "problem": "no candles came back",
    }  # fmt: skip
    assert report["passed"] is False  # one failed check fails the report
    text = json.dumps(report)
    for price in ("100.5", "5800000", "5801000", "5799000"):
        assert price not in text, "the report carries no market data"

    exchange.ticker = httpx.Response(503)
    down = await check.run(exchange.feed(BTC), [BTC], clock=exchange.clock, pause=pause)
    assert down["passed"] is False
    assert all("no usable answer" in c["problem"] for c in down["checks"][:2])
    # The exchange is left alone after the failures, so the next check fails without a call.
    assert not any(c["passed"] for c in down["checks"][:3])
    assert len(check.MARKETS) == 6 and len(check._instruments()) == 6


async def test_the_history_report_counts_days_and_gaps_and_holds_no_prices(
    exchange: Exchange,
) -> None:
    from aadhi_adapter_coindcx import check

    today = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
    # 1,500 finished days, two of them missing: more than one page of the exchange.
    listed = [today - timedelta(days=n) for n in range(1, 1501) if n not in (700, 701)]

    def answer(request: httpx.Request) -> str:
        if request.url.params["pair"] == "I-ETH_INR":
            return "[]"
        first, last = (int(request.url.params[k]) for k in ("startTime", "endTime"))
        stamps = (int(d.timestamp() * 1000) for d in listed)
        return join("{" + PLAIN + f',"time":{t}' + "}" for t in stamps if first <= t <= last)

    exchange.candles = answer
    pauses = 0

    async def pause() -> None:
        nonlocal pauses
        pauses += 1

    report = await check.history(
        exchange.feed(BTC, ETH), [BTC, ETH], clock=exchange.clock, pause=pause
    )
    btc, eth = report["markets"]
    assert btc == {
        "market": "BTCINR", "passed": True, "days": 1498, "days_missing_between": 2,
        "first_day": (today - timedelta(days=1500)).date().isoformat(),
        "last_day": (today - timedelta(days=1)).date().isoformat(),
    }  # fmt: skip
    assert eth == {"market": "ETHINR", "passed": False, "problem": "no candles came back"}
    assert report["passed"] is False and pauses >= 3
    assert {r.method for r in exchange.requests} == {"GET"}
    assert not {"open", "high", "low", "close", "volume"} & set(btc)

    exchange.candles = httpx.Response(503)
    down = await check.history(exchange.feed(BTC), [BTC], clock=exchange.clock, pause=pause)
    assert "no usable answer" in down["markets"][0]["problem"]
