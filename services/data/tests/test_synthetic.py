"""The synthetic market generator. Evidence for V3-07.04 (synthetic data is labelled and
kept to the simulated venue) and for AT-04 (the same inputs give the same prices)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest
from aadhi_contracts import models
from aadhi_data.instruments import InstrumentMaster
from aadhi_data.synthetic import ANCHOR, Regime, SyntheticMarket
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-07.04"), pytest.mark.at("AT-03", "AT-04")]

IV = models.CandleInterval
NOW = datetime(2026, 12, 23, 6, 0, 30, tzinfo=UTC)
MARKET = SyntheticMarket()
SYMBOLS = ["SIMBANK", "SIMMETAL", "SIMINDEXETF", "BTCINR", "XRPINR", "ETHUSDT"]
moments = st.integers(min_value=0, max_value=5 * 365 * 86400 - 1).map(
    lambda seconds: datetime(2022, 1, 4, tzinfo=UTC) + timedelta(seconds=seconds)
)


def pick(master: InstrumentMaster, symbol: str):  # type: ignore[no-untyped-def]
    instrument = master.by_symbol("SIM", symbol)
    assert instrument is not None
    profile = master.profile(instrument.instrument_id)
    assert profile is not None
    return instrument, profile


def test_pinned_prices(master: InstrumentMaster) -> None:
    """Golden values. If this fails the generator changed: raise GENERATOR_VERSION, because
    every stored backtest result depends on these prices."""
    candles, _ = MARKET.candles(
        *pick(master, "SIMBANK"), IV.field_1d,
        datetime(2022, 1, 3, tzinfo=UTC), datetime(2022, 1, 4, tzinfo=UTC), now=NOW,
    )  # fmt: skip
    assert [c.to_wire() for c in candles] == [
        {"start": "2022-01-03T03:45:00Z", "open": "1509.30", "high": "1550.00",
         "low": "1486.30", "close": "1542.80", "volume": "1764189"}
    ]  # fmt: skip
    quote = MARKET.quote(*pick(master, "SIMBANK"), now=NOW)
    assert quote is not None
    assert (quote.bid, quote.last, quote.ask) == (
        Decimal("1360.95"), Decimal("1361.20"), Decimal("1361.45")
    )  # fmt: skip


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_same_seed_same_prices_and_another_seed_differs(
    master: InstrumentMaster, symbol: str
) -> None:
    pair = pick(master, symbol)
    window = (NOW - timedelta(days=3), NOW)
    first, _ = SyntheticMarket("seed-a").candles(*pair, IV.field_15m, *window, now=NOW)
    again, _ = SyntheticMarket("seed-a").candles(*pair, IV.field_15m, *window, now=NOW)
    other, _ = SyntheticMarket("seed-b").candles(*pair, IV.field_15m, *window, now=NOW)
    assert first and first == again
    assert first != other


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_every_candle_is_well_formed_and_on_the_tick_grid(
    master: InstrumentMaster, symbol: str
) -> None:
    instrument, profile = pick(master, symbol)
    candles, _ = MARKET.candles(
        instrument, profile, IV.field_1m, NOW - timedelta(days=1), NOW, now=NOW, limit=5000
    )
    assert len(candles) > 300
    for candle in candles:
        assert candle.low <= min(candle.open, candle.close)
        assert candle.high >= max(candle.open, candle.close)
        assert candle.low >= instrument.tick_size
        assert candle.volume >= 0 and candle.volume % instrument.lot_size == 0
        for price in (candle.open, candle.high, candle.low, candle.close):
            assert price % instrument.tick_size == 0
    starts = [c.start for c in candles]
    assert starts == sorted(set(starts))
    for earlier, later in pairwise(candles):
        if later.start - earlier.start == timedelta(minutes=1):
            assert later.open == earlier.close  # one continuous path within a session


@pytest.mark.parametrize("symbol", ["SIMBANK", "BTCINR"])
@pytest.mark.parametrize(
    "interval,minutes", [(IV.field_5m, 5), (IV.field_15m, 15), (IV.field_1h, 60)]
)
def test_wider_candles_are_exactly_the_one_minute_candles_combined(
    master: InstrumentMaster, symbol: str, interval: models.CandleInterval, minutes: int
) -> None:
    pair = pick(master, symbol)
    start, end = datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 12, 23, tzinfo=UTC)
    fine, _ = MARKET.candles(*pair, IV.field_1m, start, end, now=NOW, limit=5000)
    wide, _ = MARKET.candles(*pair, interval, start, end, now=NOW, limit=5000)
    assert wide
    for candle in wide:
        parts = [
            c for c in fine if candle.start <= c.start < candle.start + timedelta(minutes=minutes)
        ]
        # The last bucket of a session may be short; it never reaches into the next session.
        parts = [c for c in parts if c.start - parts[0].start < timedelta(minutes=minutes)]
        assert candle.open == parts[0].open and candle.close == parts[-1].close
        assert candle.high == max(c.high for c in parts)
        assert candle.low == min(c.low for c in parts)
        assert candle.volume == sum(c.volume for c in parts)


@pytest.mark.parametrize("symbol", ["SIMBANK", "BTCINR"])
def test_a_daily_candle_is_the_whole_session(master: InstrumentMaster, symbol: str) -> None:
    pair = pick(master, symbol)
    start, end = datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 12, 22, tzinfo=UTC)
    (day,), _ = MARKET.candles(*pair, IV.field_1d, start, end, now=NOW)
    fine, _ = MARKET.candles(
        *pair, IV.field_1m, day.start, day.start + timedelta(days=1), now=NOW, limit=5000
    )
    fine = [c for c in fine if c.start.date() == day.start.date()] if symbol == "SIMBANK" else fine
    assert (day.open, day.close) == (fine[0].open, fine[-1].close)
    assert day.high == max(c.high for c in fine) and day.low == min(c.low for c in fine)
    assert day.volume == sum(c.volume for c in fine)


def test_session_venue_trades_only_in_session_hours(master: InstrumentMaster) -> None:
    candles, _ = MARKET.candles(
        *pick(master, "SIMBANK"), IV.field_1h,
        datetime(2026, 12, 18, tzinfo=UTC), datetime(2026, 12, 22, tzinfo=UTC), now=NOW,
    )  # fmt: skip
    days = sorted({c.start.date().isoformat() for c in candles})
    assert days == ["2026-12-18", "2026-12-21"]  # Friday and Monday; no weekend
    friday = [c.start.strftime("%H:%M") for c in candles if c.start.day == 18]
    assert friday == ["03:45", "04:45", "05:45", "06:45", "07:45", "08:45", "09:45"]


def test_nothing_from_the_future_is_ever_returned(master: InstrumentMaster) -> None:
    """The generator knows tomorrow's prices. It must never hand them out."""
    pair = pick(master, "BTCINR")
    far = NOW + timedelta(days=30)
    for interval, length in [
        (IV.field_1m, 1),
        (IV.field_15m, 15),
        (IV.field_1h, 60),
        (IV.field_1d, 1440),
    ]:
        candles, more = MARKET.candles(
            *pair, interval, NOW - timedelta(days=2), far, now=NOW, limit=5000
        )
        assert more is None
        assert candles[-1].start + timedelta(minutes=length) <= NOW
    nothing, _ = MARKET.candles(*pair, IV.field_1m, NOW + timedelta(hours=1), far, now=NOW)
    assert nothing == []


def test_the_candle_in_progress_appears_only_once_it_closes(master: InstrumentMaster) -> None:
    pair = pick(master, "SIMBANK")
    start = datetime(2026, 12, 23, 5, 55, tzinfo=UTC)
    before, _ = MARKET.candles(*pair, IV.field_5m, start, start + timedelta(hours=1), now=NOW)
    later = datetime(2026, 12, 23, 6, 5, tzinfo=UTC)
    after, _ = MARKET.candles(*pair, IV.field_5m, start, start + timedelta(hours=1), now=later)
    assert [c.start.minute for c in before] == [55]
    assert [c.start.minute for c in after] == [55, 0]
    assert after[0] == before[0]  # a closed candle never changes


def test_nothing_exists_before_the_anchor(master: InstrumentMaster) -> None:
    pair = pick(master, "BTCINR")
    early = datetime(2021, 1, 1, tzinfo=UTC)
    candles, _ = MARKET.candles(*pair, IV.field_1d, early, early + timedelta(days=30), now=NOW)
    assert candles == []
    assert MARKET.quote(*pair, now=early) is None
    first, _ = MARKET.candles(*pair, IV.field_1d, early, NOW, now=NOW, limit=1)
    assert first[0].start.date() == ANCHOR


def test_paging_returns_every_candle_once(master: InstrumentMaster) -> None:
    pair = pick(master, "SIMBANK")
    start, end = datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 12, 23, tzinfo=UTC)
    whole, more = MARKET.candles(*pair, IV.field_5m, start, end, now=NOW, limit=5000)
    assert more is None and len(whole) == 150
    pieces: list[models.Candle] = []
    cursor: datetime | None = start
    while cursor is not None:
        page, cursor = MARKET.candles(*pair, IV.field_5m, cursor, end, now=NOW, limit=40)
        assert len(page) <= 40
        pieces += page
    assert pieces == whole


def test_only_synthetic_instruments_are_priced(master: InstrumentMaster) -> None:
    real = master.by_symbol("NSE", "RELIANCE")
    assert real is not None
    profile = pick(master, "SIMBANK")[1]
    with pytest.raises(ValueError, match="not a synthetic instrument"):
        MARKET.quote(real, profile, now=NOW)


def test_history_stays_in_a_sensible_range_and_visits_every_regime(
    master: InstrumentMaster,
) -> None:
    for symbol in ("SIMBANK", "BTCINR"):
        instrument, profile = pick(master, symbol)
        candles, _ = MARKET.candles(
            instrument,
            profile,
            IV.field_1d,
            datetime(2022, 1, 3, tzinfo=UTC),
            NOW,
            now=NOW,
            limit=5000,
        )
        assert len(candles) > 1200
        assert min(c.low for c in candles) > profile.base_price / 5
        assert max(c.high for c in candles) < profile.base_price * 5
        regimes = {
            MARKET.regime_at(
                instrument, profile, datetime(2022, 1, 3, tzinfo=UTC) + timedelta(weeks=w)
            )
            for w in range(200)
        }
        assert regimes == set(Regime)


# -- quotes ---------------------------------------------------------------------------


@settings(max_examples=150, deadline=None)
@given(moment=moments, symbol=st.sampled_from(SYMBOLS))
def test_a_quote_is_always_tradable_and_inside_its_minute(
    master: InstrumentMaster, moment: datetime, symbol: str
) -> None:
    instrument, profile = pick(master, symbol)
    quote = MARKET.quote(instrument, profile, now=moment)
    assert quote is not None and quote.last is not None
    assert quote.last >= instrument.tick_size and quote.last % instrument.tick_size == 0
    assert quote.data_source is models.DataSource.SYNTHETIC
    assert quote.as_of <= moment and quote.sequence == int(quote.as_of.timestamp())
    if quote.bid is None:
        assert quote.ask is None and quote.as_of < moment  # venue closed: last close, no book
        return
    assert quote.ask is not None and quote.bid_size is not None and quote.ask_size is not None
    assert instrument.tick_size <= quote.bid < quote.ask  # never crossed
    assert quote.bid <= quote.last <= quote.ask
    assert quote.bid % instrument.tick_size == 0 and quote.ask % instrument.tick_size == 0
    assert quote.bid_size > 0 and quote.bid_size % instrument.lot_size == 0
    minute = moment.replace(second=0, microsecond=0)
    (bar,), _ = MARKET.candles(
        instrument, profile, IV.field_1m, minute, minute + timedelta(minutes=1),
        now=minute + timedelta(minutes=1),
    )  # fmt: skip
    assert bar.low <= quote.last <= bar.high


def test_quote_sequence_grows_with_time_and_repeats_within_a_second(
    master: InstrumentMaster,
) -> None:
    pair = pick(master, "BTCINR")
    a = MARKET.quote(*pair, now=NOW)
    b = MARKET.quote(*pair, now=NOW + timedelta(milliseconds=400))
    c = MARKET.quote(*pair, now=NOW + timedelta(seconds=1))
    assert a is not None and b is not None and c is not None
    assert a.model_copy(update={"received_at": b.received_at}) == b
    assert c.sequence == a.sequence + 1


def test_a_closed_venue_quotes_its_last_close_timed_at_the_close(
    master: InstrumentMaster,
) -> None:
    pair = pick(master, "SIMBANK")
    evening = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
    quote = MARKET.quote(*pair, now=evening)
    (day,), _ = MARKET.candles(
        *pair, IV.field_1d, datetime(2026, 12, 23, tzinfo=UTC), evening, now=evening
    )
    assert quote is not None
    assert quote.as_of == datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    assert (quote.last, quote.volume) == (day.close, day.volume)
    assert quote.bid is None and quote.ask is None


@pytest.mark.req("V3-11.06")
@pytest.mark.at("AT-06")
@pytest.mark.parametrize("symbol", ["BTCINR", "XRPINR", "ETHUSDT"])
def test_a_market_that_never_closes_is_not_empty_at_midnight(
    master: InstrumentMaster, symbol: str
) -> None:
    """Its volume is that of the last 24 hours. Counted from midnight it was nothing in the
    first minute, and risk refused every order that opens a position (min_volume)."""
    pair = pick(master, symbol)
    midnight = datetime(2026, 12, 23, tzinfo=UTC)
    for at in (
        midnight,
        midnight + timedelta(seconds=46),
        midnight + timedelta(hours=7, minutes=3),
    ):
        quote = MARKET.quote(*pair, now=at)
        minute = at.replace(second=0)
        traded, _ = MARKET.candles(*pair, IV.field_1m, minute - timedelta(days=1), minute, now=at, limit=1440)  # fmt: skip
        assert quote is not None and quote.volume == sum(c.volume for c in traded) > 0
