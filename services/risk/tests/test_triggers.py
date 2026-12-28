"""Losses in a row and prices that jump: both stop new exposure by themselves, both end by
themselves, and neither ever holds back an order that only reduces a position."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_risk import engine, monitor
from aadhi_risk.ports import HttpMarketView, Unavailable
from aadhi_risk.testing import FakeMarket
from aadhi_risk.triggers import PAUSE, Day, Streak, movement_ratio, streak_of
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

from .conftest import World, failed
from .test_engine import NOW, inputs, intent
from .test_engine import failed as refused
from .test_monitor import reached, told, working
from .test_status import status

D = Decimal
pytestmark = [pytest.mark.req("V3-11.07"), pytest.mark.at("AT-06")]


def calm(count: int = 21, close: str = "100") -> list[Day]:
    """Days that each move 2 percent and end where they began."""
    price = D(close)
    return [Day(high=price * D("1.01"), low=price * D("0.99"), close=price) for _ in range(count)]


# The rules ----------------------------------------------------------------------------------


def test_a_run_counts_back_to_the_last_trade_that_did_not_lose() -> None:
    def trades(*results: str) -> list[tuple[Decimal, datetime]]:
        return [(D(r), NOW - timedelta(hours=i)) for i, r in enumerate(results)]

    assert streak_of([]) == Streak()
    assert streak_of(trades("-1", "-2", "0", "-3")) == Streak(2, NOW)
    assert streak_of(trades("5", "-2")).losses == 0


@given(limit=st.integers(1, 20), losses=st.integers(0, 25), hours=st.integers(0, 72))
def test_a_run_pauses_exactly_from_its_limit_and_for_a_day(limit: int, losses: int, hours: int) -> None:  # fmt: skip
    run = Streak(losses, NOW - timedelta(hours=hours)) if losses else Streak()
    assert run.pauses(limit, NOW) == (losses >= limit and hours < 24)
    # A stricter limit never lets through what a looser one refuses.
    assert not run.pauses(limit + 1, NOW) or run.pauses(limit, NOW)


def test_the_movement_is_measured_against_a_usual_day() -> None:
    assert movement_ratio(calm(), D("100")) == D("1.0000")
    assert movement_ratio(calm(), D("108")) == movement_ratio(calm(), D("92")) == D("4.0000")
    # A wild finished day counts until the next one is finished, also when the price is quiet.
    wild = [*calm(), Day(high=D("104"), low=D("92"), close=D("100"))]
    assert movement_ratio(wild, D("100")) == D("6.0000")
    # One wild day among the twenty does not change what is usual.
    assert movement_ratio([*wild, *calm(2)], D("100")) == D("1.0000")
    # A gap from the close before belongs to the day.
    gap = [*calm(), Day(high=D("110"), low=D("109"), close=D("110"))]
    assert movement_ratio(gap, D("110")) == D("5.0000")


@pytest.mark.parametrize(
    ("days", "mark"),
    [
        (calm(11), "150"),
        ([], "100"),
        (calm(), "0"),
        ([Day(D(1), D(1), D(1))] * 21, "1"),
        ([*calm(), Day(D(1), D(0), D(1))], "1"),
    ],
)
def test_what_is_not_known_to_be_usual_is_not_judged(days: list[Day], mark: str) -> None:
    assert movement_ratio(days, D(mark)) is None


@given(moves=st.lists(st.integers(1, 500), min_size=12, max_size=40), jump=st.integers(0, 5000))
def test_a_larger_move_is_never_a_smaller_ratio(moves: list[int], jump: int) -> None:
    days = [Day(high=D(10_000 + m), low=D(10_000), close=D(10_000)) for m in moves]
    near, far = (movement_ratio(days, D(10_000 + j)) for j in (jump, jump + 1))
    assert near is not None and far is not None and near <= far


# The decision -------------------------------------------------------------------------------


def test_the_engine_refuses_new_exposure_and_never_the_way_out() -> None:
    held = {intent().instrument_id: engine.Exposure(position=D("5000"))}
    cases: list[tuple[dict[str, Any], str]] = [
        ({"streak": Streak(3, NOW - timedelta(hours=23))}, "max_losing_streak"),
        ({"days": calm(close="92")}, "max_volatility_ratio"),
        ({"days": None}, "max_volatility_ratio"),
    ]
    for facts, check in cases:
        assert refused(engine.evaluate(inputs(**facts))) == {check}
        out = inputs(intent(side="SELL"), exposures=held, held=D("50"), **facts)
        assert engine.evaluate(out).approved, check
    unanswered = engine.evaluate(inputs(days=None))
    assert [r.value for r in unanswered.reason_codes] == ["INCOMPLETE_EVIDENCE"]
    assert engine.evaluate(inputs(streak=Streak(3, NOW - PAUSE))).approved
    assert engine.evaluate(inputs(streak=Streak(2, NOW))).approved


# The service --------------------------------------------------------------------------------


def trade(world: World, price: str, *, parts: int = 1) -> None:
    """Buy ten at 100 and sell them at ``price``."""
    for side, at in (("BUY", "100.00"), ("SELL", price)):
        decision = world.reserve(side=side, limit_price=at)
        assert decision["outcome"] == "APPROVED", decision
        rid = decision["reservation"]["reservation_id"]
        world.step(rid, "confirm", intent_hash=decision["intent_hash"])
        for part in range(parts):
            last = part == parts - 1
            done = world.step(
                rid, "release", reason="FILLED" if last else "PARTIALLY_FILLED",
                fill_quantity=str(10 // parts), fill_price=at, venue_execution_id=f"{rid}-{part}",
            )  # fmt: skip
            assert done.status_code == 200, done.text


def pauses(world: World) -> dict:  # type: ignore[type-arg]
    response = world.client.get(f"/v1/risk/pauses/{world.account}", headers=world.trader)
    assert response.status_code == 200, response.text
    body: dict = response.json()  # type: ignore[type-arg]
    return body


def test_losses_in_a_row_pause_the_account_for_a_day(world: World) -> None:
    world.set_policy(max_losing_streak=3)
    trade(world, "99.00")
    trade(world, "101.00")  # a gain ends the run
    trade(world, "99.00", parts=5)  # filled in parts, one trade
    trade(world, "99.00")
    seen = pauses(world)
    assert (seen["losing_streak"], seen["max_losing_streak"], seen["paused_until"]) == (2, 3, None)
    assert reached(world) == [] and told(world) == []

    trade(world, "99.00")
    paused = pauses(world)
    assert status(world)["state"] == "REACHED"
    assert paused["losing_streak"] == 3 and paused["paused_until"]
    assert failed(world.reserve()) == {"max_losing_streak"}
    # The account holds nothing any more, and is watched all the same.
    for _ in range(2):
        [account] = reached(world)
        assert account["limits"] == [] and account["intent_ids"] == []
    [breach] = told(world)
    assert (breach["limit"], breach["limit_value"], breach["observed"], breach["currency"]) == (monitor.STREAK, "3", "3", None)  # fmt: skip

    world.h.clock.advance(hours=24, minutes=1)
    assert reached(world) == []
    assert [b["state"] for b in told(world)] == ["REACHED", "CLEARED"]
    assert told(world)[1]["cleared_reason"] == "RECOVERED"
    trade(world, "99.00")  # allowed again, and the next loss pauses again at once
    assert failed(world.reserve()) == {"max_losing_streak"}


def test_the_platform_default_applies_and_its_ceiling_holds(world: World) -> None:
    assert world.set_policy(max_losing_streak=21).status_code == 422
    assert world.set_policy(max_volatility_ratio="20.1").status_code == 422
    world.set_policy()
    seen = pauses(world)
    assert (seen["max_losing_streak"], seen["max_volatility_ratio"]) == (5, "4")
    other = world.client.get(f"/v1/risk/pauses/{new_id('account')}", headers=world.trader)
    assert other.status_code == 404


def test_the_two_pauses_are_answered_beside_the_limits(world: World) -> None:
    """A client that knows the limits as a closed list still reads the answer (ADR 0052)."""
    answer = world.set_policy(max_losing_streak=3, max_volatility_ratio="2.5").json()
    read = world.client.get(f"/v1/risk/policies/{world.account}", headers=world.trader).json()
    assert read == answer
    assert read["pauses"] == {"max_losing_streak": 3, "max_volatility_ratio": "2.5"}
    assert "max_losing_streak" not in read["limits"] and read["limits"]["max_leverage"]
    # Every limit that can be set is answered in one of the places beside each other.
    shown = {*models.RiskPolicyLimits.model_fields, *models.RiskPauseLimits.model_fields}
    assert "budgets" in models.RiskPolicy.model_fields
    assert shown | {"budgets"} == set(models.RiskLimits.model_fields)
    again = world.set_policy(version=1).json()["pauses"]
    assert set(again.values()) == {None}, "left out, the platform default applies"


def test_a_jump_refuses_new_exposure_and_takes_resting_buys_out(world: World) -> None:
    world.set_policy()
    world.h.market.history[world.instrument] = calm()
    resting = working(world, limit_price="99.00")
    assert reached(world) == []
    world.h.market.set_price(world.instrument, "91.95", "92.05")
    refusal = world.reserve(limit_price="92.00")
    assert failed(refusal) == {"max_volatility_ratio"}
    shown = next(c for c in refusal["checks"] if c["check"] == "max_volatility_ratio")
    assert (shown["limit"], shown["observed"]) == ("4", "4.0000")
    [account] = reached(world)
    assert account["limits"] == [] and account["intent_ids"] == [resting["intent_id"]]
    assert told(world) == []
    world.h.market.set_price(world.instrument, "98.95", "99.05")
    assert reached(world) == [] and world.reserve(limit_price="99.00")["outcome"] == "APPROVED"


async def test_one_instrument_that_cannot_be_priced_leaves_out_no_other(world: World) -> None:
    """More instruments than one answer holds, one whose daily prices do not come and one the
    workspace may not see any more: every other jump is still found."""

    class Strict(FakeMarket):
        async def quotes(self, tenant_id: str, ids: Any) -> dict[str, models.Quote]:
            if len(ids) > 100:
                raise Unavailable("422")
            return {} if hidden in ids else await super().quotes(tenant_id, ids)

        async def days(self, tenant_id: str, instrument_id: str, now: datetime) -> list[Day]:
            if instrument_id == silent:
                raise Unavailable("503")
            return await super().days(tenant_id, instrument_id, now)

    market = Strict(world.h.clock)
    ids = [market.add(f"T{n}", bid="109.95", ask="110.05") for n in range(230)]
    hidden, silent = sorted(ids)[3], sorted(ids)[150]
    market.history = {i: calm() for i in ids}
    found = await monitor.movements(market, "ten_1", ids, NOW)
    assert set(found) == set(ids) - {hidden, silent}
    assert set(found.values()) == {D("5.0000")}
    market.down = True
    assert await monitor.movements(market, "ten_1", ids, NOW) == {}


async def test_the_days_are_asked_for_once_in_a_while_and_an_error_is_no_answer() -> None:
    asked: list[httpx.Request] = []
    answer = httpx.Response(200, json={"items": []})

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return answer

    class Tokens:
        async def token_for(self, tenant_id: str) -> str:
            return "token"

    now = datetime(2026, 12, 25, tzinfo=UTC)
    view = HttpMarketView("http://data", Tokens(), transport=httpx.MockTransport(serve))  # type: ignore[arg-type]
    answer = httpx.Response(503)
    with pytest.raises(Unavailable):
        await view.days("ten_1", "ins_1", now)
    answer = httpx.Response(200, json={
        "instrument_id": new_id("instrument"), "interval": "1d", "data_source": "SYNTHETIC",
        "items": [{"start": "2026-12-24T00:00:00Z", "open": "1", "high": "3", "low": "1", "close": "2", "volume": "5"}],
    })  # fmt: skip
    first = await view.days("ten_1", "ins_1", now)
    assert first == await view.days("ten_1", "ins_1", now) == [Day(D(3), D(1), D(2))]
    assert len(asked) == 2 and asked[-1].url.params["adjustment"] == "SPLITS"
