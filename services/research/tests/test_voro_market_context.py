"""Market regimes and correlations.

Evidence for V3-07.06 (indicators, regimes and correlations with recorded model and data
versions, uncertainty and drift) and V3-09.15 (timestamped cross-asset features,
correlations and their decay, event provenance; stale or mismatched feeds are blocked).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.main import create_app
from aadhi_research.strategy import indicators as library
from aadhi_research.voro import context
from aadhi_research.voro.context import Series
from aadhi_research.voro.ports import InMemoryCandidateStore, UnconfiguredPassport
from aadhi_research.voro.service import VoroService
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import example, given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-07.06", "V3-09.15")]

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
A, B, C = (new_id("instrument") for _ in range(3))


def series(
    moves: list[Decimal | str | int],
    *,
    instrument: str = A,
    source: str = "SYNTHETIC",
    end: datetime = NOW,
    start_price: str = "100",
    skip: frozenset[int] = frozenset(),
) -> Series:
    """Hourly bars ending at ``end`` whose returns are ``moves`` (in percent)."""
    closes = [Decimal(start_price)]
    for move in moves:
        closes.append(closes[-1] * (1 + Decimal(str(move)) / 100))
    first = end - HOUR * len(closes)
    bars = tuple((first + HOUR * n, close) for n, close in enumerate(closes) if n not in skip)
    return Series(instrument, source, bars)


def wave(n: int, size: str = "1") -> list[Decimal]:
    """Returns that vary without drifting."""
    pattern = [Decimal(size), -Decimal(size) / 2, Decimal(size) / 4, -Decimal(size)]
    return [pattern[i % 4] for i in range(n)]


# -- regimes -----------------------------------------------------------------------------


@pytest.mark.req("V3-09.03")
def test_a_steady_rise_is_an_up_trend_with_its_range() -> None:
    answer = context.regime(series([Decimal("0.5") + w / 10 for w in wave(60)]), "1h", NOW)
    assert answer["trend"] == "UP" and answer["reasons"] == [] and answer["stale"] is False
    low, mean, high = (Decimal(answer[k]) for k in ("mean_return_low", "mean_return", "mean_return_high"))  # fmt: skip
    assert 0 < low < mean < high
    assert answer["bars"] == 61 and answer["last_bar"] == NOW - HOUR


def test_a_steady_fall_is_a_down_trend() -> None:
    answer = context.regime(series([Decimal("-0.5") + w / 10 for w in wave(60)]), "1h", NOW)
    assert answer["trend"] == "DOWN" and Decimal(answer["mean_return_high"]) < 0


def test_movement_without_direction_is_sideways() -> None:
    answer = context.regime(series(wave(60)), "1h", NOW)
    assert answer["trend"] == "SIDEWAYS"
    assert Decimal(answer["mean_return_low"]) < 0 < Decimal(answer["mean_return_high"])
    assert answer["volatility_regime"] == "NORMAL"


@pytest.mark.req("V3-09.03")
def test_volatility_that_rose_or_fell_is_named_with_its_ratio() -> None:
    risen = context.regime(series(wave(40, "0.2") + wave(20, "3")), "1h", NOW)
    assert risen["volatility_regime"] == "HIGH"
    assert Decimal(risen["volatility_ratio"]) >= context.HIGH_VOLATILITY
    calmed = context.regime(series(wave(40, "3") + wave(20, "0.2")), "1h", NOW)
    assert calmed["volatility_regime"] == "LOW"
    assert Decimal(calmed["volatility_ratio"]) <= context.LOW_VOLATILITY


def test_too_few_bars_give_no_regime() -> None:
    answer = context.regime(series(wave(context.MIN_RETURNS - 1)), "1h", NOW)
    assert answer["reasons"] == ["NOT_ENOUGH_DATA"]
    assert answer["trend"] is None and answer["volatility_regime"] is None
    assert answer["mean_return"] is None
    empty = context.regime(Series(A, "SYNTHETIC", ()), "1h", NOW)
    assert empty["reasons"] == ["STALE_FEED", "NOT_ENOUGH_DATA"] and empty["bars"] == 0


def test_a_price_that_never_moves_has_no_volatility_regime() -> None:
    answer = context.regime(series([0] * 40), "1h", NOW)
    assert answer["reasons"] == ["NO_VARIATION"]
    assert answer["trend"] == "SIDEWAYS" and answer["volatility_regime"] is None


def test_an_old_feed_is_marked_stale() -> None:
    fresh = context.regime(series(wave(40), end=NOW - 3 * HOUR), "1h", NOW)
    assert fresh["stale"] is False
    old = context.regime(series(wave(40), end=NOW - 4 * HOUR), "1h", NOW)
    assert old["stale"] is True and old["reasons"] == ["STALE_FEED"]
    # Daily bars allow for a weekend and a holiday.
    daily = Series(A, "SYNTHETIC", ((NOW - timedelta(days=5), Decimal(1)),))
    assert context.regime(daily, "1d", NOW)["stale"] is False
    assert context.regime(daily, "1d", NOW + timedelta(days=2))["stale"] is True


def test_the_data_version_names_exactly_the_bars_used() -> None:
    one, same = series(wave(40)), series(wave(40))
    assert one.data_version == same.data_version and len(one.data_version) == 64
    assert series(wave(41)).data_version != one.data_version
    assert series(wave(40), source="LICENSED").data_version != one.data_version
    assert series(wave(40), instrument=B).data_version != one.data_version
    assert context.regime(one, "1h", NOW) == context.regime(same, "1h", NOW)


# -- correlations ------------------------------------------------------------------------


def noisy(base: list[Decimal], weight: str) -> list[Decimal]:
    other = [Decimal((i * 7) % 5 - 2) / 2 for i in range(len(base))]
    return [b + Decimal(weight) * o for b, o in zip(base, other, strict=True)]


def test_two_feeds_that_move_together_are_correlated_with_a_range() -> None:
    base = wave(80)
    answer = context.correlation(series(base), series(noisy(base, "0.3"), instrument=B), "1h", NOW)
    assert answer["blocked"] is False and answer["reasons"] == []
    low, r, high = (Decimal(answer[k]) for k in ("low", "correlation", "high"))
    assert Decimal("0.5") < low < r < high < 1
    assert answer["aligned_bars"] == 81 and answer["instrument_ids"] == [A, B]
    assert answer["drift"] == "STABLE"
    assert abs(Decimal(answer["change"])) < Decimal("0.2")


def test_opposite_and_identical_feeds() -> None:
    base = wave(60)
    same = context.correlation(series(base), series(base, instrument=B), "1h", NOW)
    assert (same["correlation"], same["low"], same["high"]) == ("1.000000",) * 3
    opposite = context.correlation(
        series(base), series([-x for x in base], instrument=B), "1h", NOW
    )
    assert Decimal(opposite["correlation"]) < Decimal("-0.99")


def test_a_correlation_that_broke_down_is_flagged_as_drift() -> None:
    base = wave(80)
    other = noisy(base[:40], "0.1") + [-x for x in noisy(base[40:], "0.1")]
    answer = context.correlation(series(base), series(other, instrument=B), "1h", NOW)
    assert answer["drift"] == "DRIFT"
    assert Decimal(answer["earlier"]) > Decimal("0.9") and Decimal(answer["recent"]) < Decimal(
        "-0.9"
    )
    assert Decimal(answer["change"]) < -1


def test_a_stale_feed_is_blocked() -> None:
    base = wave(60)
    answer = context.correlation(
        series(base), series(base, instrument=B, end=NOW - 6 * HOUR), "1h", NOW
    )
    assert answer["blocked"] is True and "STALE_FEED" in answer["reasons"]
    assert answer["correlation"] is None and answer["drift"] is None


def test_feeds_of_different_kinds_of_source_are_blocked() -> None:
    base = wave(60)
    answer = context.correlation(
        series(base), series(base, instrument=B, source="USER_HISTORY"), "1h", NOW
    )
    assert answer["blocked"] is True and answer["reasons"] == ["MISMATCHED_SOURCE"]
    assert answer["correlation"] is None


def test_feeds_that_do_not_line_up_in_time_are_blocked() -> None:
    base = wave(60)
    shifted = Series(
        B, "SYNTHETIC", tuple((t + timedelta(minutes=30), c) for t, c in series(base).bars)
    )
    answer = context.correlation(series(base), shifted, "1h", NOW)
    assert answer["blocked"] is True and answer["reasons"] == ["MISALIGNED_FEEDS"]
    assert answer["aligned_bars"] == 0
    gappy = series(base, instrument=B, skip=frozenset(range(5, 25)))
    assert context.correlation(series(base), gappy, "1h", NOW)["reasons"] == ["MISALIGNED_FEEDS"]


def test_a_few_missing_bars_are_left_out_not_filled_in() -> None:
    base = wave(80)
    gappy = series(base, instrument=B, skip=frozenset({10, 30, 50}))
    answer = context.correlation(series(base), gappy, "1h", NOW)
    assert answer["blocked"] is False and answer["aligned_bars"] == 78
    assert answer["correlation"] is not None


def test_too_few_shared_bars_or_a_flat_feed_give_no_figure() -> None:
    short = context.correlation(series(wave(20)), series(wave(20), instrument=B), "1h", NOW)
    assert short["blocked"] is False and short["reasons"] == ["NOT_ENOUGH_DATA"]
    assert short["correlation"] is None
    flat = context.correlation(series(wave(40)), series([0] * 40, instrument=B), "1h", NOW)
    assert flat["reasons"] == ["NO_VARIATION"] and flat["correlation"] is None


moves = st.lists(st.decimals(min_value=-5, max_value=5, places=2), min_size=35, max_size=70)


def test_a_feed_flat_through_one_half_gets_a_correlation_but_no_drift_verdict() -> None:
    flat_then_moving = [Decimal(0)] * 20 + wave(20)
    answer = context.correlation(series(flat_then_moving), series(wave(40), instrument=B), "1h", NOW)  # fmt: skip
    assert answer["blocked"] is False and answer["reasons"] == []
    assert answer["correlation"] is not None
    assert answer["drift"] == "NOT_ENOUGH_DATA"
    assert (answer["earlier"], answer["recent"], answer["change"]) == (None, None, None)


@settings(max_examples=60, deadline=None)
@given(a=moves, b=moves, scale=st.decimals(min_value="0.5", max_value=50, places=1))
# Found by a run of the evidence build: one side flat through its first half.
@example(a=[Decimal(0)] * 20 + wave(20), b=wave(40), scale=Decimal("1.0"))
@example(a=wave(40), b=wave(20) + [Decimal(0)] * 20, scale=Decimal("2.5"))
@example(a=[Decimal(0)] * 35, b=[Decimal(0)] * 35, scale=Decimal("0.5"))
def test_correlation_is_bounded_symmetric_and_blind_to_price_level(
    a: list[Decimal], b: list[Decimal], scale: Decimal
) -> None:
    n = min(len(a), len(b))
    one, two = series(a[:n]), series(b[:n], instrument=B)
    forward = context.correlation(one, two, "1h", NOW)
    backward = context.correlation(two, one, "1h", NOW)
    assert forward["correlation"] == backward["correlation"]
    assert (forward["low"], forward["high"]) == (backward["low"], backward["high"])
    if forward["correlation"] is None:
        assert forward["reasons"] == ["NO_VARIATION"]
        return
    low, r, high = (Decimal(forward[k]) for k in ("low", "correlation", "high"))
    assert -1 <= low <= r <= high <= 1
    # The same returns at another price level are the same correlation.
    priced = series(b[:n], instrument=B, start_price=format(100 * scale, "f"))
    assert context.correlation(one, priced, "1h", NOW)["correlation"] == forward["correlation"]
    # A feed that is flat through one half has no correlation there, so drift cannot be judged.
    if forward["earlier"] is None or forward["recent"] is None:
        assert forward["drift"] == "NOT_ENOUGH_DATA"
        assert (forward["earlier"], forward["recent"], forward["change"]) == (None, None, None)
    else:
        assert forward["drift"] in {"STABLE", "DRIFT"}


@settings(max_examples=40, deadline=None)
@given(a=moves)
def test_a_regime_always_carries_a_range_around_its_mean(a: list[Decimal]) -> None:
    answer = context.regime(series(a), "1h", NOW)
    if answer["mean_return"] is None:
        return
    low, mean, high = (Decimal(answer[k]) for k in ("mean_return_low", "mean_return", "mean_return_high"))  # fmt: skip
    assert low <= mean <= high
    assert answer["trend"] == ("UP" if low > 0 else "DOWN" if high < 0 else "SIDEWAYS")


@pytest.mark.req("V3-09.03")
def test_a_rise_too_small_to_publish_is_no_rise() -> None:
    """Found by a run of the test above: the range started at 0.0000004, was published as
    starting at 0, and was still called a rise."""
    returns = wave(60)
    mean = sum(returns) / 60
    spread = (sum((r - mean) ** 2 for r in returns) / 59).sqrt()
    to_zero = Decimal("1.645") * spread / Decimal(60).sqrt() - mean
    trends = {}
    for above in ("0.00004", "0.0004"):  # in percent
        answer = context.regime(series([r + to_zero + Decimal(above) for r in returns]), "1h", NOW)
        trends[answer["mean_return_low"]] = answer["trend"]
    assert trends == {"0.000000": "SIDEWAYS", "0.000004": "UP"}


# -- the operation -----------------------------------------------------------------------


class Tokens:
    def __init__(self) -> None:
        self.tenant = new_id("tenant")
        self.callers: dict[str, dict[str, Any]] = {
            "trader": {"roles": ["RETAIL_TRADER"]},
            "unlicensed": {"roles": ["RETAIL_TRADER"]},
            "service": {"actor_type": "SERVICE", "scopes": ["service:oms"]},
        }

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "sub": new_id("user"), "roles": [], "mfa": True, "mode_ceiling": "PAPER",
            "actor_type": "USER", "tenant_id": self.tenant,
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class Candles:
    """Stands in for the market data service."""

    def __init__(self) -> None:
        self.kept: dict[str, Series] = {}
        self.asked: list[tuple[str, str, datetime, datetime]] = []
        self.down = False

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        raise ApiError.not_found("Instrument")

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        self.asked.append((token, instrument_id, start, end))
        if self.down:
            raise ApiError.dependency_unavailable("The market data service")
        if token == "unlicensed":
            raise ApiError.forbidden("You do not have access to this market data.")
        if instrument_id not in self.kept:
            raise ApiError.not_found("Instrument")
        kept = self.kept[instrument_id]
        found = [
            models.Candle.model_validate(
                {"start": t, "open": c, "high": c, "low": c, "close": c, "volume": "1"}
            )
            for t, c in kept.bars
            if start <= t < end
        ]
        return models.DataSource(kept.data_source), found


class Events:
    """Stands in for the data service's corporate actions and news."""

    def __init__(self) -> None:
        self.actions: dict[str, list[dict[str, Any]]] = {}
        self.headlines: dict[str, dict[str, Any]] = {}
        self.asked: list[tuple[str, str, str]] = []
        self.down: set[str] = set()

    async def corporate_actions(
        self, token: str, instrument_id: str, start: Any, end: Any
    ) -> list[models.CorporateAction]:
        self.asked.append((token, instrument_id, f"{start}..{end}"))
        if "actions" in self.down:
            raise ApiError.dependency_unavailable("The market data service")
        return [
            models.CorporateAction.model_validate(one)
            for one in self.actions.get(instrument_id, [])
            if start <= models.CorporateAction.model_validate(one).ex_date <= end
        ]

    async def news(self, token: str, instrument_id: str) -> models.NewsList:
        if "news" in self.down:
            raise ApiError.dependency_unavailable("The market data service")
        off = {"available": False, "reason": "NO_NEWS_FOR_INSTRUMENT", "items": []}
        return models.NewsList.model_validate(self.headlines.get(instrument_id, off))


def action(instrument: str, day: str, **more: Any) -> dict[str, Any]:
    return {
        "corporate_action_id": new_id("instrument"), "instrument_id": instrument,
        "type": "SPLIT", "ex_date": day, "ratio_new": 2, "ratio_old": 1,
        "factor_numerator": 2, "factor_denominator": 1, "currency": "INR",
        "origin": "SCHEDULED", "data_source": "SYNTHETIC", "simulated": True, **more,
    }  # fmt: skip


def headlines(as_of: datetime, *seen: datetime) -> dict[str, Any]:
    return {
        "available": True, "as_of": as_of,
        "source": {"name": "GDELT", "url": "https://example.org", "attribution": "GDELT"},
        "items": [
            {"title": f"Headline {n}", "url": f"https://news.example/{n}",
             "publisher": "news.example", "seen_at": at}
            for n, at in enumerate(seen)
        ],
    }  # fmt: skip


class World:
    def __init__(self) -> None:
        self.candles = Candles()
        self.events = Events()
        base = wave(200)
        self.candles.kept = {
            A: series(base),
            B: series(noisy(base, "0.3"), instrument=B),
            C: series(base, instrument=C, source="USER_HISTORY"),
        }
        self.client = TestClient(
            create_app(
                voro=VoroService(InMemoryCandidateStore(), UnconfiguredPassport()),
                market=self.candles,
                events=self.events,
                token_verifier=Tokens(),
                clock=lambda: NOW,
            )
        )

    def get(self, ids: list[str], token: str = "trader", **params: Any) -> Any:
        return self.client.get(
            "/v1/market-context",
            params={"instrument_ids": ",".join(ids), "interval": "1h", **params},
            headers={"Authorization": f"Bearer {token}"},
        )


@pytest.fixture
def world() -> World:
    return World()


def test_the_answer_carries_versions_uncertainty_and_every_pair(world: World) -> None:
    response = world.get([A, B, C])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model_version"] == "market-context@2" and body["interval"] == "1h"
    assert body["statement"] == context.STATEMENT
    assert [i["instrument_id"] for i in body["instruments"]] == [A, B, C]
    for one in body["instruments"]:
        assert one["bars"] == 120 and len(one["data_version"]) == 64
        assert one["trend"] in {"UP", "DOWN", "SIDEWAYS"} and one["mean_return_low"] is not None
    pairs = {tuple(p["instrument_ids"]): p for p in body["correlations"]}
    assert set(pairs) == {(A, B), (A, C), (B, C)}
    assert pairs[(A, B)]["blocked"] is False and pairs[(A, B)]["low"] is not None
    # The third feed is of another kind of source: blocked, with no figure.
    for pair in ((A, C), (B, C)):
        assert pairs[pair]["blocked"] is True and pairs[pair]["correlation"] is None
        assert pairs[pair]["reasons"] == ["MISMATCHED_SOURCE"]
    # Asked again, the same bars give the same answer.
    assert world.get([A, B, C]).json() == body


def test_only_closed_bars_are_used_and_as_many_as_asked(world: World) -> None:
    world.candles.kept[A] = series(wave(200), end=NOW + HOUR)  # the last bar is still open
    body = world.get([A], bars=40).json()
    [one] = body["instruments"]
    assert one["bars"] == 40 and one["last_bar"] == "2026-12-23T11:00:00Z"
    assert body["correlations"] == []
    [(token, _, start, end)] = world.candles.asked
    # Read with the caller's own token, over twice the span asked for.
    assert token == "trader" and end == NOW and start == NOW - 80 * HOUR


def test_market_data_the_caller_may_not_see_is_not_shown(world: World) -> None:
    assert world.get([A], token="unlicensed").status_code == 403
    assert world.get([A], token="service").status_code == 403
    assert world.get([new_id("instrument")]).status_code == 404
    assert world.client.get("/v1/market-context", params={"instrument_ids": A, "interval": "1h"}).status_code == 401  # fmt: skip


def test_a_request_that_makes_no_sense_is_refused(world: World) -> None:
    assert world.get([]).status_code == 422
    assert world.get([A, A]).status_code == 422
    assert world.get(["not-an-id"]).status_code == 422
    assert world.get([new_id("account")]).status_code == 422
    assert world.get([new_id("instrument") for _ in range(9)]).status_code == 422
    assert world.get([A], bars=30).status_code == 422
    assert world.get([A], bars=501).status_code == 422
    assert world.get([A], interval="2h").status_code == 422
    assert world.candles.asked == []


def test_nothing_is_made_up_when_market_data_is_down(world: World) -> None:
    world.candles.down = True
    assert world.get([A, B]).status_code == 503


# -- indicators --------------------------------------------------------------------------


@pytest.mark.req("V3-09.03")
def test_indicators_are_the_strategy_library_s_values_at_the_latest_bar() -> None:
    one = series(wave(60))
    closes = [close for _, close in one.bars]
    found = {(i["kind"], i["period"]): i for i in context.indicators(one)}
    assert set(found) == set(context.INDICATORS)
    for (kind, period), got in found.items():
        want = library.compute(kind, period, source=closes, high=closes, low=closes, close=closes)
        assert Decimal(got["value"]) == want[-1] and got["bar"] == one.bars[-1][0]
    lower, middle, upper = (
        Decimal(found[key]["value"])
        for key in (("BOLLINGER_LOWER", 20), ("SMA", 20), ("BOLLINGER_UPPER", 20))
    )
    assert lower < middle < upper
    assert 0 <= Decimal(found[("RSI", 14)]["value"]) <= 100


def test_too_few_bars_give_no_indicator_value_and_none_is_made_up() -> None:
    found = context.indicators(series(wave(11)))
    values = {i["kind"]: i["value"] for i in found}
    assert values["SMA"] is None and values["BOLLINGER_UPPER"] is None
    assert values["ROC"] is not None
    assert all(i["value"] is None and i["bar"] is None for i in context.indicators(Series(A, "SYNTHETIC", ())))  # fmt: skip


@settings(max_examples=40, deadline=None)
@given(st.lists(st.decimals(min_value=-5, max_value=5, places=2), min_size=30, max_size=80))
def test_indicators_never_read_bars_after_the_one_they_are_of(moves: list[Decimal]) -> None:
    whole = series(moves)
    cut = Series(A, "SYNTHETIC", whole.bars[:-5])
    again = Series(A, "SYNTHETIC", cut.bars + tuple((t, c * 3) for t, c in whole.bars[-5:]))
    assert context.indicators(cut) == context.indicators(Series(A, "SYNTHETIC", again.bars[:-5]))


@pytest.mark.req("V3-09.03")
def test_the_operation_gives_indicators_with_the_rule_version(world: World) -> None:
    body = world.get([A]).json()
    [one] = body["instruments"]
    assert [(i["kind"], i["period"]) for i in one["indicators"]] == list(context.INDICATORS)
    assert all(i["value"] is not None and i["bar"] == one["last_bar"] for i in one["indicators"])
    assert body["model_version"] == context.MODEL_VERSION


# -- events ------------------------------------------------------------------------------


def test_events_carry_where_they_came_from_and_when_they_were_seen(world: World) -> None:
    recorded = NOW - 3 * HOUR
    world.events.actions[A] = [
        action(A, "2026-12-22"),
        action(A, "2026-12-27", type="DIVIDEND", ratio_new=None, ratio_old=None,
               factor_numerator=1, cash_per_share="2.50", origin="USER_RECORDED",
               data_source="USER_HISTORY", simulated=False, recorded_at=recorded),
    ]  # fmt: skip
    world.events.headlines[A] = headlines(NOW - HOUR, NOW - 2 * HOUR)
    body = world.get([A, B]).json()
    split, headline, dividend = body["events"]
    assert split["kind"] == "SPLIT" and split["date"] == "2026-12-22"
    assert split["origin"] == "SCHEDULED" and split["source"] == "SYNTHETIC"
    assert split["simulated"] is True and split["in_window"] is True and split["reference"]
    assert headline["kind"] == "NEWS" and headline["origin"] == "PUBLISHER"
    assert headline["source"] == "GDELT" and headline["publisher"] == "news.example"
    assert headline["reference"] == "https://news.example/0" and headline["in_window"] is True
    assert headline["seen_at"] == "2026-12-23T10:00:00Z"
    # Due after the bars used: shown, and marked as outside them.
    assert dividend["origin"] == "USER_RECORDED" and dividend["in_window"] is False
    assert dividend["seen_at"] == "2026-12-23T09:00:00Z" and dividend["simulated"] is False
    feeds = {(f["instrument_id"], f["feed"]): f for f in body["event_feeds"]}
    assert feeds[(A, "NEWS")]["available"] is True
    assert feeds[(A, "NEWS")]["as_of"] == "2026-12-23T11:00:00Z"
    assert feeds[(B, "NEWS")] == {
        "instrument_id": B, "feed": "NEWS", "available": False,
        "reason": "NO_NEWS_FOR_INSTRUMENT", "as_of": None,
    }  # fmt: skip
    assert feeds[(B, "CORPORATE_ACTIONS")]["available"] is True
    # Read with the caller's own token.
    assert {token for token, _, _ in world.events.asked} == {"trader"}


def test_events_never_change_a_figure(world: World) -> None:
    before = world.get([A, B]).json()
    world.events.actions[A] = [action(A, "2026-12-22")]
    world.events.headlines[A] = headlines(NOW - HOUR, NOW - 2 * HOUR)
    after = world.get([A, B]).json()
    assert after["instruments"] == before["instruments"]
    assert after["correlations"] == before["correlations"]
    assert len(after["events"]) == 2 and before["events"] == []


def test_stale_headlines_and_headlines_without_a_source_are_held_back(world: World) -> None:
    world.events.headlines[A] = headlines(NOW - 25 * HOUR, NOW - 26 * HOUR)
    world.events.headlines[B] = {**headlines(NOW, NOW - HOUR), "source": None}
    body = world.get([A, B]).json()
    assert body["events"] == []
    reasons = {f["instrument_id"]: f["reason"] for f in body["event_feeds"] if f["feed"] == "NEWS"}
    assert reasons == {A: "STALE_FEED", B: "NO_PROVENANCE"}


def test_an_event_feed_that_is_down_is_named_and_the_figures_still_come(world: World) -> None:
    world.events.actions[A] = [action(A, "2026-12-22")]
    world.events.down = {"actions", "news"}
    body = world.get([A]).json()
    assert body["instruments"][0]["trend"] is not None and body["events"] == []
    assert [(f["feed"], f["available"], f["reason"]) for f in body["event_feeds"]] == [
        ("CORPORATE_ACTIONS", False, "SOURCE_UNAVAILABLE"),
        ("NEWS", False, "SOURCE_UNAVAILABLE"),
    ]


def test_without_an_event_feed_both_are_reported_unavailable() -> None:
    answer = context.describe([series(wave(40))], "1h", NOW)
    assert answer["events"] == []
    assert [f["available"] for f in answer["event_feeds"]] == [False, False]
