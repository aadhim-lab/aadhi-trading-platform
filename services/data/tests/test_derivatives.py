"""Futures and options of the simulated exchange: which contracts exist, what they are
worth and when they stop. Evidence for V3-02.03 and V3-02.04 (expiry, tick and lot size,
option chains, settlement), V3-07.03 (expiry in the instrument master) and AT-03.

Nothing here makes a contract tradable: the eligibility table still refuses futures and
options (``aadhi_sdk.eligibility``).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aadhi_contracts import models
from aadhi_data.corporate_actions import load_schedule
from aadhi_data.derivatives import FAMILIES, MONTHS_OPEN, Listing, expiry_of
from aadhi_data.instruments import InstrumentMaster, load_seed
from aadhi_data.main import create_app
from aadhi_data.market import MarketService
from aadhi_data.payoff import payoff
from aadhi_data.quality import QualityMonitor
from aadhi_data.synthetic import ANCHOR, SyntheticFeed, SyntheticMarket
from aadhi_sdk import contract_prices as pricing
from aadhi_sdk import eligibility
from aadhi_sdk.calendars import get_calendar
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.safety import is_simulated
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-02.03", "V3-02.04", "V3-07.03"), pytest.mark.at("AT-03")]

D = Decimal
IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 23, 6, 0, 30, tzinfo=UTC)  # a Wednesday, inside the session
FAMILY = FAMILIES[0]
PER_MONTH = 1 + 2 * (2 * FAMILY.strikes_each_side + 1)
A, Bar = models.AssetClass, models.CandleInterval


class World:
    """The seeded master with the contracts listed up to ``now``, and a feed over it."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now
        self.master = load_seed()
        self.market = SyntheticMarket()
        self.listing = Listing(self.master, self.market)
        self.listing.roll(now)
        self.feed = SyntheticFeed(self.master, self.market, clock=lambda: self.now)
        under = self.master.by_symbol(FAMILY.venue, FAMILY.underlying_symbol)
        assert under is not None
        self.under = under

    def contracts(self, *, active: bool | None = None) -> list[models.Instrument]:
        found = [i for i in self.master.all() if i.underlying_instrument_id is not None]
        if active is None:
            return found
        return [i for i in found if (i.status.value == "ACTIVE") is active]

    def get(self, symbol: str) -> models.Instrument:
        instrument = self.master.by_symbol(FAMILY.venue, symbol)
        assert instrument is not None, symbol
        return instrument

    def quote(self, instrument: models.Instrument) -> models.Quote | None:
        quotes = asyncio.run(self.feed.get_quotes([instrument.instrument_id]))
        return quotes[0] if quotes else None

    def candles(
        self, instrument: models.Instrument, interval: Any, start: datetime, end: datetime
    ) -> list[models.Candle]:
        page, _ = asyncio.run(
            self.feed.get_candles_page(instrument.instrument_id, interval, start, end, limit=5000)
        )
        return page


@pytest.fixture(scope="module")
def world() -> World:
    return World()


# -- what a contract is worth ---------------------------------------------------------

spots = st.decimals(min_value=D("20"), max_value=D("5000"), places=2)
strikes = st.decimals(min_value=D("20"), max_value=D("5000"), places=0)
vols = st.decimals(min_value=D("0.05"), max_value=D("0.90"), places=3)
times = st.decimals(min_value=D("0.0005"), max_value=D("1.5"), places=4)
CLOSE = D("0.00002")  # the approximation of the normal distribution, on prices up to 5000


@given(spot=spots, strike=strikes, vol=vols, t=times)
@settings(max_examples=300, deadline=None)
def test_a_call_and_a_put_obey_parity_and_their_bounds(
    spot: Decimal, strike: Decimal, vol: Decimal, t: Decimal
) -> None:
    call = pricing.call_value(spot, strike, vol, t)
    put = pricing.put_value(spot, strike, vol, t)
    discounted = strike * (-pricing.RATE * t).exp()
    assert abs((call - put) - (spot - discounted)) <= D("1e-15") or put == 0
    assert max(spot - discounted, D(0)) <= call <= spot
    assert max(discounted - spot, D(0)) - D("1e-15") <= put <= discounted + D("1e-15")


@given(spot=spots, strike=strikes, vol=vols, t=times, up=st.decimals(min_value=D("0.05"), max_value=D("50"), places=2))  # fmt: skip
@settings(max_examples=300, deadline=None)
def test_a_call_rises_and_a_put_falls_with_the_underlying(
    spot: Decimal, strike: Decimal, vol: Decimal, t: Decimal, up: Decimal
) -> None:
    assert pricing.call_value(spot + up, strike, vol, t) >= pricing.call_value(spot, strike, vol, t) - CLOSE  # fmt: skip
    assert pricing.put_value(spot + up, strike, vol, t) <= pricing.put_value(spot, strike, vol, t) + CLOSE  # fmt: skip
    # A higher strike makes a call cheaper and a put dearer.
    assert pricing.call_value(spot, strike + up, vol, t) <= pricing.call_value(spot, strike, vol, t) + CLOSE  # fmt: skip
    assert pricing.put_value(spot, strike + up, vol, t) >= pricing.put_value(spot, strike, vol, t) - CLOSE  # fmt: skip


@given(spot=spots, strike=strikes, vol=vols, t=times)
@settings(max_examples=200, deadline=None)
def test_time_only_adds_value_to_a_call_and_a_future(
    spot: Decimal, strike: Decimal, vol: Decimal, t: Decimal
) -> None:
    assert pricing.call_value(spot, strike, vol, t + D("0.1")) >= pricing.call_value(spot, strike, vol, t) - CLOSE  # fmt: skip
    assert pricing.future_value(spot, t) > spot
    assert pricing.future_value(spot, t + D("0.1")) > pricing.future_value(spot, t)


def test_at_expiry_a_contract_is_worth_what_it_pays() -> None:
    zero = D(0)
    assert pricing.future_value(D("250.35"), zero) == D("250.35")
    assert pricing.call_value(D("250.35"), D("240"), D("0.2"), zero) == D("10.35")
    assert pricing.call_value(D("250.35"), D("260"), D("0.2"), zero) == 0
    assert pricing.put_value(D("250.35"), D("260"), D("0.2"), zero) == D("9.65")
    assert pricing.put_value(D("250.35"), D("240"), D("0.2"), zero) == 0
    assert pricing.years(-5) == 0


def test_the_formula_agrees_with_a_published_worked_example() -> None:
    # Hull, "Options, Futures, and Other Derivatives", example 15.6: S 42, K 40, r 10%,
    # volatility 20%, six months: call 4.76, put 0.81. The rate here is fixed at RATE, so
    # the example is restated as a forward: the call on S' = S * exp((0.10 - RATE) * t)
    # at RATE, scaled back, is the same number.
    t = D("0.5")
    shift = ((D("0.10") - pricing.RATE) * t).exp()
    call = pricing.call_value(D(42) * shift, D(40), D("0.2"), t) / shift
    put = pricing.put_value(D(42) * shift, D(40), D("0.2"), t) / shift
    assert round(call, 2) == D("4.76")
    assert round(put, 2) == D("0.81")


def test_refuses_a_price_strike_or_volatility_that_is_not_positive() -> None:
    for spot, strike, vol in ((D(0), D(10), D("0.2")), (D(10), D(0), D("0.2")), (D(10), D(10), D(0))):  # fmt: skip
        with pytest.raises(ValueError):
            pricing.call_value(spot, strike, vol, D("0.1"))
    with pytest.raises(ValueError):
        pricing.future_value(D(0), D("0.1"))


# -- which contracts exist ------------------------------------------------------------


def test_three_months_are_open_with_a_future_and_a_chain_each(world: World) -> None:
    active = world.contracts(active=True)
    expiries = sorted({i.expiry for i in active})
    assert len(expiries) == MONTHS_OPEN and len(active) == MONTHS_OPEN * PER_MONTH
    assert expiries == [
        datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
        datetime(2027, 1, 28, 10, 0, tzinfo=UTC),
        datetime(2027, 2, 25, 10, 0, tzinfo=UTC),
    ]
    for expiry in expiries:
        local = expiry.astimezone(IST)
        assert local.weekday() == 3 and (local.hour, local.minute) == (15, 30)
        assert (local + timedelta(days=7)).month != local.month  # the last Thursday
        month = [i for i in active if i.expiry == expiry]
        assert [i.asset_class for i in month].count(A.FUTURE) == 1
        calls = sorted(i.strike for i in month if i.option_type is models.OptionType.CALL)
        puts = sorted(i.strike for i in month if i.option_type is models.OptionType.PUT)
        assert calls == puts and len(calls) == 2 * FAMILY.strikes_each_side + 1
        assert {b - a for a, b in pairwise(calls)} == {FAMILY.strike_step}


def test_every_contract_expires_at_the_close_of_a_session_and_so_gets_a_final_price(
    world: World,
) -> None:
    # The final settlement is recognised by the close of the expiry session. A contract
    # that expired at any other moment would end with no final price and nobody would see.
    calendar = get_calendar(world.under.calendar or "")
    expired = list(world.contracts(active=False))
    assert len(expired) > 50 * PER_MONTH
    for contract in world.contracts():
        assert contract.expiry is not None
        session = calendar.session(calendar.local_date(contract.expiry - timedelta(seconds=1)))
        assert session is not None and session.close == contract.expiry
    for contract in expired[:: PER_MONTH * 7] + expired[-3:]:
        assert contract.expiry is not None
        day = calendar.local_date(contract.expiry - timedelta(seconds=1))
        rows = asyncio.run(world.feed.get_settlement_prices(contract.instrument_id, day, day))
        assert [r.kind.value for r in rows] == ["FINAL"]


def test_every_contract_carries_the_terms_an_order_is_checked_against(world: World) -> None:
    for contract in world.contracts():
        assert contract.venue == "SIM" and contract.data_source is models.DataSource.SYNTHETIC
        assert contract.underlying_instrument_id == world.under.instrument_id
        assert contract.settlement_type is models.SettlementType.CASH
        assert contract.lot_size == contract.min_quantity == FAMILY.lot_size
        assert contract.tick_size == FAMILY.tick_size and contract.contract_multiplier == 1
        assert contract.quote_currency == "INR" and contract.calendar == "XSIM"
        assert contract.listed_at is not None and contract.expiry is not None
        assert contract.listed_at < contract.expiry
        if contract.asset_class is A.OPTION:
            assert contract.exercise_style is models.ExerciseStyle.EUROPEAN
            assert contract.strike is not None and contract.strike > 0
            assert contract.symbol.endswith(("CE", "PE"))
        else:
            assert contract.strike is None and contract.option_type is None
            assert contract.exercise_style is None and contract.symbol.endswith("FUT")


def test_a_month_is_listed_only_after_the_month_three_before_it_expired(world: World) -> None:
    feb = world.get("SIMINDEX27FEBFUT")
    assert feb.listed_at == datetime(2026, 11, 27, 3, 45, tzinfo=UTC)  # the open after 26 November
    before = World(datetime(2026, 11, 27, 3, 44, 59, tzinfo=UTC))
    assert before.master.by_symbol("SIM", "SIMINDEX27FEBFUT") is None
    after = World(datetime(2026, 11, 27, 3, 45, tzinfo=UTC))
    assert after.master.by_symbol("SIM", "SIMINDEX27FEBFUT") == feb
    # Nothing in the master was listed after the clock: a strike would give away a price
    # that has not happened yet.
    assert all(c.listed_at <= world.now for c in world.contracts())  # type: ignore[operator]


def test_strikes_surround_the_price_at_the_moment_of_listing(world: World) -> None:
    feb = world.get("SIMINDEX27FEBFUT")
    assert feb.listed_at is not None
    profile = world.master.profile(world.under.instrument_id)
    assert profile is not None
    at_listing = world.market.quote(world.under, profile, now=feb.listed_at)
    assert at_listing is not None and at_listing.last is not None
    strikes_ = sorted(
        c.strike for c in world.contracts() if c.expiry == feb.expiry and c.option_type is models.OptionType.CALL
    )  # fmt: skip
    middle = strikes_[FAMILY.strikes_each_side]
    assert middle is not None and abs(middle - at_listing.last) <= FAMILY.strike_step / 2


def test_the_same_contracts_and_identifiers_on_every_machine_and_by_any_route(
    world: World,
) -> None:
    again = World()
    stepped = World(datetime(2022, 1, 3, 3, 45, tzinfo=UTC))
    assert len(stepped.contracts()) == MONTHS_OPEN * PER_MONTH  # the first three months
    moment = stepped.now
    while moment < NOW:
        moment = min(moment + timedelta(days=17), NOW)
        stepped.listing.roll(moment)

    def key(w: World) -> list[tuple[str, str, str]]:
        return [(c.instrument_id, c.symbol, c.status.value) for c in w.contracts()]

    assert key(world) == key(again) == key(stepped)
    assert len({c.instrument_id for c in world.contracts()}) == len(world.contracts())
    # A second listing over a master that already has the contracts changes nothing.
    Listing(world.master, world.market).roll(NOW)
    assert key(world) == key(again)


def test_the_seeded_instruments_are_untouched_by_the_listing(world: World) -> None:
    seed = load_seed()
    assert [i for i in world.master.all() if i.underlying_instrument_id is None] == list(seed.all())  # fmt: skip


def test_an_expired_contract_is_delisted_and_stays_in_the_master() -> None:
    w = World(datetime(2026, 12, 31, 9, 59, 59, tzinfo=UTC))  # a second before the close
    december = [c for c in w.contracts() if c.symbol.startswith("SIMINDEX26DEC")]
    assert len(december) == PER_MONTH and all(c.status.value == "ACTIVE" for c in december)
    w.listing.roll(datetime(2026, 12, 31, 10, 0, tzinfo=UTC))
    after = [w.master.get(c.instrument_id) for c in december]
    assert all(c.status.value == "DELISTED" for c in after)
    assert [c.model_dump(exclude={"status"}) for c in after] == [c.model_dump(exclude={"status"}) for c in december]  # fmt: skip
    # The first contracts ever are still there, years later.
    first = w.get("SIMINDEX22JANFUT")
    assert first.status.value == "DELISTED" and first.listed_at == datetime(2022, 1, 3, 3, 45, tzinfo=UTC)  # fmt: skip
    assert first.expiry == expiry_of("XSIM", 2022, 1) == datetime(2022, 1, 27, 10, 0, tzinfo=UTC)


def test_a_master_without_the_underlying_has_no_contracts() -> None:
    seed = load_seed()
    master = InstrumentMaster([i for i in seed.all() if i.symbol != FAMILY.underlying_symbol])
    listing = Listing(master, SyntheticMarket())
    listing.roll(NOW)
    assert len(master) == len(seed) - 1 and listing.underlying_ids == frozenset()


def test_the_underlying_has_no_recorded_action_the_prices_would_have_to_know(
    world: World,
) -> None:
    # Dividends, splits and bonus issues are not in a contract's price. If one is ever
    # recorded for the underlying, its contracts must stop being priced, not be wrong.
    assert world.under.instrument_id not in load_schedule()
    action = models.CorporateAction.model_validate(
        next(iter(load_schedule().values()))[0].model_dump()
        | {"instrument_id": world.under.instrument_id}
    )
    feed = SyntheticFeed(
        world.master, world.market, clock=lambda: NOW,
        schedule={world.under.instrument_id: [action]},
    )  # fmt: skip
    future = world.get("SIMINDEX27JANFUT")
    # No price, and no error that would cost the underlying its own quote.
    both = asyncio.run(feed.get_quotes([future.instrument_id, world.under.instrument_id]))
    assert [q.instrument_id for q in both] == [world.under.instrument_id]
    span = (NOW - timedelta(days=5), NOW)
    assert asyncio.run(feed.get_candles_page(future.instrument_id, Bar.field_1d, *span, limit=10)) == ([], None)  # fmt: skip
    assert A.FUTURE not in feed.manifest.asset_classes


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"underlying_instrument_id": None}, "needs an underlying"),
        ({"strike": None}, "needs a type"),
        ({"strike": "0"}, "needs a type"),
        ({"option_type": None}, "needs a type"),
        ({"exercise_style": None}, "needs a type"),
        ({"settlement_type": None}, "settlement type"),
        ({"listed_at": None}, "settlement type"),
        ({"expiry": None}, "needs an expiry"),
        ({"listed_at": "2027-01-28T10:00:00Z"}, "listed before it expires"),
        ({"asset_class": "FUTURE"}, "only an option"),
        ({"asset_class": "EQUITY", "option_type": None, "strike": None, "exercise_style": None}, "only a future or an option"),
    ],
)  # fmt: skip
def test_the_master_refuses_a_contract_with_a_term_missing(
    world: World, change: dict[str, Any], problem: str
) -> None:
    option = next(c for c in world.contracts(active=True) if c.asset_class is A.OPTION)
    broken = models.Instrument.model_validate(option.model_dump() | change)
    with pytest.raises(ValueError, match=problem):
        InstrumentMaster([broken])


# -- prices ---------------------------------------------------------------------------


def test_a_future_is_quoted_at_the_underlying_plus_interest_to_expiry(world: World) -> None:
    under = world.quote(world.under)
    assert under is not None and under.last is not None
    previous = under.last
    for symbol in ("SIMINDEX26DECFUT", "SIMINDEX27JANFUT", "SIMINDEX27FEBFUT"):
        contract = world.get(symbol)
        quote = world.quote(contract)
        assert quote is not None and quote.last is not None and contract.expiry is not None
        t = D(int((contract.expiry - NOW).total_seconds())) / D(365 * 86400)
        exact = under.last * (pricing.RATE * t).exp()
        assert abs(quote.last - exact) <= contract.tick_size / 2
        assert quote.last > previous  # a later month costs more to carry
        previous = quote.last
        assert quote.as_of == under.as_of and quote.data_source is models.DataSource.SYNTHETIC
        assert quote.currency == "INR" and quote.stale is False


def test_every_open_contract_has_a_usable_two_sided_quote(world: World) -> None:
    under = world.quote(world.under)
    assert under is not None and under.last is not None
    for contract in world.contracts(active=True):
        quote = world.quote(contract)
        assert quote is not None and quote.last is not None
        assert quote.bid is not None and quote.ask is not None
        tick = contract.tick_size
        assert tick <= quote.bid < quote.ask and quote.bid <= quote.last <= quote.ask
        assert all(price % tick == 0 for price in (quote.bid, quote.last, quote.ask))
        assert quote.bid_size is not None and quote.ask_size is not None
        assert quote.bid_size > 0 and quote.bid_size % contract.lot_size == 0
        assert quote.ask_size > 0 and quote.ask_size % contract.lot_size == 0
        assert quote.volume is not None and quote.volume % contract.lot_size == 0
        if contract.asset_class is A.OPTION:
            assert contract.strike is not None
            paid = under.last - contract.strike
            if contract.option_type is models.OptionType.PUT:
                paid = -paid
            # Never worth less than exercising at expiry would pay after interest, to a tick.
            assert quote.last >= paid - contract.strike * D("0.02") - tick


def test_calls_and_puts_of_one_strike_agree_to_a_tick(world: World) -> None:
    under = world.quote(world.under)
    assert under is not None and under.last is not None
    month = [c for c in world.contracts(active=True) if c.symbol.startswith("SIMINDEX27JAN")]
    for call in (c for c in month if c.option_type is models.OptionType.CALL):
        put = world.get(call.symbol[:-2] + "PE")
        c_quote, p_quote = world.quote(call), world.quote(put)
        assert c_quote is not None and p_quote is not None and call.expiry is not None
        assert c_quote.last is not None and p_quote.last is not None and call.strike is not None
        t = D(int((call.expiry - NOW).total_seconds())) / D(365 * 86400)
        parity = under.last - call.strike * (-pricing.RATE * t).exp()
        if min(c_quote.last, p_quote.last) > call.tick_size:  # not held up by the one-tick floor
            assert abs((c_quote.last - p_quote.last) - parity) <= call.tick_size


def test_the_same_prices_from_two_separate_feeds(world: World) -> None:
    other = World()
    for contract in world.contracts(active=True)[::7]:
        assert world.quote(contract) == other.quote(contract)
        span = (NOW - timedelta(days=3), NOW)
        assert world.candles(contract, Bar.field_15m, *span) == other.candles(contract, Bar.field_15m, *span)  # fmt: skip


def test_a_contract_has_no_price_before_it_was_listed(world: World) -> None:
    feb = world.get("SIMINDEX27FEBFUT")
    assert feb.listed_at is not None
    early = SyntheticFeed(world.master, world.market, clock=lambda: feb.listed_at - timedelta(seconds=1))  # type: ignore[operator]  # fmt: skip
    assert asyncio.run(early.get_quotes([feb.instrument_id])) == []
    candles = world.candles(feb, Bar.field_1d, datetime(2026, 1, 1, tzinfo=UTC), NOW)
    assert candles[0].start == feb.listed_at
    assert world.candles(feb, Bar.field_1d, datetime(2026, 1, 1, tzinfo=UTC), feb.listed_at) == []


def test_at_expiry_the_quote_is_the_final_value_with_nothing_to_trade_against() -> None:
    expiry = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    w = World(expiry + timedelta(hours=20))
    profile = w.master.profile(w.under.instrument_id)
    assert profile is not None
    close = w.market.quote(w.under, profile, now=expiry)
    assert close is not None and close.last is not None and close.as_of == expiry
    tick = FAMILY.tick_size

    def to_tick(amount: Decimal) -> Decimal:
        return max(tick, (amount / tick).to_integral_value() * tick)

    seen = set()
    for contract in (c for c in w.contracts() if c.expiry == expiry):
        assert contract.status.value == "DELISTED"
        quote = w.quote(contract)
        assert quote is not None and quote.as_of == expiry
        assert quote.bid is None and quote.ask is None and quote.bid_size is None
        if contract.asset_class is A.FUTURE:
            paid = close.last
        else:
            assert contract.strike is not None
            call = contract.option_type is models.OptionType.CALL
            paid = max(close.last - contract.strike if call else contract.strike - close.last, D(0))
            seen.add(paid > 0)
        assert quote.last == to_tick(paid)
    assert seen == {True, False}  # some ended with a value and some with none


def test_candles_stop_at_expiry_and_end_on_the_final_value() -> None:
    expiry = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    w = World(expiry + timedelta(days=5))
    start = datetime(2026, 12, 1, tzinfo=UTC)
    december = [c for c in w.contracts() if c.expiry == expiry]
    middle = december[len(december) // 2].strike
    picked = [c for c in december if c.strike in (None, middle)]
    assert [c.asset_class for c in picked].count(A.OPTION) == 2 and len(picked) == 3
    for contract in picked:
        final = w.quote(contract)
        assert final is not None
        daily = w.candles(contract, Bar.field_1d, start, w.now)
        assert daily[-1].start == datetime(2026, 12, 31, 3, 45, tzinfo=UTC)
        assert daily[-1].close == final.last
        minutes = w.candles(contract, Bar.field_1m, expiry - timedelta(minutes=30), w.now)
        assert len(minutes) == 30 and minutes[-1].start == expiry - timedelta(minutes=1)
        assert minutes[-1].close == final.last
        assert w.candles(contract, Bar.field_1m, expiry, w.now) == []


@pytest.mark.parametrize("interval", [Bar.field_1m, Bar.field_15m, Bar.field_1h, Bar.field_1d])
def test_every_candle_is_consistent_and_on_the_tick(world: World, interval: Any) -> None:
    span = timedelta(days=2) if interval is Bar.field_1m else timedelta(days=40)
    january = [c for c in world.contracts(active=True) if c.symbol.startswith("SIMINDEX27JAN")]
    picked = [world.get("SIMINDEX27JANFUT"), *january[::5]]
    assert {c.asset_class for c in picked} == {A.FUTURE, A.OPTION}
    for contract in picked:
        candles = world.candles(contract, interval, NOW - span, NOW)
        under = world.candles(world.under, interval, max(NOW - span, contract.listed_at), NOW)  # type: ignore[type-var]
        assert candles and [c.start for c in candles] == [c.start for c in under]
        for candle in candles:
            assert contract.tick_size <= candle.low <= min(candle.open, candle.close)
            assert candle.high >= max(candle.open, candle.close)
            assert all(p % contract.tick_size == 0 for p in (candle.open, candle.high, candle.low, candle.close))  # fmt: skip
            assert candle.volume >= 0 and candle.volume % contract.lot_size == 0
    future = world.get("SIMINDEX27JANFUT")
    assert sum(c.volume for c in world.candles(future, Bar.field_1d, NOW - span, NOW)) > 0


def test_a_put_moves_against_the_underlying_inside_a_candle(world: World) -> None:
    put, call = world.get("SIMINDEX27JAN310PE"), world.get("SIMINDEX27JAN310CE")
    span = (NOW - timedelta(days=30), NOW)
    under = world.candles(world.under, Bar.field_1d, *span)
    puts, calls = world.candles(put, Bar.field_1d, *span), world.candles(call, Bar.field_1d, *span)
    falls = [(u, p, c) for u, p, c in zip(under, puts, calls, strict=True) if u.close < u.open * D("0.995")]  # fmt: skip
    assert falls
    for _, p, c in falls:
        assert p.close > p.open and c.close < c.open


# -- over HTTP ------------------------------------------------------------------------


@pytest.fixture
def served(verifier: Any) -> dict[str, Any]:
    w = World()
    app = create_app(
        token_verifier=verifier, master=w.master, clock=lambda: w.now,
        feeds={models.DataSource.SYNTHETIC: w.feed}, listing=w.listing,
    )  # fmt: skip
    return {"client": TestClient(app), "world": w}


def test_the_chain_of_an_underlying_can_be_listed_and_filtered(
    served: dict[str, Any], trader: dict[str, str]
) -> None:
    client, w = served["client"], served["world"]
    base = f"/v1/markets/instruments?underlying_instrument_id={w.under.instrument_id}&limit=500"
    open_now = client.get(f"{base}&status=ACTIVE", headers=trader).json()
    assert len(open_now["items"]) == MONTHS_OPEN * PER_MONTH and open_now["next_cursor"] is None
    futures = client.get(f"{base}&status=ACTIVE&asset_class=FUTURE", headers=trader).json()
    assert [i["symbol"] for i in futures["items"]] == ["SIMINDEX26DECFUT", "SIMINDEX27FEBFUT", "SIMINDEX27JANFUT"]  # fmt: skip
    one = next(i for i in open_now["items"] if i["symbol"] == "SIMINDEX27JAN310PE")
    assert one | {"instrument_id": "", "listed_at": ""} == {
        "instrument_id": "", "symbol": "SIMINDEX27JAN310PE",
        "name": "Simulated Broad Market 310 put, January 2027", "venue": "SIM",
        "asset_class": "OPTION", "base_currency": None, "quote_currency": "INR", "isin": None,
        "tick_size": "0.05", "lot_size": "500", "min_quantity": "500", "min_notional": None,
        "contract_multiplier": "1", "expiry": "2027-01-28T10:00:00Z",
        "underlying_instrument_id": w.under.instrument_id, "option_type": "PUT",
        "strike": "310", "exercise_style": "EUROPEAN", "settlement_type": "CASH",
        "listed_at": "", "calendar": "XSIM", "status": "ACTIVE", "data_source": "SYNTHETIC",
        "provisional": None, "sharing_notice": None,
        "price_source": {
            "provider": "Simulated market", "venue": "SIM", "data_source": "SYNTHETIC", "sharing": "OPEN",
        },
    }  # fmt: skip
    assert client.get(f"/v1/markets/instruments/{one['instrument_id']}", headers=trader).json() == one  # fmt: skip
    expired = client.get(f"{base}&status=DELISTED&asset_class=FUTURE&limit=3", headers=trader).json()  # fmt: skip
    assert [i["symbol"] for i in expired["items"]] == ["SIMINDEX22APRFUT", "SIMINDEX22AUGFUT", "SIMINDEX22DECFUT"]  # fmt: skip
    assert expired["next_cursor"]
    # Without a status, years of expired contracts stay out of a search.
    everything = client.get("/v1/markets/instruments?venue=SIM&limit=500", headers=trader).json()
    contracts = [i for i in everything["items"] if i["underlying_instrument_id"]]
    assert len(contracts) == MONTHS_OPEN * PER_MONTH and everything["next_cursor"] is None
    assert all(i["status"] == "ACTIVE" for i in contracts)
    # An instrument that is not a contract has none of the new terms.
    plain = client.get(f"/v1/markets/instruments/{w.under.instrument_id}", headers=trader).json()
    assert plain["underlying_instrument_id"] is None and plain["strike"] is None
    bad = client.get("/v1/markets/instruments?status=EXPIRED", headers=trader)
    assert bad.status_code == 422 or bad.json()["code"] == "VALIDATION_FAILED"


def test_quotes_and_candles_of_a_contract_are_served_and_marked_generated(
    served: dict[str, Any], trader: dict[str, str]
) -> None:
    client, w = served["client"], served["world"]
    call = w.get("SIMINDEX27JAN310CE")
    quotes = client.get(f"/v1/markets/quotes?instrument_ids={call.instrument_id}", headers=trader).json()  # fmt: skip
    (quote,) = quotes["items"]
    assert quote["data_source"] == "SYNTHETIC" and quote["stale"] is False
    assert D(quote["bid"]) < D(quote["ask"])
    page = client.get(
        f"/v1/markets/candles?instrument_id={call.instrument_id}&interval=1d"
        "&from=2026-12-01T00:00:00Z&to=2026-12-23T00:00:00Z",
        headers=trader,
    ).json()
    assert page["data_source"] == "SYNTHETIC" and len(page["items"]) == 16
    connectors = client.get("/v1/markets/connectors", headers=trader).json()["items"]
    sim_row = next(c for c in connectors if c["venue"] == "SIM")
    assert {"FUTURE", "OPTION"} <= set(sim_row["asset_classes"])
    assert sim_row["orders"] is False and sim_row["simulated"] is True


async def test_an_expired_contract_gives_no_price_to_act_on() -> None:
    w = World(datetime(2026, 12, 31, 9, 30, tzinfo=UTC))
    service = MarketService(
        w.master, {models.DataSource.SYNTHETIC: w.feed}, QualityMonitor(), listing=w.listing,
        clock=lambda: w.now,
    )  # fmt: skip
    december, january = w.get("SIMINDEX26DECFUT"), w.get("SIMINDEX27JANFUT")
    assert set(await service.fresh_quotes([december, january])) == {
        december.instrument_id, january.instrument_id,
    }  # fmt: skip
    w.now = datetime(2027, 1, 1, 6, 0, tzinfo=UTC)  # the next session, after the expiry
    # Even a caller still holding the record from before the expiry gets no price for it.
    assert set(await service.fresh_quotes([december, january])) == {january.instrument_id}
    assert w.master.get(december.instrument_id).status.value == "DELISTED"


def test_futures_and_options_are_ordered_in_simulation_at_generated_prices_only() -> None:
    for asset_class in (A.FUTURE, A.OPTION):
        for mode in eligibility.ORDER_MODES:
            for prices in models.PriceKind:
                rule = eligibility.rule(asset_class, mode, prices)
                generated = prices is models.PriceKind.GENERATED
                assert rule.allowed is (generated and is_simulated(mode))


def test_simulated_history_begins_with_three_months_on_the_board() -> None:
    w = World(datetime(ANCHOR.year, ANCHOR.month, ANCHOR.day, 3, 45, tzinfo=UTC))
    assert sorted({c.symbol[8:13] for c in w.contracts()}) == ["22FEB", "22JAN", "22MAR"]
    assert date(2022, 1, 27) == expiry_of("XSIM", 2022, 1).astimezone(IST).date()


# -- settlement prices ----------------------------------------------------------------


def settlements(w: World, contract: models.Instrument, first: date, last: date) -> list[Any]:
    return asyncio.run(w.feed.get_settlement_prices(contract.instrument_id, first, last))


def test_a_future_is_settled_every_session_at_its_close_and_at_expiry_at_the_underlying() -> None:
    expiry = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    w = World(expiry + timedelta(days=4))
    future = next(c for c in w.contracts() if c.expiry == expiry and c.asset_class is A.FUTURE)
    assert future.listed_at is not None
    found = settlements(w, future, date(2026, 9, 1), date(2027, 1, 31))
    daily = w.candles(future, Bar.field_1d, future.listed_at, expiry)
    assert [s.trading_date for s in found] == [c.start.astimezone(IST).date() for c in daily]
    assert [s.kind.value for s in found] == ["DAILY"] * (len(found) - 1) + ["FINAL"]
    assert all(s.settled_at.astimezone(IST).hour == 15 for s in found)
    # Every day before the last is the closing price of that day's candle.
    assert [s.price for s in found[:-1]] == [c.close for c in daily[:-1]]
    assert all(s.underlying_price is None for s in found[:-1])
    # The last day is the closing price of the underlying itself, not rounded to the tick.
    under = w.candles(w.under, Bar.field_1d, expiry - timedelta(hours=8), expiry)[-1]
    last = found[-1]
    assert last.settled_at == expiry and last.price == last.underlying_price == under.close
    assert {s.currency for s in found} == {"INR"}
    assert {s.data_source for s in found} == {models.DataSource.SYNTHETIC}
    # A narrower range is the same facts, cut.
    assert settlements(w, future, date(2026, 12, 30), date(2026, 12, 31)) == found[-2:]
    assert settlements(w, future, date(2027, 1, 1), date(2027, 1, 31)) == []


def test_an_option_ends_at_what_exercising_it_pays_which_may_be_nothing() -> None:
    expiry = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    w = World(expiry + timedelta(days=4))
    worthless = paying = 0
    for option in (c for c in w.contracts() if c.expiry == expiry and c.asset_class is A.OPTION):
        (final,) = settlements(w, option, date(2026, 12, 31), date(2026, 12, 31))
        assert final.kind.value == "FINAL" and option.strike is not None
        assert final.underlying_price is not None
        call = option.option_type is models.OptionType.CALL
        paid = final.underlying_price - option.strike if call else option.strike - final.underlying_price  # fmt: skip
        assert final.price == max(paid, D(0))
        worthless += final.price == 0
        paying += final.price > 0
    assert worthless and paying and worthless + paying == PER_MONTH - 1


def test_only_completed_sessions_are_settled_and_only_contracts(world: World) -> None:
    future = world.get("SIMINDEX27JANFUT")
    found = settlements(world, future, date(2026, 12, 1), date(2027, 3, 1))
    # The clock stands inside the session of 23 December, which has not closed.
    assert found[-1].trading_date == date(2026, 12, 22)
    assert {s.kind.value for s in found} == {"DAILY"}
    assert settlements(world, world.under, date(2026, 12, 1), date(2026, 12, 22)) == []
    again = World()
    assert settlements(again, future, date(2026, 12, 1), date(2027, 3, 1)) == found


def test_settlement_prices_over_http(served: dict[str, Any], trader: dict[str, str]) -> None:
    client, w = served["client"], served["world"]
    put = w.get("SIMINDEX27JAN310PE")
    path = f"/v1/markets/instruments/{put.instrument_id}/settlement-prices"
    answer = client.get(f"{path}?from=2026-12-21&to=2026-12-23", headers=trader).json()
    assert answer["instrument_id"] == put.instrument_id
    assert answer["simulated"] is True and answer["data_source"] == "SYNTHETIC"
    assert [(i["trading_date"], i["kind"], i["currency"], i["data_source"]) for i in answer["items"]] == [
        ("2026-12-21", "DAILY", "INR", "SYNTHETIC"),
        ("2026-12-22", "DAILY", "INR", "SYNTHETIC"),
    ]  # fmt: skip
    assert answer["items"][0]["settled_at"] == "2026-12-21T10:00:00Z"
    assert D(answer["items"][0]["price"]) > 0 and answer["items"][0]["underlying_price"] is None
    for query, status in (("from=2026-12-23&to=2026-12-21", 422), ("from=2025-01-01&to=2026-12-21", 422), ("from=2026-12-21", 422)):  # fmt: skip
        assert client.get(f"{path}?{query}", headers=trader).status_code == status
    assert client.get(f"{path}?from=2026-12-21&to=2026-12-23").status_code == 401
    unknown = "/v1/markets/instruments/ins_00000000000000000000000000/settlement-prices"
    assert client.get(f"{unknown}?from=2026-12-21&to=2026-12-23", headers=trader).status_code == 404


def test_final_settlements_of_many_contracts_in_one_answer(
    verifier: Any, trader: dict[str, str]
) -> None:
    """What the risk service closes expired positions from: only stated facts, and nothing
    for a contract that has not ended."""
    expiry = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    w = World(expiry - timedelta(seconds=1))
    app = create_app(
        token_verifier=verifier, master=w.master, clock=lambda: w.now,
        feeds={models.DataSource.SYNTHETIC: w.feed}, listing=w.listing,
    )  # fmt: skip
    client = TestClient(app)
    ending = [c for c in w.contracts() if c.expiry == expiry]
    later = w.get("SIMINDEX27JANFUT")
    path = "/v1/markets/settlement-prices/final"

    def ask(*instruments: models.Instrument) -> Any:
        ids = ",".join(i.instrument_id for i in instruments)
        return client.get(f"{path}?instrument_ids={ids}", headers=trader)

    # A second before expiry nothing has ended: an empty answer, not an error.
    assert ask(*ending, later, w.under).json() == {"items": []}

    w.now = expiry
    items = ask(*ending, later, w.under, ending[0]).json()["items"]
    assert [i["instrument_id"] for i in items] == [c.instrument_id for c in ending]
    assert len(ending) == PER_MONTH and {D(i["price"]) == 0 for i in items} == {True, False}
    for contract, item in zip(ending, items, strict=True):
        day = f"/v1/markets/instruments/{contract.instrument_id}/settlement-prices"
        listed = client.get(f"{day}?from=2026-12-31&to=2026-12-31", headers=trader).json()
        (final,) = listed["items"]
        assert final["kind"] == "FINAL"
        # The same fact as the day-by-day list, with the labels a recorded figure needs.
        assert item == {
            "instrument_id": contract.instrument_id, "trading_date": "2026-12-31",
            "settled_at": "2026-12-31T10:00:00Z", "price": final["price"], "currency": "INR",
            "underlying_price": final["underlying_price"], "data_source": "SYNTHETIC",
            "simulated": True, "price_source": listed["price_source"], "sharing_notice": None,
        }  # fmt: skip
        assert item["underlying_price"] is not None

    # Years later the answer is the same, also once the contracts are delisted.
    w.now = expiry + timedelta(days=400)
    assert ask(*ending).json()["items"] == items
    assert w.get(ending[0].symbol).status.value == "DELISTED"

    assert client.get(f"{path}?instrument_ids={later.instrument_id}").status_code == 401
    assert client.get(path, headers=trader).status_code == 422
    assert client.get(f"{path}?instrument_ids=nonsense", headers=trader).status_code == 422
    unknown = "ins_00000000000000000000000000"
    assert client.get(f"{path}?instrument_ids={unknown}", headers=trader).status_code == 404
    many = ",".join([later.instrument_id, *(c.instrument_id for c in w.contracts())][:101])
    assert len(many.split(",")) == 101
    assert client.get(f"{path}?instrument_ids={many}", headers=trader).status_code == 422


# -- the option chain and its Greeks ------------------------------------------------------


def chain(w: World, expiry: date | None = None) -> models.OptionChain:
    found = asyncio.run(w.feed.get_option_chain(w.under.instrument_id, expiry))
    assert found is not None
    return found


def _option(kind: str, strike: str) -> models.Instrument:
    w = World()
    template = w.get("SIMINDEX27JAN310CE")
    return models.Instrument.model_validate(
        template.model_dump() | {"option_type": kind, "strike": strike}
    )


@given(
    kind=st.sampled_from(["CALL", "PUT"]),
    spot=st.decimals("250", "380", places=2),
    strike=st.sampled_from(["270", "290", "310", "330", "350"]),
    days=st.integers(3, 120),
    vol=st.decimals("0.10", "0.45", places=2),
)
@settings(max_examples=120, deadline=None)
def test_the_greeks_are_the_slopes_of_the_price_formula(
    kind: str, spot: Decimal, strike: str, days: int, vol: Decimal
) -> None:
    """Each Greek is checked against the formula itself, moved a little: the price a little
    higher and lower, an hour earlier and later, a little more and less volatile. So what is
    shown as a Greek is what the served prices actually do."""
    option = _option(kind, strike)
    t = pricing.years(days * 86400)
    found = pricing.greeks(option, spot, vol, t)
    assert found is not None

    def price(s: Decimal = spot, v: Decimal = vol, at: Decimal = t) -> Decimal:
        return pricing.value(option, s, v, at)

    h = D("0.01")
    slope = (price(spot + h) - price(spot - h)) / (2 * h)
    # A second difference divides by the step squared, so at a step of 0.01 it would show the
    # last digits of the approximated normal curve and not the curve. 0.3 is wide enough.
    wide = D("0.3")
    curve = (price(spot + wide) - 2 * price() + price(spot - wide)) / (wide * wide)
    # Time is moved an hour each way and stated per day, as theta is: over a whole day the
    # price of an option near its end does not move in a straight line.
    hour = 3600
    a_day = (
        price(at=pricing.years(days * 86400 - hour)) - price(at=pricing.years(days * 86400 + hour))
    ) / 2 * 24  # fmt: skip
    a_point = (price(v=vol + D("0.0001")) - price(v=vol - D("0.0001"))) / 2 * 100
    assert abs(found.delta - slope) < D("0.0005")
    assert abs(found.gamma - curve) < max(D("0.0005"), curve * D("0.01"))
    assert abs(found.vega - a_point) < D("0.0005")
    assert abs(found.theta - a_day) < max(D("0.0005"), abs(a_day) * D("0.01"))
    # What must hold for any option of this kind.
    assert (0 <= found.delta <= 1) if kind == "CALL" else (-1 <= found.delta <= 0)
    assert found.gamma >= 0 and found.vega >= 0
    other = pricing.greeks(_option("PUT" if kind == "CALL" else "CALL", strike), spot, vol, t)
    assert other is not None
    call, put = (found, other) if kind == "CALL" else (other, found)
    assert abs(call.delta - put.delta - 1) <= D("0.000002"), "a call and a put differ by one"
    assert call.gamma == put.gamma and call.vega == put.vega


def test_there_are_no_greeks_at_expiry_or_for_a_future(world: World) -> None:
    call, future = world.get("SIMINDEX27JAN310CE"), world.get("SIMINDEX27JANFUT")
    assert pricing.greeks(call, D(310), D("0.2"), D(0)) is None
    assert pricing.greeks(future, D(310), D("0.2"), D("0.1")) is None


def test_the_chain_lists_every_strike_of_the_nearest_expiry_with_quotes_and_greeks(
    world: World,
) -> None:
    found = chain(world)
    assert found.simulated is True and found.data_source is models.DataSource.SYNTHETIC
    ends = [e.expires_at for e in found.expiries]
    assert ends == sorted(ends) and len(ends) == MONTHS_OPEN
    assert [e.day for e in found.expiries] == [e.date() for e in ends]
    assert found.expiry == ends[0] == datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    assert len(found.rows) == 2 * FAMILY.strikes_each_side + 1
    assert [r.strike for r in found.rows] == sorted(r.strike for r in found.rows)
    assert found.lot_size == FAMILY.lot_size and found.currency == "INR"
    assert found.interest_rate == pricing.RATE and found.model == "BLACK_SCHOLES_EUROPEAN@1"
    spot = world.quote(world.under)
    assert spot is not None and found.underlying_price == spot.last
    future = world.master.find(found.future_instrument_id or "")
    assert future is not None and future.asset_class is A.FUTURE and future.expiry == found.expiry
    assert found.future_price == world.quote(future).last  # type: ignore[union-attr]
    for row in found.rows:
        call, put = row.call, row.put
        assert call is not None and put is not None
        for leg, kind in ((call, "CALL"), (put, "PUT")):
            listed = world.master.find(leg.instrument_id)
            assert listed is not None and listed.strike == row.strike
            assert listed.option_type is not None and listed.option_type.value == kind
            quote = world.quote(listed)
            assert quote is not None
            assert (leg.bid, leg.ask, leg.last) == (quote.bid, quote.ask, quote.last)
            assert leg.implied_volatility == found.volatility
            assert leg.intrinsic_value is not None and leg.time_value is not None
            assert leg.last is not None and leg.intrinsic_value >= 0
            assert leg.time_value == leg.last - leg.intrinsic_value
            assert None not in (leg.delta, leg.gamma, leg.theta, leg.vega)
        assert call.delta is not None and put.delta is not None
        assert 0 <= call.delta <= 1 and -1 <= put.delta <= 0
    # The higher the strike, the less a call moves with the underlying.
    deltas = [r.call.delta for r in found.rows if r.call and r.call.delta is not None]
    assert deltas == sorted(deltas, reverse=True)
    assert chain(World()) == found, "the same moment gives the same chain"


def test_a_put_deep_in_the_money_is_worth_less_than_exercising_now_would_pay(world: World) -> None:
    """It can only be exercised at the end, so its strike counts at today's value. The time
    value says so with its sign, and never falls below the interest on the strike. A call
    pays its strike later too, which only helps it."""
    below = 0
    for end in chain(world).expiries:
        found = chain(world, end.day)
        assert found.as_of is not None
        t = pricing.years((end.expires_at - found.as_of).total_seconds())
        for row in found.rows:
            assert row.call is not None and row.put is not None
            assert row.call.time_value is not None and row.put.time_value is not None
            assert row.call.time_value >= -FAMILY.tick_size, "at most the rounding to a tick"
            assert row.put.time_value >= -(row.strike * pricing.RATE * t + FAMILY.tick_size)
            below += row.put.time_value < -FAMILY.tick_size
    assert below > 0


def test_the_chain_of_another_expiry_and_of_an_instrument_without_options(world: World) -> None:
    nearest = chain(world)
    later = chain(world, nearest.expiries[1].day)
    assert later.expiry == nearest.expiries[1].expires_at and later.expiries == nearest.expiries
    assert {r.call.instrument_id for r in later.rows if r.call}.isdisjoint(
        {r.call.instrument_id for r in nearest.rows if r.call}
    )
    none = chain(world, date(2026, 12, 24))
    assert none.expiry is None and none.rows == [] and none.expiries == nearest.expiries
    share = world.master.by_symbol("SIM", "SIMBANK")
    assert share is not None
    # A share has no options. The feed has nothing to say; the service answers no rows.
    empty = asyncio.run(world.feed.get_option_chain(share.instrument_id, None))
    assert empty is None or (empty.rows == [] and empty.expiries == [])


def test_the_option_chain_over_http(served: dict[str, Any], trader: dict[str, str]) -> None:
    client, w = served["client"], served["world"]
    path = f"/v1/markets/instruments/{w.under.instrument_id}/option-chain"
    answer = client.get(path, headers=trader)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["simulated"] is True and body["data_source"] == "SYNTHETIC"
    assert body["expiry"] == "2026-12-31T10:00:00Z" and len(body["rows"]) == 17
    quotes = client.get(
        "/v1/markets/quotes", params={"instrument_ids": w.under.instrument_id}, headers=trader
    ).json()
    source = quotes["items"][0]["price_source"]
    assert source is not None and body["price_source"] == source and body["sharing_notice"] is None
    leg = body["rows"][8]["call"]
    assert isinstance(leg["delta"], str) and 0 < D(leg["delta"]) < 1, "figures are decimal strings"
    assert D(leg["theta"]) < 0 < D(leg["vega"])
    month = client.get(f"{path}?expiry=2027-01-28", headers=trader).json()
    assert month["expiry"] == "2027-01-28T10:00:00Z"
    assert client.get(f"{path}?expiry=2026-12-24", headers=trader).status_code == 422
    assert client.get(path).status_code == 401
    unknown = "/v1/markets/instruments/ins_00000000000000000000000000/option-chain"
    assert client.get(unknown, headers=trader).status_code == 404
    share = w.master.by_symbol("SIM", "SIMBANK")
    flat = client.get(
        f"/v1/markets/instruments/{share.instrument_id}/option-chain", headers=trader
    ).json()
    assert flat["rows"] == [] and flat["expiries"] == [] and flat["simulated"] is True
    assert flat["price_source"] is not None


def test_no_price_of_a_contract_changes_without_a_new_pricing_version() -> None:
    """The quotes and candles of a future, a call and a put on fixed days. The hash was taken
    before the formula moved to the SDK. A change that alters any price fails here, and needs
    a new ``PRICING_VERSION`` with a new hash next to it."""
    now = datetime(2026, 12, 15, 6, 0, tzinfo=UTC)
    master, market = load_seed(), SyntheticMarket()
    Listing(master, market).roll(now)
    feed = SyntheticFeed(master, market, clock=lambda: now)
    contracts = [c for c in master.all() if c.underlying_instrument_id is not None and c.expiry is not None and c.expiry > now]  # fmt: skip
    expiry = min(c.expiry for c in contracts if c.expiry is not None)
    near = sorted((c for c in contracts if c.expiry == expiry), key=lambda c: c.symbol)
    options = [c for c in near if c.asset_class is models.AssetClass.OPTION]
    chosen = [
        *(c for c in near if c.asset_class is models.AssetClass.FUTURE),
        *(c for c in options if c.option_type is models.OptionType.CALL),
        *(c for c in options if c.option_type is models.OptionType.PUT),
    ]

    async def read() -> list[Any]:
        seen: list[Any] = []
        for contract in chosen:
            [quote] = await feed.get_quotes([contract.instrument_id])
            seen.append([contract.symbol, quote.bid, quote.ask, quote.last, quote.volume])
            for interval, days in ((models.CandleInterval.field_1d, 40), (models.CandleInterval.field_1m, 1)):  # fmt: skip
                candles = await feed.get_candles(contract.instrument_id, interval, now - timedelta(days=days), now)  # fmt: skip
                assert candles
                seen.extend([c.start.isoformat(), c.open, c.high, c.low, c.close, c.volume] for c in candles)  # fmt: skip
        return seen

    assert (pricing.PRICING_VERSION, sha256_hex(asyncio.run(read()))) == (
        1,
        "0500c74aa3edb4434b188c924abf6922d426f5fd23cf1ac7bba94b3f6f4c6bcd",
    )


# -- what one bought lot comes to at its end (V3-29.03) ----------------------------------


def _bought(
    contract: models.Instrument, ask: str, now: datetime = NOW, spot: str = "310.00"
) -> models.ContractPayoff:
    quote = models.Quote(
        instrument_id=contract.instrument_id, ask=D(ask), as_of=now, received_at=now,
        currency="INR", stale=False, data_source=models.DataSource.SYNTHETIC, sequence=1,
    )  # fmt: skip
    under = quote.model_copy(update={"ask": None, "last": D(spot)})
    return payoff(contract, quote, under, now)


# Worked by hand for lots of 500 units: symbol, price asked, largest loss, break-even, and
# the result at end prices that are among the points. With 36 days left and the market at 310
# the outermost are 13% away: 40% times the root of 36.2 / 365 is 12.6%.
HAND_WORKED = [
    ("SIMINDEX27JAN310CE", "8.05", "4025", "318.05",
     {"269.70": "-4025", "310": "-4025", "318.05": "0", "330.15": "6050", "350.30": "16125"}),
    ("SIMINDEX27JAN310PE", "7.10", "3550", "302.90",
     {"269.70": "16600", "302.90": "0", "310": "-3550", "350.30": "-3550"}),
    ("SIMINDEX27JANFUT", "310", "155000", "310",
     {"269.70": "-20150", "310": "0", "330.15": "10075", "350.30": "20150"}),
]  # fmt: skip


@pytest.mark.req("V3-29.03")
@pytest.mark.parametrize(("symbol", "ask", "loss", "even", "results"), HAND_WORKED)
def test_a_bought_lot_comes_to_what_was_worked_out_by_hand(
    world: World, symbol: str, ask: str, loss: str, even: str, results: dict[str, str]
) -> None:
    found = _bought(world.get(symbol), ask)
    assert found.units == 500 and found.price == D(ask) and found.price_as_of == NOW
    assert found.largest_loss is not None and found.largest_loss.amount == D(loss)
    assert found.break_even == D(even) and found.simulated is True
    at = {p.underlying_price: p for p in found.points}
    assert list(at) == sorted(at)
    assert {p.underlying_price.as_tuple().exponent for p in found.points} == {-2}
    assert found.underlying_price == 310 and at[D(310)].change_pct == 0
    assert [min(at), max(at)] == [D("269.70"), D("350.30")]
    assert (at[min(at)].change_pct, at[max(at)].change_pct) == (-13, 13)
    for end, result in results.items():
        point = at[D(end)]
        assert point.result.amount == D(result)
        assert point.worth.amount == D(result) + D(loss)


@pytest.mark.req("V3-29.03")
@given(ask=st.integers(min_value=1, max_value=8000), pick=st.integers(min_value=0, max_value=PER_MONTH - 1))  # fmt: skip
@settings(max_examples=150, deadline=None)
def test_no_end_price_loses_more_than_the_largest_loss(world: World, ask: int, pick: int) -> None:
    contract = world.contracts(active=True)[pick]
    found = _bought(contract, str(D(ask) * contract.tick_size))
    assert found.largest_loss is not None and found.points
    assert all(p.result.amount >= -found.largest_loss.amount for p in found.points)
    assert all(p.underlying_price > 0 for p in found.points)
    if found.break_even is None:  # a put that costs more than its strike never comes out even
        assert contract.option_type is models.OptionType.PUT and D(ask) * contract.tick_size >= (contract.strike or 0)  # fmt: skip
        assert all(p.result.amount < 0 for p in found.points)
    else:
        assert [p.result.amount for p in found.points if p.underlying_price == found.break_even] == [0]  # fmt: skip


@pytest.mark.req("V3-29.03")
def test_the_payoff_over_http_uses_the_asking_price_and_invents_none(
    served: dict[str, Any], trader: dict[str, str]
) -> None:
    client, w = served["client"], served["world"]
    call = w.get("SIMINDEX27JAN310CE")

    def ask(instrument: models.Instrument) -> dict[str, Any]:
        path = f"/v1/markets/instruments/{instrument.instrument_id}/payoff"
        answer = client.get(path, headers=trader)
        assert answer.status_code == 200, answer.text
        return answer.json()  # type: ignore[no-any-return]

    def nothing(body: dict[str, Any]) -> bool:
        figures = ("units", "price", "price_as_of", "largest_loss", "break_even")
        return body["points"] == [] and all(body[f] is None for f in figures)

    body = ask(call)
    quote = client.get("/v1/markets/quotes", params={"instrument_ids": call.instrument_id}, headers=trader).json()["items"][0]  # fmt: skip
    assert (body["price"], body["price_as_of"]) == (quote["ask"], quote["as_of"])
    assert body["simulated"] is True and body["price_source"] == quote["price_source"]
    assert D(body["largest_loss"]["amount"]) == 500 * D(quote["ask"])
    assert isinstance(body["points"][0]["result"]["amount"], str)

    assert nothing(ask(w.under)), "a share has no end"
    w.now = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
    assert nothing(ask(call)), "after the close nobody asks a price"
    w.now = datetime(2027, 1, 28, 10, 0, tzinfo=UTC)
    assert nothing(ask(call)), "it has ended"
    path = f"/v1/markets/instruments/{call.instrument_id}/payoff"
    assert client.get(path).status_code == 401
    unknown = "/v1/markets/instruments/ins_00000000000000000000000000/payoff"
    assert client.get(unknown, headers=trader).status_code == 404


@pytest.mark.req("V3-29.03")
def test_without_a_current_asking_price_nothing_is_worked_out(world: World) -> None:
    contract = world.get("SIMINDEX27JAN310CE")
    quote = world.quote(contract)
    under = world.quote(world.under)
    assert quote is not None and under is not None
    assert payoff(contract, quote, under, NOW).points
    for change in ({"ask": None}, {"stale": True}):
        found = payoff(contract, quote.model_copy(update=change), under, NOW)
        assert found.points == [] and found.price is None and found.largest_loss is None
    for missing in (None, *(under.model_copy(update=x) for x in ({"last": None}, {"stale": True}))):
        assert payoff(contract, quote, missing, NOW).points == []
    delivered = contract.model_copy(update={"settlement_type": models.SettlementType.PHYSICAL})
    assert payoff(delivered, quote, under, NOW).points == []


@pytest.mark.req("V3-29.03")
def test_the_end_prices_fit_the_time_left(world: World) -> None:
    """Close to its end a contract is not shown with ends the market would need months for,
    and the strike and the break-even are in the table even when they lie outside."""
    contract = world.get("SIMINDEX27JAN310CE")
    assert contract.expiry is not None

    def widest(days: int, spot: str = "310.00") -> Decimal:
        assert contract.expiry is not None
        found = _bought(contract, "2.00", contract.expiry - timedelta(days=days), spot)
        assert {D(spot), D(310), D(312)} <= {p.underlying_price for p in found.points}
        return max(p.change_pct for p in found.points)

    assert [widest(d) for d in (90, 30, 3, 1)] == [20, 12, 4, 3]
    assert widest(0 + 1, "250.00") == D("24.8"), "the break-even of 312"
