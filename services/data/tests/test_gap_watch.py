"""The watch on real price gaps: costs in full, a pick is judged on later days only, no order,
and nobody without the permission sees it (ADR 0095). No test uses the network."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_data import gap_watch
from aadhi_data.gap_watch import GapWatch, MemoryWatchStore, PostgresWatchStore, Seen, look, seen
from aadhi_data.main import create_app
from aadhi_sdk.db import Database
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-22.06"), pytest.mark.at("AT-03")]
D = Decimal
START = datetime(2026, 12, 31, 6, tzinfo=UTC)
PATH = "/v1/markets/price-gap-watch"


def book(**prices: tuple[str, str]) -> dict[str, tuple[Decimal, Decimal]]:
    return {market: (D(bid), D(ask)) for market, (bid, ask) in prices.items()}


FLAT = book(SOLINR=("9900", "9910"), SOLUSDT=("100", "100.1"), USDTINR=("98.9", "99"))
WIDE = book(SOLINR=("10500", "10510"), SOLUSDT=("100", "100.1"), USDTINR=("98.9", "99"))
WAY = "SOL:COINDCX:USDT:COINDCX:INR"


def test_a_way_through_usdt_pays_three_fees_and_two_taxes() -> None:
    found = {s.way: s for s in seen({"COINDCX": WIDE})}
    assert set(found) == {WAY, "SOL:COINDCX:INR:COINDCX:USDT"}
    gap = D(10500) / (D("100.1") * 99)
    kept = (1 - D("0.0059") - D("0.0005")) ** 3 * D("0.99") ** 2
    assert found[WAY].gap == ((gap - 1) * 100).quantize(D("0.0001"))
    assert found[WAY].net == ((gap * kept - 1) * 100).quantize(D("0.0001"))


def test_between_two_exchanges_a_way_in_rupees_pays_two_fees_and_one_tax() -> None:
    found = seen({"A": book(BTCINR=("99", "100")), "B": book(BTCINR=("105", "106"))})
    assert [s.way for s in found] == ["BTC:A:INR:B:INR", "BTC:B:INR:A:INR"]
    assert found[0].gap == 5
    assert found[0].net == ((D("1.05") * (1 - D("0.0064")) ** 2 * D("0.99") - 1) * 100).quantize(D("0.0001"))  # fmt: skip


def test_a_gap_too_wide_to_be_true_is_neither_shown_nor_picked() -> None:
    found = seen({"A": book(XINR=("99", "100")), "B": book(XINR=("150", "151"))})
    state = look(look({}, found, START), found, START + timedelta(minutes=1))
    assert [s["way"] for s in state["now"]] == ["X:B:INR:A:INR"] and state["picks"] == []
    assert state["days"][0]["ways"] == 1 and state["days"][0]["left"] == 0


PRICE = st.decimals("0.0001", "100000", places=6)


@given(PRICE, PRICE, PRICE)
def test_with_one_price_for_everything_every_way_loses(a: Decimal, b: Decimal, step: Decimal) -> None:  # fmt: skip
    """No gap, no gain: when both prices of a coin agree, costs alone decide."""
    spread = 1 + step / 100000
    prices = {
        "XUSDT": (a, a * spread), "USDTINR": (b, b * spread), "XINR": (a * b, a * b * spread * spread),
    }  # fmt: skip
    assert all(s.net < 0 and s.gap <= 0 for s in seen({"COINDCX": prices}))


def test_the_bar_rises_with_the_number_of_ways() -> None:
    assert gap_watch.asked(2) == D("0.1")
    bars = [gap_watch.asked(n) for n in (2, 4, 64, 640, 1892)]
    assert bars == sorted(set(bars)) and bars[-1] == D("0.6")


class Memory:
    """The pure rule, look by look, with one way of interest."""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {}
        self.now = START

    def look(self, net: str | None, minutes: int = 1) -> dict[str, Any]:
        self.now += timedelta(minutes=minutes)
        found = [] if net is None else [Seen(WAY, D(net) + 3, D(net))]
        self.state = look(self.state, found, self.now)
        return self.state

    def try_on(self, day: int, hours: int, after: str | None) -> None:
        """From 06:00 UTC on, it shows enough once an hour and the next look brings ``after``."""
        for hour in range(hours):
            self.now = START + timedelta(days=day, hours=hour)
            self.look("2")
            self.look(after)

    @property
    def pick(self) -> dict[str, Any]:
        [one] = self.state["picks"]
        return dict(one)


def test_a_way_is_picked_only_after_two_looks_in_a_row() -> None:
    memory = Memory()
    memory.look("2")
    memory.look("-1")
    memory.look("2")
    assert memory.look("2", minutes=10)["picks"] == []  # not in a row: too far apart
    memory.look("2")
    assert memory.pick["net"] == "2"
    assert gap_watch._verdict(memory.pick) == "TOO_EARLY"


def test_the_day_it_was_picked_never_counts() -> None:
    memory = Memory()
    for _ in range(600):
        memory.look("5")
    assert (memory.pick["days"], memory.pick["tries"]) == (0, 0)


@pytest.mark.parametrize(("after", "verdict"), [("-1", "DID_NOT_HOLD_UP"), (None, "DID_NOT_HOLD_UP"), ("0.3", "HELD_UP_SO_FAR")])  # fmt: skip
def test_a_pick_is_judged_by_the_look_after_each_try_on_later_days(after: str | None, verdict: str) -> None:  # fmt: skip
    memory = Memory()
    memory.look("2")
    memory.look("2")
    for day in (1, 2):
        memory.try_on(day, 5, after)
    assert memory.pick["tries"] == 10
    assert gap_watch._verdict(memory.pick) == "TOO_EARLY"  # ten tries, but two days
    memory.try_on(3, 1, after)
    assert gap_watch._verdict(memory.pick) == verdict


def test_a_gap_that_stays_for_an_hour_is_one_try_and_a_missed_look_is_none() -> None:
    memory = Memory()
    memory.look("2")
    memory.look("2")
    memory.now = START + timedelta(days=1)
    for _ in range(50):
        memory.look("2")
    assert memory.pick["tries"] == 1
    memory.look("2", minutes=30)  # a new try begins
    memory.look("-9", minutes=30)  # and the next look came far too late to judge it
    assert memory.pick["tries"] == 1


def test_a_price_too_wide_to_be_true_during_a_try_is_no_try() -> None:
    memory = Memory()
    memory.look("2")
    memory.look("2")
    memory.now = START + timedelta(days=1)
    memory.look("2")
    memory.look("9")  # the gap is then 12%
    assert (memory.pick["tries"], memory.pick["sum"]) == (0, "0")
    memory.now += timedelta(hours=1)
    memory.look("2")
    memory.look(None)  # the market is really gone
    assert (memory.pick["tries"], memory.pick["sum"]) == (1, "-100")


def test_a_pick_seen_only_now_and_then_is_let_go() -> None:
    memory = Memory()
    memory.look("2")
    memory.look("2")
    for day in range(1, 15):
        assert gap_watch._verdict(memory.pick) in {"TOO_EARLY", "NOT_SEEN_AGAIN"}
        memory.try_on(day, 1 if day % 3 == 1 else 0, "1")
        if day % 3 != 1:
            memory.now = START + timedelta(days=day)
            memory.look("-3")
    assert memory.pick["tries"] == 5 and gap_watch._verdict(memory.pick) == "SEEN_TOO_RARELY"


def test_a_finished_pick_makes_room_and_is_still_counted() -> None:
    crowd = [Seen(f"C{i}:COINDCX:USDT:COINDCX:INR", D(5), D(2)) for i in range(60)]
    late = [Seen(WAY, D(8), D(5))]
    state: dict[str, Any] = {}
    for minute in range(2):
        state = look(state, crowd, START + timedelta(minutes=minute))
    assert len(state["picks"]) == 50 and state["full"]
    for minute in range(2):  # nobody is finished yet, so there is no room
        state = look(state, late, START + timedelta(days=1, minutes=minute))
    assert state["full"] and WAY not in {p["way"] for p in state["picks"]}
    state = look(state, [], START + timedelta(days=2))
    assert not state["full"]
    for minute in range(2):
        state = look(state, late, START + timedelta(days=3, minutes=minute))
    assert state["picks"][0]["way"] == WAY and len(state["picks"]) == 50
    assert state["gone"] == {"NOT_SEEN_AGAIN": 1} and not state["full"]


def test_a_pick_that_never_shows_again_is_said_to_be_gone() -> None:
    memory = Memory()
    memory.look("2")
    memory.look("2")
    for day in (1, 2, 3):
        memory.now = START + timedelta(days=day)
        memory.look("-3")
    assert gap_watch._verdict(memory.pick) == "NOT_SEEN_AGAIN"


def test_the_memory_stays_small() -> None:
    memory = Memory()
    found = [Seen(f"C{i}:COINDCX:USDT:COINDCX:INR", D(9), D(5)) for i in range(200)]
    for day in range(40):
        for minute in range(2):
            now = START + timedelta(days=day, minutes=minute)
            memory.state = look(memory.state, found, now)
    assert len(memory.state["days"]) == 30 and len(memory.state["picks"]) == 50


class Prices:
    def __init__(self, prices: dict[str, tuple[Decimal, Decimal]]) -> None:
        self.prices = prices
        self.error: Exception | None = None

    async def best_prices(self) -> dict[str, tuple[Decimal, Decimal]]:
        if self.error is not None:
            raise self.error
        return self.prices


@pytest.fixture(params=["memory", "postgres"])
def store(request: pytest.FixtureRequest) -> Any:
    if request.param == "memory":
        return MemoryWatchStore
    created = request.getfixturevalue("database")
    return lambda: PostgresWatchStore(Database(created.service_dsn("data"), service="data"))


async def test_two_processes_make_one_look_and_a_failed_answer_makes_none(store: Any, clock: Any) -> None:  # fmt: skip
    kept, prices = store(), Prices(WIDE)
    before = (await kept.read()).get("looks", 0)
    watches = [GapWatch({"COINDCX": prices}, kept, clock=clock) for _ in range(2)]
    assert sorted(await asyncio.gather(*(w.run_once() for w in watches))) == [False, True]
    clock.advance(seconds=60)
    prices.error = RuntimeError("down")
    assert not await watches[0].run_once()
    prices.error, prices.prices = None, {}
    assert not await watches[0].run_once()
    prices.prices = WIDE
    assert await watches[0].run_once()
    state = await kept.read()
    assert state["looks"] == before + 2 and state["now"][0]["way"] == WAY


def test_only_a_workspace_with_the_permission_is_shown_it(clock: Any, verifier: Any, trader: Any, tester: Any) -> None:  # fmt: skip
    watch = GapWatch({"COINDCX": Prices(WIDE)}, MemoryWatchStore(), clock=clock)
    client = TestClient(create_app(token_verifier=verifier, clock=clock, gap_watch=watch))
    for _ in range(2):
        assert asyncio.run(watch.run_once())
        clock.advance(seconds=60)
    hidden = client.get(PATH, headers=trader).json()
    assert not hidden["available"] and hidden["best_now"] == hidden["days"] == hidden["picks"] == []
    assert hidden["looks"] == 0 and hidden.get("sharing_notice") is None
    shown = models.PriceGapWatch.model_validate(client.get(PATH, headers=tester).json())
    assert shown.available and shown.watch_only and shown.looks == 2
    assert "CoinDCX" in (shown.sharing_notice or "") and "Nothing was traded" in shown.statement
    [pick] = shown.picks
    assert pick.way.coin == "SOL" and pick.verdict.value == "TOO_EARLY"
    best = shown.best_now[0]
    assert best.gap_pct - best.costs_pct == best.net_pct
    assert client.get(PATH).status_code == 401


def test_it_is_off_unless_switched_on(clock: Any, verifier: Any, tester: Any) -> None:
    client = TestClient(create_app(token_verifier=verifier, clock=clock))
    assert client.get(PATH, headers=tester).json()["available"] is False
