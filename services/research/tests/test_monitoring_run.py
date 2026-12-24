"""A finished test can be repeated on the newest prices to see whether its result still
holds. The repeat reads prices as the service itself, leaves no trace among the strategy's
backtests and never reads locked held-out data."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest import ENGINE_VERSION
from aadhi_research.backtest.service import BacktestService, MonitoringRun
from aadhi_sdk.errors import ApiError

from .conftest import NOW, World, WorldFactory, make_bars
from .test_evaluations import plan, register

pytestmark = [pytest.mark.req("V3-08.10"), pytest.mark.req("V3-08.04"), pytest.mark.at("AT-03")]

OWN_TOKEN = "the-research-service's-own-token"
TODAY = datetime(2026, 12, 23, tzinfo=UTC)  # the start of the day of ``NOW``
WALK = {"mode": "WALK_FORWARD", "walk_forward_folds": 3}


@pytest.fixture
def world(make_world: WorldFactory) -> World:
    asked_for: list[str] = []

    async def own_token(tenant_id: str) -> str:
        asked_for.append(tenant_id)
        return OWN_TOKEN

    # Prices up to today, so that there is something newer than the first test read.
    built = make_world(bars=make_bars(1500), service_token=own_token)
    built.asked_for = asked_for  # type: ignore[attr-defined]
    return built


def service(world: World) -> BacktestService:
    found: BacktestService = world.client.app.state.backtests  # type: ignore[attr-defined]
    return found


def monitor(world: World, backtest_id: str, *, tenant: str | None = None) -> MonitoringRun:
    return asyncio.run(service(world).monitor(tenant or world.tenant, backtest_id))


def refused(world: World, backtest_id: str, **kwargs: Any) -> ApiError:
    with pytest.raises(ApiError) as caught:
        monitor(world, backtest_id, **kwargs)
    return caught.value


def everything_kept(world: World, strategy_id: str) -> dict[str, Any]:
    """All that the service keeps about a strategy and its tests."""
    read = world.headers(key=None)
    return {
        "strategy": world.client.get(f"/v1/strategies/{strategy_id}", headers=read).json(),
        "backtests": world.client.get("/v1/backtests", headers=read).json(),
    }


def test_the_repeat_runs_the_same_test_on_the_newest_prices(world: World) -> None:
    first = world.backtest(world.ready(), **WALK)
    assert first["status"] == "SUCCEEDED"
    world.market.asked.clear()
    world.market.tokens.clear()

    run = monitor(world, first["backtest_id"])

    # The same length of period, ending at the last closed daily candle.
    length = datetime(2025, 6, 20, tzinfo=UTC) - datetime(2023, 1, 2, tzinfo=UTC)
    assert (run.tested_from, run.tested_to) == (TODAY - length, TODAY)
    assert {(start, end) for _, start, end in world.market.asked} == {(TODAY - length, TODAY)}
    assert run.checked_at == NOW and run.simulated is True
    # The same rules, cost model and engine; out-of-sample figures as for any walk-forward test.
    assert run.of_backtest_id == first["backtest_id"]
    assert run.strategy_version_id == first["request"]["strategy_version_id"]
    assert run.spec_hash == first["spec_hash"]
    assert run.cost_model_version == first["request"]["cost_model_version"]
    assert run.engine_version == ENGINE_VERSION
    assert run.out_of_sample is not None and run.out_of_sample.max_drawdown_pct >= 0
    assert run.assessment.verdict in set(models.BacktestVerdict)
    # Other prices, so another dataset and another fingerprint than the first test.
    assert run.dataset_hash != first["dataset_hash"] and run.fingerprint != first["fingerprint"]


def test_prices_are_read_as_the_service_itself_for_the_tenant_of_the_test(world: World) -> None:
    first = world.backtest(world.ready())
    world.market.tokens.clear()
    monitor(world, first["backtest_id"])
    assert world.market.tokens and set(world.market.tokens) == {OWN_TOKEN}
    assert world.asked_for == [world.tenant]  # type: ignore[attr-defined]


def test_the_repeat_is_reproducible(world: World) -> None:
    first = world.backtest(world.ready(), **WALK)
    one, two = monitor(world, first["backtest_id"]), monitor(world, first["backtest_id"])
    assert one == two and one.result_hash == two.result_hash


def test_the_repeat_leaves_no_trace_among_the_tests_of_the_strategy(world: World) -> None:
    """It is not an attempt at tuning, does not validate a version and is no evidence."""
    version_id = world.ready()
    first = world.backtest(version_id, **WALK)
    strategy_id = first["strategy_id"]
    before = everything_kept(world, strategy_id)
    events = len(world.store._outbox)

    for _ in range(3):
        monitor(world, first["backtest_id"])

    assert everything_kept(world, strategy_id) == before
    assert len(world.store._outbox) == events  # no backtest.completed for a repeat
    # The next test of the strategy counts one earlier attempt: the person's own.
    assert world.backtest(version_id, seed=2)["attempts_before_this"] == 1
    # And a held-out period after the person's tests can still be registered: the repeats
    # read newer prices but nobody tuned on them.
    held = register(world, plan(version_id, holdout_from="2025-07-01T00:00:00Z", holdout_to="2025-12-01T00:00:00Z"))  # fmt: skip
    assert held["status"] in {"AWAITING_SIGN_OFF", "FAILED"} and held["metrics"] is not None


def test_locked_held_out_prices_are_never_read(world: World) -> None:
    version_id = world.ready()
    first = world.backtest(version_id, to="2025-01-01T00:00:00Z")
    register(world, plan(version_id))  # locks everything from 2025-01-01
    world.market.asked.clear()

    error = refused(world, first["backtest_id"])

    assert error.status == 409 and "held-out" in (error.detail or "")
    assert world.market.asked == []


def test_without_an_identity_of_its_own_the_service_repeats_nothing(make_world: WorldFactory) -> None:  # fmt: skip
    world = make_world(bars=make_bars(1500))
    first = world.backtest(world.ready())
    world.market.asked.clear()
    assert refused(world, first["backtest_id"]).status == 503
    assert world.market.asked == []


def test_only_a_finished_test_of_the_same_tenant_is_repeated(world: World) -> None:
    first = world.backtest(world.ready())
    assert refused(world, first["backtest_id"], tenant=world.other_tenant).status == 404
    # A test that failed: there is no price history that far back.
    failed = world.backtest(world.ready(), **{"from": "2019-01-01T00:00:00Z", "to": "2019-06-01T00:00:00Z"})  # fmt: skip
    assert failed["status"] == "FAILED"
    assert refused(world, failed["backtest_id"]).status == 409


def test_a_repeat_that_cannot_read_prices_says_so_and_gives_no_result(world: World) -> None:
    first = world.backtest(world.ready())
    world.market.down = True
    assert refused(world, first["backtest_id"]).status == 503
    world.market.down = False
    # A history that stopped long ago is an error too: a pass on old prices would say
    # nothing about the newest ones.
    world.market.history[world.instrument] = make_bars(900)
    late = refused(world, first["backtest_id"])
    assert late.status == 409 and "stops before the newest prices" in (late.detail or "")
    # A long weekend is not a stopped history.
    world.market.history[world.instrument] = make_bars(1451 - 4)  # last candle four days old
    assert monitor(world, first["backtest_id"]).tested_to == TODAY


def test_the_period_keeps_its_length_whatever_the_day(world: World) -> None:
    first = world.backtest(world.ready(), **{"from": "2024-01-01T00:00:00Z", "to": "2025-01-01T00:00:00Z"})  # fmt: skip
    run = monitor(world, first["backtest_id"])
    assert run.tested_to - run.tested_from == timedelta(days=366)
