"""The simulated venue: how orders fill, and that the same input gives the same output."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_adapter_paper import KIND
from aadhi_adapter_paper.venue import (
    CONTRACT_FEE_SCHEDULE,
    FEE_SCHEDULE,
    ContractTerms,
    PaperVenue,
    estimate_contract_fees,
    estimate_fees,
)
from aadhi_contracts import models
from aadhi_sdk.adapters import ExecutionVenue
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

NOW = datetime(2026, 1, 5, 4, 0, tzinfo=UTC)
TENANT, ACCOUNT, INSTRUMENT = new_id("tenant"), new_id("account"), new_id("instrument")


class Market:
    def __init__(self) -> None:
        self.quote: dict[str, Any] | None = None
        self.set("99.95", "100.00", size="40")

    def set(self, bid: str, ask: str, *, size: str | None = "40", last: str | None = None, stale: bool = False) -> None:  # fmt: skip
        self.quote = {
            "instrument_id": INSTRUMENT, "bid": bid, "ask": ask, "last": last or ask,
            "bid_size": size, "ask_size": size, "currency": "INR", "as_of": NOW,
            "received_at": NOW, "stale": stale, "data_source": "SYNTHETIC", "sequence": 1,
        }  # fmt: skip

    async def __call__(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        assert tenant_id == TENANT
        return models.Quote.model_validate(self.quote) if self.quote else None


def order(client_order_id: str = "client-0001", **intent: Any) -> models.Order:
    fields: dict[str, Any] = {
        "intent_id": new_id("intent"), "tenant_id": TENANT, "account_id": ACCOUNT,
        "instrument_id": INSTRUMENT, "side": "BUY", "type": "MARKET", "quantity": "10",
        "time_in_force": "DAY", "client_order_id": client_order_id, "source": "MANUAL",
        "mode": "PAPER", "decision_time": NOW, "expires_at": NOW + timedelta(minutes=1),
        "intent_hash": "a" * 64,
    }  # fmt: skip
    fields.update(intent)
    return models.Order.model_validate(
        {
            "order_id": new_id("order"),
            "account_id": ACCOUNT,
            "intent": fields,
            "state": "SUBMITTING",
            "filled_quantity": "0",
            "remaining_quantity": fields["quantity"],
            "venue": "PAPER",
            "created_at": NOW,
            "updated_at": NOW,
            "state_sequence": 3,
            "mode": "PAPER",
            "simulated": True,
        }
    )


@pytest.fixture
def market() -> Market:
    return Market()


@pytest.fixture
def venue(market: Market) -> PaperVenue:
    return PaperVenue(market, clock=lambda: NOW)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.mark.req("V3-10.04")
def test_it_is_a_simulated_execution_venue_and_says_so(venue: PaperVenue) -> None:
    assert isinstance(venue, ExecutionVenue)
    manifest = venue.manifest
    assert manifest.kind == KIND == "EXECUTION_SIMULATED" and manifest.simulated is True
    assert manifest.extra["fee_schedule"] == FEE_SCHEDULE
    assert run(venue.health()) is True


@pytest.mark.req("V3-10.02")
def test_a_market_buy_pays_the_ask_and_a_sell_gets_the_bid(venue: PaperVenue) -> None:
    bought = run(venue.submit(order("client-buy1")))
    sold = run(venue.submit(order("client-sell", side="SELL")))
    assert bought.state.value == "FILLED" and bought.fills[0].price.amount == Decimal("100.00")
    assert sold.state.value == "FILLED" and sold.fills[0].price.amount == Decimal("99.95")
    assert bought.simulated and all(f.simulated for f in bought.fills + sold.fills)
    fees = bought.fills[0].fees
    assert fees.fee_schedule_version == FEE_SCHEDULE
    assert fees.total == (fees.brokerage or 0) + (fees.exchange_fees or 0) == Decimal("0.33")


@pytest.mark.req("V3-10.02")
def test_a_large_market_order_walks_worse_prices_then_runs_out_of_depth(venue: PaperVenue) -> None:
    big = run(venue.submit(order(quantity="100")))
    prices = [f.price.amount for f in big.fills]
    assert prices == sorted(prices) and prices[0] == Decimal("100.00") and prices[1] == Decimal("100.05")  # fmt: skip
    assert sum(f.quantity for f in big.fills) == 100 and big.state.value == "FILLED"
    huge = run(venue.submit(order("client-huge", quantity="500")))
    assert huge.state.value == "CANCELED" and huge.filled_quantity == 200
    assert huge.remaining_quantity == 0


@pytest.mark.req("V3-10.02")
def test_a_limit_order_rests_then_fills_in_parts_as_the_market_comes_to_it(
    venue: PaperVenue, market: Market
) -> None:
    resting = run(venue.submit(order(type="LIMIT", limit_price="99.00", quantity="100")))
    assert resting.state.value == "WORKING" and not resting.fills
    assert run(venue.advance()) == []
    market.set("98.90", "98.95", size="40")
    first = run(venue.advance())[0]
    assert first.state.value == "PARTIALLY_FILLED" and first.filled_quantity == 40
    assert first.fills[0].price.amount == Decimal("98.95")  # the quote, not the limit
    run(venue.advance())
    done = run(venue.advance())[0]
    assert done.state.value == "FILLED" and done.filled_quantity == 100
    assert done.average_fill_price is not None and done.average_fill_price.amount == Decimal("98.95")  # fmt: skip
    assert len({f.venue_execution_id for f in done.fills}) == 3


@pytest.mark.req("V3-10.02")
def test_time_in_force(venue: PaperVenue) -> None:
    ioc = run(venue.submit(order("client-ioc1", type="LIMIT", limit_price="100.00", quantity="100", time_in_force="IOC")))  # fmt: skip
    assert ioc.state.value == "CANCELED" and ioc.filled_quantity == 40
    fok = run(venue.submit(order("client-fok1", type="LIMIT", limit_price="100.00", quantity="100", time_in_force="FOK")))  # fmt: skip
    assert fok.state.value == "REJECTED" and not fok.fills
    fok_ok = run(venue.submit(order("client-fok2", type="LIMIT", limit_price="100.00", quantity="40", time_in_force="FOK")))  # fmt: skip
    assert fok_ok.state.value == "FILLED"


class Exchange:
    """A venue on a clock a test moves, for one instrument on the calendar it names."""

    def __init__(self, market: Market, calendar: str | None, placed: datetime) -> None:
        self.market, self.calendar, self.now, self.asked, self.down = market, calendar, placed, 0, False  # fmt: skip
        self.venue = PaperVenue(market, calendar_of=self.calendar_of, clock=lambda: self.now)

    async def calendar_of(self, tenant_id: str, instrument_id: str) -> str | None:
        assert (tenant_id, instrument_id) == (TENANT, INSTRUMENT)
        self.asked += 1
        if self.down:
            raise TimeoutError("no answer")
        return self.calendar

    def rest(self, client_order_id: str, tif: str = "DAY", quantity: str = "10", price: str = "90.00") -> None:  # fmt: skip
        placed = order(client_order_id, type="LIMIT", limit_price=price, quantity=quantity, time_in_force=tif, decision_time=self.now, expires_at=self.now + timedelta(minutes=1))  # fmt: skip
        run(self.venue.submit(placed))

    def pass_at(self, now: datetime) -> dict[str, str]:
        """What one pass at ``now`` changed, by client order ID."""
        self.now = now
        return {o.intent.client_order_id: o.state.value for o in run(self.venue.advance())}


@pytest.mark.req("V3-10.02")
@pytest.mark.parametrize(
    ("calendar", "placed", "ends"),
    [
        ("XSIM", datetime(2026, 12, 22, 5, 0, tzinfo=UTC), datetime(2026, 12, 22, 10, 0, tzinfo=UTC)),
        # Placed after the close on a Friday: good for Monday's session.
        ("XSIM", datetime(2026, 12, 18, 10, 0, tzinfo=UTC), datetime(2026, 12, 21, 10, 0, tzinfo=UTC)),
        # A market that never closes ends its day at midnight UTC.
        ("24x7", datetime(2026, 12, 20, 23, 0, tzinfo=UTC), datetime(2026, 12, 21, tzinfo=UTC)),
        (None, datetime(2026, 12, 20, 23, 0, tzinfo=UTC), datetime(2026, 12, 21, tzinfo=UTC)),
    ],
)  # fmt: skip
def test_a_day_order_ends_with_its_trading_day(
    market: Market, calendar: str | None, placed: datetime, ends: datetime
) -> None:
    exchange = Exchange(market, calendar, placed)
    exchange.rest("client-day1")
    exchange.rest("client-part", price="100.00", quantity="50")  # 40 of it trade at once
    exchange.rest("client-gtc1", "GTC")
    market.set("99.95", "100.05")
    assert exchange.pass_at(ends - timedelta(seconds=1)) == {}
    market.set("80.00", "80.05")  # the price every order waited for, a moment too late
    assert exchange.pass_at(ends) == {
        "client-day1": "EXPIRED", "client-part": "EXPIRED", "client-gtc1": "FILLED",
    }  # fmt: skip
    part = run(exchange.venue.query(ACCOUNT, "client-part"))
    assert part.filled_quantity == 40
    assert exchange.pass_at(ends + timedelta(days=1)) == {}
    assert exchange.asked == 2  # once for each DAY order


@pytest.mark.req("V3-10.02", "V3-13.09")
@pytest.mark.parametrize("asked", ["calendar_of", "quotes"])
def test_a_cancel_while_the_venue_waits_for_an_answer_stands(market: Market, asked: str) -> None:
    """The cancel arrives while a pass is asking for the calendar or for the prices, at the
    end of the day or with a price that would trade. It was answered CANCELED, and stays so."""
    placed = datetime(2026, 12, 22, 5, 0, tzinfo=UTC)
    exchange = Exchange(market, "XSIM", placed)
    exchange.rest("client-day1")
    market.set("80.00", "80.05")
    venue = exchange.venue
    resting = run(venue.query(ACCOUNT, "client-day1"))
    ask = getattr(venue, f"_{asked}")

    async def cancelled_meanwhile(tenant_id: str, instrument_id: str) -> Any:
        assert (await venue.cancel(resting)).state.value == "CANCELED"
        return await ask(tenant_id, instrument_id)

    setattr(venue, f"_{asked}", cancelled_meanwhile)
    end = timedelta(days=1) if asked == "calendar_of" else timedelta(minutes=1)
    exchange.pass_at(placed + end)
    after = run(venue.query(ACCOUNT, "client-day1"))
    assert (after.state.value, after.filled_quantity) == ("CANCELED", 0)


@pytest.mark.req("V3-10.02")
def test_a_day_order_waits_while_nobody_can_say_when_its_day_ends(market: Market) -> None:
    placed = datetime(2026, 12, 22, 5, 0, tzinfo=UTC)
    exchange = Exchange(market, "XSIM", placed)
    exchange.rest("client-day1")
    market.set("80.00", "80.05")
    exchange.down = True
    assert exchange.pass_at(placed + timedelta(minutes=1)) == {}
    exchange.down = False
    exchange.calendar = "XNOW"  # a calendar nobody knows is no answer either
    assert exchange.pass_at(placed + timedelta(minutes=2)) == {}
    exchange.calendar = "XSIM"
    assert exchange.pass_at(placed + timedelta(minutes=3)) == {"client-day1": "FILLED"}


@pytest.mark.req("V3-10.02", "V3-10.05")
def test_a_day_order_that_comes_back_after_a_restart_ends_when_it_would_have(market: Market) -> None:  # fmt: skip
    before = Exchange(market, "XSIM", datetime(2026, 12, 22, 5, 0, tzinfo=UTC))
    before.rest("client-day1")
    after = Exchange(market, "XSIM", datetime(2026, 12, 23, 5, 0, tzinfo=UTC))
    after.venue.restore([run(before.venue.query(ACCOUNT, "client-day1"))])
    market.set("80.00", "80.05")
    assert after.pass_at(after.now) == {"client-day1": "EXPIRED"}


@pytest.mark.req("V3-10.02")
def test_a_stop_waits_for_its_price(venue: PaperVenue, market: Market) -> None:
    stop = run(venue.submit(order(type="STOP", side="SELL", stop_price="95.00")))
    assert stop.state.value == "WORKING"
    market.set("94.90", "95.00", last="94.95")
    done = run(venue.advance())[0]
    assert done.state.value == "FILLED" and done.fills[0].price.amount == Decimal("94.90")
    stop_limit = run(venue.submit(order("client-stl1", type="STOP_LIMIT", stop_price="96.00", limit_price="96.50")))  # fmt: skip
    assert stop_limit.state.value == "WORKING"
    market.set("96.10", "96.20", last="96.10")
    assert run(venue.advance())[0].fills[0].price.amount == Decimal("96.20")


@pytest.mark.req("V3-10.02")
def test_a_stale_or_missing_quote_fills_nothing(venue: PaperVenue, market: Market) -> None:
    market.set("99.95", "100.00", stale=True)
    assert run(venue.submit(order("client-stale"))).state.value == "REJECTED"
    limit = run(venue.submit(order("client-lim-1", type="LIMIT", limit_price="101.00")))
    assert limit.state.value == "WORKING" and not limit.fills
    market.quote = None
    assert run(venue.advance()) == []


@pytest.mark.req("V3-10.05")
def test_a_duplicate_submit_returns_the_same_order_and_no_new_fill(venue: PaperVenue) -> None:
    first = run(venue.submit(order()))
    again = run(venue.submit(order()))
    assert again.venue_order_id == first.venue_order_id
    assert [f.venue_execution_id for f in again.fills] == [f.venue_execution_id for f in first.fills]  # fmt: skip

    async def stream() -> list[models.Fill]:
        return [f async for f in venue.stream_fills(ACCOUNT)]

    assert len(run(stream())) == 1


@pytest.mark.req("V3-10.02")
def test_cancel_and_replace(venue: PaperVenue, market: Market) -> None:
    resting = run(venue.submit(order(type="LIMIT", limit_price="99.00", quantity="100")))
    changed = run(venue.replace(resting, models.OrderReplace.model_validate({"limit_price": "100.00", "quantity": "60"})))  # fmt: skip
    assert changed.state.value == "PARTIALLY_FILLED" and changed.filled_quantity == 40
    assert changed.remaining_quantity == 20
    with pytest.raises(ValueError):
        run(venue.replace(resting, models.OrderReplace.model_validate({"quantity": "40"})))
    canceled = run(venue.cancel(resting))
    assert canceled.state.value == "CANCELED" and canceled.filled_quantity == 40
    assert run(venue.cancel(resting)).state.value == "CANCELED"
    market.set("98.00", "98.05")
    assert run(venue.advance()) == []
    with pytest.raises(LookupError):
        run(venue.cancel(order("client-none")))


@pytest.mark.req("V3-10.06")
def test_a_timeout_can_hide_whether_the_order_was_taken(venue: PaperVenue) -> None:
    venue.fail_next_submit = "before"
    with pytest.raises(TimeoutError):
        run(venue.submit(order("client-lost")))
    assert run(venue.query(ACCOUNT, "client-lost")) is None
    venue.fail_next_submit = "after"
    with pytest.raises(TimeoutError):
        run(venue.submit(order("client-kept")))
    found = run(venue.query(ACCOUNT, "client-kept"))
    assert found is not None and found.state.value == "FILLED"


@pytest.mark.req("V3-10.05")
def test_open_orders_come_back_after_a_restart(venue: PaperVenue, market: Market) -> None:
    resting = run(venue.submit(order(type="LIMIT", limit_price="100.00", quantity="100")))
    assert resting.filled_quantity == 40
    fresh = PaperVenue(market, clock=lambda: NOW)
    fresh.restore([resting])
    after = run(fresh.advance())[0]
    assert after.filled_quantity == 80 and len(after.fills) == 2
    assert after.fills[1].venue_execution_id.endswith("-0002")


@pytest.mark.req("V3-10.02")
def test_live_mode_is_refused(venue: PaperVenue) -> None:
    live = order()
    live = live.model_copy(update={"mode": models.ExecutionMode.AUTONOMOUS})
    with pytest.raises(Exception):  # noqa: B017
        run(venue.submit(live))


@settings(max_examples=60, deadline=None)
@given(
    quantity=st.integers(min_value=1, max_value=400),
    size=st.integers(min_value=1, max_value=100),
    side=st.sampled_from(["BUY", "SELL"]),
    kind=st.sampled_from(["MARKET", "LIMIT"]),
)
@pytest.mark.req("V3-10.02")
def test_fills_never_exceed_the_order_and_replay_exactly(quantity: int, size: int, side: str, kind: str) -> None:  # fmt: skip
    def play() -> models.Order:
        market = Market()
        market.set("99.95", "100.00", size=str(size))
        v = PaperVenue(market, clock=lambda: NOW)
        extra = {"limit_price": "100.00" if side == "BUY" else "99.95"} if kind == "LIMIT" else {}
        result = run(v.submit(order(side=side, type=kind, quantity=str(quantity), **extra)))
        for _ in range(3):
            run(v.advance())
        return run(v.query(ACCOUNT, "client-0001")) or result

    one, two = play(), play()
    filled = sum((f.quantity for f in one.fills), Decimal(0))
    assert filled == one.filled_quantity <= quantity
    assert one.filled_quantity + one.remaining_quantity <= quantity
    assert all(f.quantity > 0 and f.price.amount > 0 for f in one.fills)
    assert [(f.venue_execution_id, f.quantity, f.price) for f in one.fills] == [
        (f.venue_execution_id, f.quantity, f.price) for f in two.fills
    ]
    for fill in one.fills:
        assert fill.fees == estimate_fees(fill.quantity * fill.price.amount, "INR")


# -- futures and options ------------------------------------------------------------------

EXPIRY = NOW + timedelta(hours=6)


class Terms:
    """Stands in for the instrument list."""

    def __init__(self, terms: ContractTerms | None) -> None:
        self.terms, self.down, self.calls = terms, False, 0

    async def __call__(self, tenant_id: str, instrument_id: str) -> ContractTerms | None:
        assert tenant_id == TENANT and instrument_id == INSTRUMENT
        self.calls += 1
        if self.down:
            raise ConnectionError("instrument list out of reach")
        return self.terms


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


FUTURE = ContractTerms("FUTURE", Decimal(1), EXPIRY, "INR")
OPTION = ContractTerms("OPTION", Decimal(1), EXPIRY, "INR")


def contract_venue(market: Market, terms: ContractTerms | None) -> tuple[PaperVenue, Terms, Clock]:
    source, clock = Terms(terms), Clock()
    return PaperVenue(market, clock=clock, terms=source), source, clock


@pytest.mark.req("V3-10.02", "V3-02.03", "V3-02.04")
def test_a_future_is_charged_on_its_contract_value_by_the_contract_schedule(market: Market) -> None:
    """500 units at 310 is 155,000: brokerage 20, exchange 2.84, SEBI 0.16, GST 4.14 and
    stamp duty 3.10 on the buy; 77.50 of transaction tax on the sell instead of stamp duty."""
    market.set("309.95", "310.00", size="500")
    venue, _, _ = contract_venue(market, FUTURE)
    bought = run(venue.submit(order("client-fut1", quantity="500")))
    assert bought.state.value == "FILLED" and bought.simulated
    fees = bought.fills[0].fees
    assert fees.fee_schedule_version == CONTRACT_FEE_SCHEDULE == venue.manifest.extra["contract_fee_schedule"]  # fmt: skip
    assert (fees.brokerage, fees.exchange_fees, fees.regulatory_fees) == (Decimal("20.00"), Decimal("2.84"), Decimal("0.16"))  # fmt: skip
    assert (fees.taxes, fees.stamp_duty, fees.total) == (Decimal("4.14"), Decimal("3.10"), Decimal("30.24"))  # fmt: skip
    market.set("310.00", "310.05", size="500")
    sold = run(venue.submit(order("client-fut2", side="SELL", quantity="500")))
    assert sold.fills[0].fees.taxes == Decimal("81.64") and sold.fills[0].fees.stamp_duty == 0


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_the_contract_multiplier_is_part_of_the_value_charged(market: Market) -> None:
    market.set("21999", "22000", size="2")
    venue, _, _ = contract_venue(market, ContractTerms("FUTURE", Decimal(50), EXPIRY, "INR"))
    done = run(venue.submit(order(quantity="2")))
    # 2 x 22,000 x 50 = 2,200,000: stamp duty of 0.002% is 44.
    assert done.fills[0].fees.stamp_duty == Decimal("44.00")


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_an_order_filled_in_parts_pays_its_brokerage_once(market: Market) -> None:
    """A limit order for 1,500 option units fills 500 at a time. The flat 20 is charged
    on the first fill and not again."""
    market.set("4.15", "4.20", size="500")
    venue, _, _ = contract_venue(market, OPTION)
    resting = run(venue.submit(order(type="LIMIT", limit_price="4.20", quantity="1500", time_in_force="GTC")))  # fmt: skip
    assert resting.state.value == "PARTIALLY_FILLED"
    run(venue.advance())
    done = run(venue.advance())[0]
    assert done.state.value == "FILLED"
    assert [f.fees.brokerage for f in done.fills] == [Decimal("20.00"), Decimal("0.00"), Decimal("0.00")]  # fmt: skip
    assert sum(f.fees.brokerage or 0 for f in done.fills) == Decimal("20.00")


@pytest.mark.req("V3-10.02")
def test_an_order_in_a_contract_that_has_ended_is_rejected(market: Market) -> None:
    venue, _, clock = contract_venue(market, FUTURE)
    clock.now = EXPIRY
    late = run(venue.submit(order()))
    assert late.state.value == "REJECTED" and late.fills == [] and late.filled_quantity == 0


@pytest.mark.req("V3-10.02")
def test_an_order_still_open_when_its_contract_ends_is_expired(market: Market) -> None:
    """The order manager hears of it from ``advance`` like any other change, and releases
    what it had set aside for the order."""
    market.set("99.95", "100.00")
    venue, _, clock = contract_venue(market, OPTION)
    resting = run(venue.submit(order(type="LIMIT", limit_price="90", time_in_force="GTC")))
    assert resting.state.value == "WORKING" and run(venue.advance()) == []
    clock.now = EXPIRY
    market.set("80", "85")  # the price now crosses, but the contract is over
    (ended,) = run(venue.advance())
    assert ended.state.value == "EXPIRED" and ended.fills == [] and ended.remaining_quantity == 0
    assert run(venue.advance()) == []


@pytest.mark.req("V3-10.02")
def test_nothing_fills_so_late_that_the_fill_would_be_timed_after_the_end(market: Market) -> None:
    """A fill is timed 120 ms after the match. One matched inside the last 120 ms would
    carry a time at or after the end, which no book could take."""
    venue, _, clock = contract_venue(market, FUTURE)
    clock.now = EXPIRY - timedelta(milliseconds=121)
    in_time = run(venue.submit(order("client-in-time")))
    assert in_time.state.value == "FILLED" and in_time.fills[0].executed_at < EXPIRY
    clock.now = EXPIRY - timedelta(milliseconds=120)
    assert run(venue.submit(order("client-too-late"))).state.value == "REJECTED"


@pytest.mark.req("V3-10.02", "V3-11.09")
def test_without_terms_nothing_is_guessed(market: Market) -> None:
    venue, source, _ = contract_venue(market, FUTURE)
    source.down = True
    assert run(venue.submit(order("client-down"))).state.value == "REJECTED"
    source.down, source.terms = False, None
    assert run(venue.submit(order("client-unknown"))).state.value == "REJECTED"
    source.terms = ContractTerms("OPTION", Decimal(1), None, "INR")
    assert run(venue.submit(order("client-no-end"))).state.value == "REJECTED"


@pytest.mark.req("V3-10.02")
def test_a_share_fills_as_before_when_the_venue_knows_terms(market: Market) -> None:
    venue, _, clock = contract_venue(market, ContractTerms("EQUITY"))
    clock.now = EXPIRY + timedelta(days=30)
    done = run(venue.submit(order()))
    assert done.state.value == "FILLED" and done.fills[0].fees.fee_schedule_version == FEE_SCHEDULE
    assert done.fills[0].fees.total == Decimal("0.33")


@pytest.mark.req("V3-10.02")
def test_an_order_taken_back_after_a_restart_reads_its_terms_again(market: Market) -> None:
    market.set("99.95", "100.00")
    venue, _, _ = contract_venue(market, OPTION)
    resting = run(venue.submit(order(type="LIMIT", limit_price="90", time_in_force="GTC")))
    fresh, source, clock = contract_venue(market, OPTION)
    fresh.restore([resting])
    source.down = True
    market.set("80", "85")
    assert run(fresh.advance()) == [], "while the terms cannot be read the order waits"
    source.down = False
    clock.now = EXPIRY
    assert run(fresh.advance())[0].state.value == "EXPIRED"


@pytest.mark.req("V3-02.03", "V3-02.04")
def test_contract_charges_are_never_negative_and_add_up() -> None:
    for kind in ("FUTURE", "OPTION"):
        for side in ("BUY", "SELL"):
            fees = estimate_contract_fees(
                kind, side, Decimal("2100"), "INR", order_value_before=Decimal("500")
            )
            parts = [
                fees.brokerage,
                fees.exchange_fees,
                fees.taxes,
                fees.stamp_duty,
                fees.regulatory_fees,
            ]
            assert all(p is not None and p >= 0 for p in parts)
            assert fees.total == sum(p for p in parts if p is not None)


@pytest.mark.req("V3-10.02", "V3-02.03", "V3-02.04")
def test_a_contract_quoted_in_another_currency_is_not_taken(market: Market) -> None:
    """The contract charges are set in INR. A contract quoted in anything else, or in
    nothing stated, is refused when it arrives: no fill, so no charge under a wrong label."""
    market.set("309.95", "310.00", size="500")
    for currency in ("USD", None):
        venue, _, _ = contract_venue(market, ContractTerms("FUTURE", Decimal(1), EXPIRY, currency))
        refused = run(venue.submit(order(f"client-cur{currency}", quantity="500")))
        assert refused.state.value == "REJECTED" and not refused.fills
    with pytest.raises(ValueError, match="INR"):
        estimate_contract_fees("FUTURE", "BUY", Decimal("155000"), "USD")


@pytest.mark.req("V3-10.02")
def test_a_day_order_in_a_contract_ends_with_its_day_while_the_terms_cannot_be_read(
    market: Market,
) -> None:
    """An order taken back after a restart has no terms until they are read again. While
    they cannot be read it does not trade, and a DAY order still ends with its day."""
    market.set("309.95", "310.00", size="500")
    venue, source, clock = contract_venue(market, FUTURE)
    resting = run(venue.submit(order("client-day1", quantity="500", type="LIMIT", limit_price="300", time_in_force="DAY")))  # fmt: skip
    assert resting.state.value == "WORKING"
    venue = PaperVenue(market, clock=clock, terms=source)  # a new process
    venue.restore([resting])
    source.down = True
    market.set("299.95", "300.00", size="500")
    assert run(venue.advance()) == []  # it would cross now, and waits for its terms
    clock.now = NOW + timedelta(days=1)
    (ended,) = run(venue.advance())
    assert ended.state.value == "EXPIRED" and not ended.fills
