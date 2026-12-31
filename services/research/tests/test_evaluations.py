"""Locked evaluations: one look at held-out data, under a plan fixed before the run."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest.evaluation import RULES_VERSION, judge
from aadhi_sdk.ids import new_id

from .conftest import TREND_SPEC, World
from .test_runner import metrics

R = models.Role
pytestmark = [pytest.mark.req("V3-13.17", "V3-25.01"), pytest.mark.at("AT-14")]
PATH = "/v1/research/evaluations"
# Backtests read up to the start of 2025. The months after it are the held-out data.
TESTED_TO = "2025-01-01T00:00:00Z"
HELD_FROM, HELD_TO = "2025-01-01T00:00:00Z", "2025-06-01T00:00:00Z"


def plan(version_id: str, **changes: Any) -> dict[str, Any]:
    return {
        "strategy_version_id": version_id, "baseline": "BUY_AND_HOLD", "primary_metric": "NET_RETURN",
        "holdout_from": HELD_FROM, "holdout_to": HELD_TO, "min_days": 60,
    } | changes  # fmt: skip


def backtested(
    world: World, strategy_id: str | None = None, spec: dict[str, Any] | None = None
) -> str:
    """A version with one successful backtest that stops where the held-out data starts."""
    strategy_id = strategy_id or world.strategy()["strategy_id"]
    version_id = str(world.version(strategy_id, spec)["strategy_version_id"])
    assert world.backtest(version_id, to=TESTED_TO)["status"] == "SUCCEEDED"
    return version_id


def register(world: World, body: dict[str, Any], *, expect: int = 202) -> dict[str, Any]:
    """Register and return the evaluation as it stands once its single run is over."""
    response = world.client.post(PATH, json=body, headers=world.headers())
    assert response.status_code == expect, response.text
    if expect != 202:
        return response.json()  # type: ignore[no-any-return]
    assert response.json()["status"] == "REGISTERED" and response.json()["metrics"] is None
    found = world.client.get(f"{PATH}/{response.json()['evaluation_id']}", headers=world.headers(key=None))  # fmt: skip
    assert found.status_code == 200, found.text
    return found.json()  # type: ignore[no-any-return]


def test_a_price_gap_strategy_is_not_tested_on_candles(world: World) -> None:
    """A candle does not show a gap, so a test would invent its result (ADR 0094)."""
    rules = {"kind": "ARBITRAGE", "params": {}, "risk": {"stop_loss_pct": "10"}}
    strategy = world.strategy("ARBITRAGE", rules)["strategy_id"]
    version = world.version(strategy, rules)["strategy_version_id"]
    asked = world.client.post("/v1/backtests", json=world.request(version), headers=world.headers())
    assert asked.status_code == 422 and "two exchanges" in asked.text
    assert "two exchanges" in str(register(world, plan(version), expect=422))


def test_the_plan_is_fixed_and_hashed_before_the_single_run(world: World) -> None:
    version_id = backtested(world)
    asked_before = len(world.market.asked)
    headers = world.headers()  # one key, used three times below
    first = world.client.post(PATH, json=plan(version_id), headers=headers)
    assert first.status_code == 202
    body = first.json()
    assert body["status"] == "REGISTERED" and body["simulated"] is True
    assert body["protocol"] == plan(version_id) and len(body["protocol_hash"]) == 64
    assert body["registered_by"] == world.author and body["rules_version"] == RULES_VERSION
    assert body["earlier_evaluations"] == 0
    # The instruments, capital and cost model come from the backtest, not from the request.
    assert body["instrument_ids"] == [world.instrument]
    assert body["initial_capital"] == {"amount": "1000000", "currency": "INR"}
    assert body["cost_model_version"] == "in-equity-delivery-v1"
    done = world.client.get(f"{PATH}/{body['evaluation_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert done["protocol_hash"] == body["protocol_hash"] and done["finished_at"]
    assert done["status"] in ("FAILED", "AWAITING_SIGN_OFF")  # never PASSED without a second person
    assert done["signed_off_by"] is None and done["simulated"] is True
    assert done["metrics"]["from"] == HELD_FROM and done["days_tested"] >= 60
    assert len(done["result_hash"]) == 64 and len(done["dataset_hash"]) == 64
    assert done["data_source"] == "SYNTHETIC" and done["plain_reason"]
    assert (done["status"] == "FAILED") == bool(done["reasons"])
    assert done["primary_value"] == done["metrics"]["return_pct"]
    assert done["baseline_value"] == done["metrics"]["benchmark_return_pct"]
    # The same key again registers nothing and runs nothing.
    asked = len(world.market.asked)
    assert asked > asked_before
    again = world.client.post(PATH, json=plan(version_id), headers=headers)
    assert again.status_code == 202 and again.json()["evaluation_id"] == body["evaluation_id"]
    assert len(world.market.asked) == asked
    other = world.client.post(PATH, json=plan(version_id, min_days=90), headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_data_a_backtest_has_read_is_not_held_out_data(world: World) -> None:
    version_id = world.ready()
    world.backtest(version_id)  # reads to June 2025
    refused = register(world, plan(version_id), expect=409)
    assert "already read prices" in refused["detail"]
    assert world.client.get(PATH, headers=world.headers(key=None)).json()["items"] == []


def test_a_version_that_was_never_backtested_cannot_be_evaluated(world: World) -> None:
    refused = register(world, plan(world.ready()), expect=409)
    assert "Backtest this strategy version first" in refused["detail"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"primary_metric": "WIN_RATE"}, "NET_RETURN, SHARPE"),
        ({"holdout_to": HELD_FROM}, "after holdout_from"),
        ({"holdout_to": "2030-01-01T00:00:00Z"}, "in the future"),
        ({"min_days": 200}, "shorter than min_days"),
    ],
)
def test_a_plan_that_cannot_be_kept_is_refused(world: World, change: dict[str, Any], said: str) -> None:  # fmt: skip
    refused = register(world, plan(backtested(world), **change), expect=422)
    assert said in refused["detail"]
    assert world.client.post(PATH, json=plan(new_id("strategy_version")), headers=world.headers()).status_code == 404  # fmt: skip
    extra = world.client.post(PATH, json=plan(new_id("strategy_version"), tenant_id=world.tenant), headers=world.headers())  # fmt: skip
    assert extra.status_code == 422


def test_once_registered_no_backtest_reads_the_period(world: World) -> None:
    version_id = backtested(world)
    register(world, plan(version_id))
    seen = len(world.market.asked)
    later = world.backtest(version_id)  # asks for prices up to June 2025
    assert later["effective_to"] == HELD_FROM
    asked = world.market.asked[seen:]
    assert asked and all(end.isoformat().startswith("2025-01-01T00:00:00") for _, _, end in asked)
    strategy = world.client.get(f"/v1/strategies/{later['strategy_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert strategy["holdout_from"] == HELD_FROM


def test_every_evaluation_is_kept_and_counted_and_versions_cannot_be_picked_on_the_period(world: World) -> None:  # fmt: skip
    strategy_id = world.strategy()["strategy_id"]
    first_version = backtested(world, strategy_id)
    first = register(world, plan(first_version))
    changed = copy.deepcopy(TREND_SPEC)
    changed["risk"] = {"stop_loss_pct": "5"}
    second_version = str(world.version(strategy_id, changed)["strategy_version_id"])
    assert world.backtest(second_version, to=TESTED_TO)["status"] == "SUCCEEDED"
    # A second version on the same held-out months would be choosing on them.
    refused = register(world, plan(second_version), expect=409)
    assert "another version" in refused["detail"]
    # The same version again is allowed, gives the same result, and is counted.
    second = register(world, plan(first_version, primary_metric="SHARPE"))
    assert second["earlier_evaluations"] == 1
    assert second["metrics"] == first["metrics"]
    listed = world.client.get(PATH, headers=world.headers(key=None)).json()
    assert listed["simulated"] is True
    assert [e["evaluation_id"] for e in listed["items"]] == sorted([first["evaluation_id"], second["evaluation_id"]], reverse=True)  # fmt: skip
    mine = world.client.get(f"{PATH}?strategy_id={strategy_id}", headers=world.headers(key=None)).json()  # fmt: skip
    assert len(mine["items"]) == 2
    none = world.client.get(f"{PATH}?strategy_id={new_id('strategy')}", headers=world.headers(key=None)).json()  # fmt: skip
    assert none["items"] == []


def test_an_evaluation_that_cannot_run_is_kept_as_failed(world: World) -> None:
    version_id = backtested(world)
    world.market.down = True
    done = register(world, plan(version_id))
    assert done["status"] == "FAILED" and done["reasons"] == ["COULD_NOT_RUN"]
    assert done["metrics"] is None and done["plain_reason"] and done["finished_at"]


@pytest.mark.req("V3-03.02")
def test_evaluations_belong_to_the_tenant_and_only_builders_register_them(world: World) -> None:
    version_id = backtested(world)
    done = register(world, plan(version_id))
    outsider = {"Authorization": f"Bearer {world.token(R.TENANT_ADMIN, tenant=world.other_tenant)}"}
    assert world.client.get(f"{PATH}/{done['evaluation_id']}", headers=outsider).status_code == 404
    assert world.client.get(PATH, headers=outsider).json()["items"] == []
    keyed = {**outsider, "Idempotency-Key": "outsider-key-00000002"}
    assert world.client.post(PATH, json=plan(version_id), headers=keyed).status_code == 404
    assert world.client.get(PATH).status_code == 401
    assert world.client.get(PATH, headers=world.headers(R.RISK_OFFICER, key=None)).status_code == 200  # fmt: skip
    assert world.client.post(PATH, json=plan(version_id), headers=world.headers(R.RISK_OFFICER)).status_code == 403  # fmt: skip
    service = world.headers(None, actor_type="SERVICE", scopes=["research:read"])
    assert world.client.post(PATH, json=plan(version_id), headers=service).status_code == 403


def protocol(**changes: Any) -> models.ExperimentProtocol:
    return models.ExperimentProtocol.model_validate(plan(new_id("strategy_version"), **changes))


@pytest.mark.parametrize(
    ("changes", "figures", "days", "reasons"),
    [
        ({}, {}, 90, []),
        ({}, {}, 59, ["TOO_SHORT"]),
        ({}, {"return_pct": "6"}, 90, ["BASELINE_STRONGER"]),  # a tie goes to the baseline
        ({"baseline": "CASH"}, {"return_pct": "6"}, 90, []),
        ({"baseline": "NO_TRADE"}, {"return_pct": "0", "net_pnl": {"amount": "0", "currency": "INR"}}, 90,
         ["NOT_PROFITABLE_AFTER_COSTS", "BASELINE_STRONGER"]),
        ({"primary_metric": "SHARPE"}, {"sharpe": None}, 90, ["UNMEASURABLE"]),
        ({"primary_metric": "SHARPE"}, {"sharpe": "0.5"}, 90, ["BASELINE_STRONGER"]),
        ({}, {"stressed_net_pnl": {"amount": "-1", "currency": "INR"}}, 90, ["COST_FRAGILE"]),
        ({}, {"stressed_net_pnl": None}, 90, ["COST_FRAGILE"]),
    ],
)  # fmt: skip
def test_the_criteria_are_fixed_and_every_one_must_hold(changes: dict[str, Any], figures: dict[str, Any], days: int, reasons: list[str]) -> None:  # fmt: skip
    assert judge(protocol(**changes), metrics(**figures), days)[0] == reasons
