"""The pure parts of the bot runtime: the schedule and the bot's own book."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_oms.bots import schedule
from aadhi_oms.bots.book import Book, Working
from aadhi_oms.bots.ports import HttpPrices, HttpSignals
from aadhi_oms.orders.ports import Refused, Unavailable
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.at("AT-05")]

IST = {"timezone": "Asia/Kolkata"}
# Wednesday 23 December 2026, 10:00 in India.
OPEN = datetime(2026, 12, 23, 4, 30, tzinfo=UTC)


def test_an_always_on_bot_looks_every_few_seconds_and_an_interval_bot_at_its_interval() -> None:
    assert schedule.next_run({"kind": "CONTINUOUS"}, OPEN) == OPEN + schedule.POLL
    assert schedule.next_run({"kind": "INTERVAL", "interval_seconds": 300}, OPEN) == OPEN + timedelta(minutes=5)  # fmt: skip
    assert schedule.is_open({"kind": "CONTINUOUS"}, OPEN + timedelta(hours=12))


def test_a_market_hours_bot_acts_only_in_the_session_and_wakes_at_the_next_open() -> None:
    hours = {"kind": "MARKET_HOURS"} | IST
    assert schedule.is_open(hours, OPEN)
    close = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)  # 15:30 in India
    assert not schedule.is_open(hours, close)
    assert schedule.is_open(hours, close - timedelta(seconds=1))
    # After Wednesday's close: Thursday 09:15 in India.
    assert schedule.next_run(hours, close) == datetime(2026, 12, 24, 3, 45, tzinfo=UTC)
    # After Friday's close: Monday.
    friday = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert schedule.next_run(hours, friday) == datetime(2026, 12, 28, 3, 45, tzinfo=UTC)
    saturday = datetime(2026, 12, 26, 5, 0, tzinfo=UTC)
    assert not schedule.is_open(hours, saturday)
    assert schedule.next_run(hours, OPEN) == OPEN + schedule.POLL


def test_a_cron_bot_wakes_at_its_next_minute_in_its_own_time_zone() -> None:
    daily = {"kind": "CRON", "cron": "30 9 * * 1-5"} | IST
    assert schedule.next_run(daily, OPEN) == datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
    friday_evening = datetime(2026, 12, 25, 14, 0, tzinfo=UTC)
    assert schedule.next_run(daily, friday_evening) == datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
    # Switched on by a person, it waits for its next time; the others start at once.
    assert schedule.first_run(daily, OPEN) == schedule.next_run(daily, OPEN)
    assert schedule.first_run({"kind": "INTERVAL", "interval_seconds": 300}, OPEN) == OPEN
    quarter = {"kind": "CRON", "cron": "*/15 * * * *", "timezone": "UTC"}
    assert schedule.next_run(quarter, OPEN + timedelta(minutes=1)) == OPEN + timedelta(minutes=15)
    assert schedule.next_run(quarter, OPEN) == OPEN + timedelta(minutes=15)  # strictly later


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "INTERVAL"},
        {"kind": "INTERVAL", "interval_seconds": 1},
        {"kind": "CRON"},
        {"kind": "CRON", "cron": "* * * *"},
        {"kind": "CRON", "cron": "60 * * * *"},
        {"kind": "CRON", "cron": "a * * * *"},
        {"kind": "CRON", "cron": "5-1 * * * *"},
        {"kind": "CRON", "cron": "*/0 * * * *"},
        {"kind": "CRON", "cron": "0 0 31 2 *"},
        {"kind": "CONTINUOUS", "timezone": "Nowhere/None"},
        {"kind": "SOMETIMES"},
    ],
)
def test_a_schedule_that_cannot_be_followed_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(schedule.ScheduleError):
        schedule.check(bad)
        schedule.next_run(bad, OPEN)  # a date that never comes is found here


def order(side: str, quantity: str = "1000", reserve: str = "0") -> Working:
    return Working("ord", "", "ins", side, "MARKET", None, Decimal(quantity), Decimal(reserve))


def test_the_book_counts_costs_into_what_was_paid_and_takes_them_off_what_was_earned() -> None:
    book = Book(cash=Decimal(10000))
    assert book.apply_fill(order("BUY"), Decimal(10), Decimal(100), Decimal(2)) is None
    assert book.cash == Decimal(8998) and book.holdings["ins"].average_cost == Decimal("100.2")
    book.apply_fill(order("BUY"), Decimal(10), Decimal(110), Decimal(2))
    assert book.holdings["ins"].average_cost == Decimal("105.2")
    result = book.apply_fill(order("SELL"), Decimal(5), Decimal(120), Decimal(1))
    assert result == 5 * Decimal(120) - 1 - 5 * Decimal("105.2") == Decimal(73)
    assert book.realised == Decimal(73) and book.fees == Decimal(5)
    assert book.holdings["ins"].quantity == Decimal(15)
    last = book.apply_fill(order("SELL"), Decimal(15), Decimal(100), Decimal(3))
    assert last == 1500 - 3 - 15 * Decimal("105.2")
    assert "ins" not in book.holdings
    # Everything is back in cash: what the bot started with plus its result.
    assert book.cash == Decimal(10000) + book.realised


def test_cash_and_units_already_promised_to_resting_orders_are_not_offered_twice() -> None:
    book = Book(cash=Decimal(10000))
    book.apply_fill(order("BUY"), Decimal(40), Decimal(100), Decimal(0))
    book.working["a"] = Working("a", "grid:buy:1", "ins", "BUY", "LIMIT", Decimal(95), Decimal(20), Decimal(95))  # fmt: skip
    book.working["b"] = Working("b", "grid:sell:2", "ins", "SELL", "LIMIT", Decimal(105), Decimal(30), Decimal(0))  # fmt: skip
    assert book.available_cash() == Decimal(6000) - 20 * 95
    assert book.available_cash(without_tag="grid:buy:1") == Decimal(6000)
    assert book.sellable("ins") == Decimal(10)
    assert book.sellable("ins", without_tag="grid:sell:2") == Decimal(40)
    assert book.sellable("other") == 0
    assert {o.tag for o in book.open_orders()} == {"grid:buy:1", "grid:sell:2"}


amounts = st.decimals(min_value=Decimal("0.01"), max_value=Decimal(100000), places=2)
prices = st.decimals(min_value=Decimal("0.05"), max_value=Decimal(50000), places=2)
trades = st.lists(st.tuples(st.booleans(), amounts, prices, st.decimals(min_value=0, max_value=500, places=2)), max_size=30)  # fmt: skip


@given(trades)
def test_the_book_always_adds_up(steps: list[tuple[bool, Decimal, Decimal, Decimal]]) -> None:
    """Whatever is bought and sold, in any order and at any price: cash plus what the
    holdings cost equals the starting cash plus the realised result, to the last digit that
    exact division allows, and a round trip through storage changes nothing."""
    start = Decimal(10**9)
    book = Book(cash=start)
    for buy, quantity, price, fee in steps:
        if buy:
            book.apply_fill(order("BUY"), quantity, price, fee)
        elif "ins" in book.holdings:
            book.apply_fill(order("SELL"), min(quantity, book.holdings["ins"].quantity), price, fee)
        cost = sum((h.cost for h in book.holdings.values()), Decimal(0))
        assert abs(book.cash + cost - start - book.realised) < Decimal("1e-15")
        assert all(h.quantity > 0 and h.cost >= -Decimal("1e-15") for h in book.holdings.values())
        again = Book.from_json(book.to_json())
        assert again == book


class _Tokens:
    async def token_for(self, tenant_id: str) -> str:
        return "service-token"


@pytest.mark.req("V3-09.16")
async def test_the_signal_call_tells_no_tested_forecast_apart_from_a_failure() -> None:
    answer: dict[str, Any] = {}
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(answer["status"], json=answer["body"])

    port = HttpSignals("http://research", _Tokens(), transport=httpx.MockTransport(respond))
    tenant, signal = new_id("tenant"), {"side": "BUY"}

    answer.update(status=201, body={"duplicate": False})
    assert await port.submit(tenant, signal, "bot-key-signal") is True
    sent = seen[-1]
    assert (sent.method, sent.url.path) == ("POST", "/internal/v1/signals")
    assert sent.headers["Idempotency-Key"] == "bot-key-signal"
    assert sent.headers["Authorization"] == "Bearer service-token"

    answer.update(status=422, body={"code": "VALIDATION_FAILED", "reason_codes": ["NO_TESTED_FORECAST"]})  # fmt: skip
    assert await port.submit(tenant, signal, "bot-key-signal") is False
    answer.update(status=422, body={"code": "NO_TESTED_FORECAST"})
    assert await port.submit(tenant, signal, "bot-key-signal") is False

    answer.update(status=422, body={"code": "VALIDATION_FAILED"})
    with pytest.raises(Refused):
        await port.submit(tenant, signal, "bot-key-signal")
    answer.update(status=503, body={})
    with pytest.raises(Unavailable):
        await port.submit(tenant, signal, "bot-key-signal")


@pytest.mark.req("V3-04.12")
async def test_the_price_call_asks_for_split_adjusted_history_and_refuses_an_unclear_answer() -> None:  # fmt: skip
    pages: list[dict[str, Any]] = []
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=pages[len(seen) - 1])

    def page(following: str | None, **extra: Any) -> dict[str, Any]:
        candle = {"start": "2026-12-01T09:15:00Z", "open": "100", "high": "101", "low": "99", "close": "100", "volume": "10"}  # fmt: skip
        return {"instrument_id": new_id("instrument"), "interval": "1m", "data_source": "SYNTHETIC",
                "items": [candle], "next_cursor": following} | extra  # fmt: skip

    def basis(mark: str) -> dict[str, Any]:
        return {"corporate_action_ids": [], "hash": mark * 64}

    port = HttpPrices("http://data", _Tokens(), transport=httpx.MockTransport(respond))
    tenant, start = new_id("tenant"), datetime(2026, 12, 1, tzinfo=UTC)
    ask = (tenant, new_id("instrument"), "1m", start, start + timedelta(days=1))

    pages[:] = [page("2", adjustment="SPLITS", adjusted_as_of=basis("a")), page(None, adjustment="SPLITS", adjusted_as_of=basis("a"))]  # fmt: skip
    candles, said = await port.adjusted_candles(*ask)
    assert len(candles) == 2 and said == "a" * 64
    assert [r.url.params.get("adjustment") for r in seen] == ["SPLITS", "SPLITS"]

    for unclear in (
        [page(None)],  # a data service from before the change
        [page(None, adjustment="NONE", adjusted_as_of=None)],
        [page(None, adjustment="SPLITS", adjusted_as_of=None)],
        # the corporate actions changed between two pages
        [page("2", adjustment="SPLITS", adjusted_as_of=basis("a")), page(None, adjustment="SPLITS", adjusted_as_of=basis("b"))],
    ):  # fmt: skip
        seen.clear()
        pages[:] = unclear
        with pytest.raises(Unavailable):
            await port.adjusted_candles(*ask)

    # Prices as they traded are asked for as before.
    seen.clear()
    pages[:] = [page(None, adjustment="NONE", adjusted_as_of=None)]
    assert len(await port.candles(*ask)) == 1 and "adjustment" not in seen[0].url.params
