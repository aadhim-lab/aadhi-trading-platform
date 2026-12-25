"""Every answer worked out from prices that may not be passed on says so (V3-14.05)."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models

from .conftest import World
from .test_compare import compared, edited
from .test_evaluations import TESTED_TO, plan, register

pytestmark = [pytest.mark.req("V3-07.01", "V3-14.05"), pytest.mark.at("AT-14")]
LINE = "Contains figures derived from CoinDCX prices. Not for sharing."
UNNAMED = "Contains figures derived from exchange prices. Not for sharing."


def made(world: World) -> tuple[str, ...]:
    """Two tested versions and a final check."""
    strategy_id = world.strategy()["strategy_id"]
    first, second = (
        world.version(strategy_id, spec)["strategy_version_id"]
        for spec in (None, edited(stop_loss_pct="12"))
    )
    test = world.backtest(first, to=TESTED_TO)
    world.backtest(second, to=TESTED_TO)
    assert test["status"] == "SUCCEEDED", test
    check = register(world, plan(second))
    assert check["metrics"], check
    return strategy_id, test["backtest_id"], check["evaluation_id"], first, second


def lines(world: World, strategy_id: str, test: str, check: str, first: str, second: str) -> dict[str, Any]:  # fmt: skip
    """The line each answer about them carries."""

    def get(path: str) -> dict[str, Any]:
        response = world.client.get(path, headers=world.headers(key=None))
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    return {
        "backtest": get(f"/v1/backtests/{test}")["sharing_notice"],
        "backtests": get(f"/v1/backtests?strategy_id={strategy_id}")["items"][0]["sharing_notice"],
        "curve": get(f"/v1/backtests/{test}/equity-curve")["sharing_notice"],
        "trades": get(f"/v1/backtests/{test}/trades")["sharing_notice"],
        "comparison": compared(world, strategy_id, first, second)["sharing_notice"],
        "check": get(f"/v1/research/evaluations/{check}")["sharing_notice"],
        "checks": get(f"/v1/research/evaluations?strategy_id={strategy_id}")["items"][0]["sharing_notice"],
    }  # fmt: skip


def restrict(world: World) -> None:
    held = world.market.instruments
    held[world.instrument] = held[world.instrument].model_copy(
        update={
            "venue": "COINDCX",
            "data_source": models.DataSource.EXCHANGE_PUBLIC_INTERNAL,
        }
    )


def test_every_answer_with_figures_from_restricted_prices_carries_the_line(world: World) -> None:
    restrict(world)
    assert set(lines(world, *made(world)).values()) == {LINE}


def test_generated_prices_need_no_line(world: World) -> None:
    assert set(lines(world, *made(world)).values()) == {None}


def test_a_result_stored_before_the_line_existed_gets_it_when_it_is_read(world: World) -> None:
    restrict(world)
    ids = made(world)
    for stored in (*world.store._backtests.values(), *world.store._evaluations.values()):
        stored.sharing_notice = None
    assert set(lines(world, *ids).values()) == {UNNAMED}
