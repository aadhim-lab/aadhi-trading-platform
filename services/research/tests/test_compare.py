"""Two versions of a strategy side by side: what changed, what each test showed, what to check."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy.compare import CUES, changes
from aadhi_sdk.ids import new_id

from .conftest import TREND_SPEC, World
from .test_evaluations import HELD_FROM, HELD_TO, TESTED_TO

R = models.Role
pytestmark = [pytest.mark.req("V3-09.05"), pytest.mark.at("AT-13")]


def edited(**risk: Any) -> dict[str, Any]:
    spec = copy.deepcopy(TREND_SPEC)
    spec["risk"] = risk
    return spec


def compared(world: World, strategy_id: str, first: str, second: str, *, expect: int = 200, headers: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    response = world.client.get(
        f"/v1/strategies/{strategy_id}/versions/compare?from_version_id={first}&to_version_id={second}",
        headers=headers or world.headers(key=None),
    )  # fmt: skip
    assert response.status_code == expect, response.text
    return response.json()  # type: ignore[no-any-return]


def codes(body: dict[str, Any]) -> list[str]:
    return [cue["code"] for cue in body["review_cues"]]


def test_only_the_values_that_differ_are_listed_by_their_path() -> None:
    before = {"kind": "X", "params": {"a": "1", "b": {"c": 2, "d": [1, 2]}}, "risk": {"stop_loss_pct": "8"}}  # fmt: skip
    after = {"kind": "X", "params": {"a": "1", "b": {"c": 3, "d": [1, 2, 3]}, "e": "new"}, "risk": {"stop_loss_pct": None}}  # fmt: skip
    assert [(c.path, c.before, c.after) for c in changes(before, after)] == [
        ("params.b.c", "2", "3"),
        ("params.b.d", "[1,2]", "[1,2,3]"),
        ("params.e", None, "new"),
        ("risk.stop_loss_pct", "8", None),
    ]
    assert changes(before, before) == []


def test_the_change_the_tests_of_both_versions_and_the_cues_are_shown(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)
    second = world.version(strategy_id, edited(stop_loss_pct="12"))
    for version in (first, second):
        assert world.backtest(version["strategy_version_id"], to=TESTED_TO)["status"] == "SUCCEEDED"
    body = compared(world, strategy_id, first["strategy_version_id"], second["strategy_version_id"])
    assert body["simulated"] is True and body["strategy_id"] == strategy_id
    assert body["changes"] == [{"path": "risk.stop_loss_pct", "before": "8", "after": "12"}]
    assert (body["from"]["version"], body["to"]["version"]) == (1, 2)
    assert body["from"]["spec_hash"] == first["spec_hash"] and "8%" in body["from"]["summary"]
    for side in ("from", "to"):
        assert body[side]["backtest_id"] and body[side]["metrics"]["net_pnl"]["currency"] == "INR"
        assert body[side]["judged_on"] == "IN_SAMPLE_ONLY" and body[side]["evaluation_id"] is None
    assert body["results_comparable"] is True
    assert codes(body) == ["STOP_WIDENED", "NO_OUT_OF_SAMPLE", "GATE_NOT_PASSED", "NOT_EVALUATED_ON_HELD_OUT_DATA"]  # fmt: skip
    assert all(cue["text"] == CUES[cue["code"]] for cue in body["review_cues"])
    # The other way round nothing was widened.
    back = compared(world, strategy_id, second["strategy_version_id"], first["strategy_version_id"])
    assert "STOP_WIDENED" not in codes(back)
    assert back["changes"] == [{"path": "risk.stop_loss_pct", "before": "12", "after": "8"}]


def test_a_removed_stop_an_untested_version_and_more_tuning_are_pointed_out(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)["strategy_version_id"]
    looser = edited()
    looser["tunable"] = {"params.indicators.fast.period": [5, 10, 15, 20]}
    second = world.version(strategy_id, looser)["strategy_version_id"]
    world.backtest(first, to=TESTED_TO)
    body = compared(world, strategy_id, first, second)
    assert codes(body) == ["STOP_REMOVED", "MORE_TUNING", "LATER_VERSION_UNTESTED", "NOT_EVALUATED_ON_HELD_OUT_DATA"]  # fmt: skip
    assert body["to"]["backtest_id"] is None and body["to"]["metrics"] is None
    assert body["results_comparable"] is False


def test_results_of_different_tests_are_not_set_against_each_other_and_walk_forward_is_preferred(world: World) -> None:  # fmt: skip
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)["strategy_version_id"]
    second = world.version(strategy_id, edited(stop_loss_pct="6"))["strategy_version_id"]
    world.backtest(first, to=TESTED_TO)
    walked = world.backtest(second, to=TESTED_TO, mode="WALK_FORWARD", walk_forward_folds=4)
    world.backtest(second, to=TESTED_TO)  # a newer single run does not replace the walk-forward
    body = compared(world, strategy_id, first, second)
    assert body["to"]["backtest_id"] == walked["backtest_id"]
    assert body["to"]["judged_on"] == "OUT_OF_SAMPLE"
    assert body["to"]["metrics"] == walked["out_of_sample"]
    assert body["results_comparable"] is False and "RESULTS_NOT_COMPARABLE" in codes(body)
    assert "NO_OUT_OF_SAMPLE" not in codes(body)


def test_a_locked_evaluation_of_the_later_version_is_shown(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)["strategy_version_id"]
    second = world.version(strategy_id, edited(stop_loss_pct="6"))["strategy_version_id"]
    world.backtest(second, to=TESTED_TO)
    plan = {
        "strategy_version_id": second, "baseline": "CASH", "primary_metric": "NET_RETURN",
        "holdout_from": HELD_FROM, "holdout_to": HELD_TO, "min_days": 60,
    }  # fmt: skip
    registered = world.client.post("/v1/research/evaluations", json=plan, headers=world.headers())
    assert registered.status_code == 202, registered.text
    body = compared(world, strategy_id, first, second)
    assert body["to"]["evaluation_id"] == registered.json()["evaluation_id"]
    assert body["to"]["evaluation_status"] in ("FAILED", "AWAITING_SIGN_OFF")
    assert "NOT_EVALUATED_ON_HELD_OUT_DATA" not in codes(body)
    assert body["from"]["evaluation_id"] is None


@pytest.mark.req("V3-03.02")
def test_versions_are_compared_only_inside_their_own_strategy_and_tenant(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)["strategy_version_id"]
    second = world.version(strategy_id, edited())["strategy_version_id"]
    other_strategy = world.strategy()["strategy_id"]
    foreign = world.version(other_strategy)["strategy_version_id"]
    assert compared(world, strategy_id, first, first, expect=422)["detail"] == "Choose two different versions."  # fmt: skip
    compared(world, strategy_id, first, foreign, expect=404)
    compared(world, other_strategy, first, second, expect=404)
    compared(world, strategy_id, first, new_id("strategy_version"), expect=404)
    outsider = {"Authorization": f"Bearer {world.token(R.TENANT_ADMIN, tenant=world.other_tenant)}"}
    compared(world, strategy_id, first, second, expect=404, headers=outsider)
    compared(world, strategy_id, first, second, expect=403, headers=world.headers(R.PLATFORM_SUPPORT, key=None))  # fmt: skip
    compared(world, strategy_id, first, second, headers=world.headers(R.RISK_OFFICER, key=None))
    assert world.client.get(f"/v1/strategies/{strategy_id}/versions/compare?from_version_id={first}&to_version_id={second}").status_code == 401  # fmt: skip
