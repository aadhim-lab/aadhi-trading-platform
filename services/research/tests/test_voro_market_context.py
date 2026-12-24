"""Market regimes and correlations.

Evidence for V3-07.06 (regimes and correlations with recorded model and data versions,
uncertainty and drift) and V3-09.15 (timestamped cross-asset features, correlations and
their decay; stale or mismatched feeds are blocked).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.main import create_app
from aadhi_research.voro import context
from aadhi_research.voro.context import Series
from aadhi_research.voro.ports import InMemoryCandidateStore, UnconfiguredPassport
from aadhi_research.voro.service import VoroService
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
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


@settings(max_examples=60, deadline=None)
@given(a=moves, b=moves, scale=st.decimals(min_value="0.5", max_value=50, places=1))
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


class World:
    def __init__(self) -> None:
        self.candles = Candles()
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
    assert body["model_version"] == "market-context@1" and body["interval"] == "1h"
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
