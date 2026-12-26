"""Strategies and backtests."""

from __future__ import annotations

import asyncio

from .._platform import R, Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    templates = await p.call("listStrategyTemplates", who)
    template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    costs = await p.call("listCostModels", who)
    cost_model = next(
        c["version"] for c in costs["items"] if terms["asset_class"] in c["asset_classes"]
    )
    spec = template["spec"]
    checked = await p.call("previewStrategy", who, json={"kind": template["kind"], "spec": spec})
    assert checked["valid"] is True, checked
    strategies = []
    for name in ("Trend", "Trend, second"):
        made = await p.call(
            "createStrategy", who, json={"name": name, "kind": template["kind"], "spec": spec}
        )
        strategies.append(made["strategy_id"])
    ws.twins[strategies[0]] = strategies[1]
    ws.own(*strategies, account=False)
    version = await p.call(
        "createStrategyVersion", who, strategy_id=strategies[0], json={"spec": spec}
    )
    # The research service had the version signed when it was saved. Asked by hand once more, so
    # that the isolation tests have the request to replay.
    names = ("strategy_version_id", "strategy_id", "spec_hash", "sdk_version", "created_by", "created_at")  # fmt: skip
    signed = await p.call(
        "signStrategyVersion", await p.service("research", ws.tenant_id),
        json={**{name: version[name] for name in names}, "simulated": True},
    )  # fmt: skip
    assert signed["decision_id"] == version["strategy_version_id"] and signed["sequence"] == 0
    queued = await p.call(
        "createBacktest", who,
        json={"strategy_version_id": version["strategy_version_id"],
              "instrument_ids": [ws.instrument], "from": "2025-01-02T00:00:00Z",
              "to": "2025-06-20T00:00:00Z", "mode": "SINGLE",
              "initial_capital": {"amount": "1000000", "currency": "INR"},
              "cost_model_version": cost_model},
    )  # fmt: skip
    ws.own(version["strategy_version_id"], queued["backtest_id"], account=False)
    await p.call("getStrategyVersion", who, strategy_version_id=version["strategy_version_id"])
    done = queued
    for _ in range(100):
        done = await p.call("getBacktest", who, backtest_id=queued["backtest_id"])
        if done["status"] not in {"QUEUED", "RUNNING"}:
            break
        await asyncio.sleep(0.05)
    assert done["status"] == "SUCCEEDED", done
    await p.call("getBacktestEquityCurve", who, backtest_id=queued["backtest_id"])
    await p.call("getBacktestTrades", who, backtest_id=queued["backtest_id"])
    # Two locked evaluations of the version, on months no backtest has read.
    plan = {
        "strategy_version_id": version["strategy_version_id"], "baseline": "BUY_AND_HOLD",
        "primary_metric": "NET_RETURN", "holdout_from": "2025-06-20T00:00:00Z",
        "holdout_to": "2025-09-20T00:00:00Z", "min_days": 30,
    }  # fmt: skip
    judged = [(await p.call("createEvaluation", who, json=plan))["evaluation_id"] for _ in range(2)]  # fmt: skip
    ws.twins[judged[0]] = judged[1]
    ws.own(*judged, account=False)
    for evaluation_id in judged:
        for _ in range(100):
            seen = await p.call("getEvaluation", who, evaluation_id=evaluation_id)
            if seen["status"] not in {"REGISTERED", "RUNNING"}:
                break
            await asyncio.sleep(0.05)
        assert seen["status"] in {"FAILED", "AWAITING_SIGN_OFF"}, seen
    await p.call("listEvaluations", who)
    # A second version with another stop, set against the first for a reviewer.
    changed = await p.call(
        "createStrategyVersion", who, strategy_id=strategies[0],
        json={"spec": {**spec, "risk": {"stop_loss_pct": "7.5"}}},
    )  # fmt: skip
    ws.own(changed["strategy_version_id"], account=False)
    compared = await p.call(
        "compareStrategyVersions", who, strategy_id=strategies[0],
        params={"from_version_id": version["strategy_version_id"],
                "to_version_id": changed["strategy_version_id"]},
    )  # fmt: skip
    assert compared["simulated"] is True and compared["changes"], compared
    for name in ("listStrategies", "listBacktests"):
        await p.call(name, who)
    await p.call("getStrategy", who, strategy_id=strategies[0])
    # The officer, a second person, approves both versions; then the first is made current again.
    for held in (version, changed):
        await p.call(
            "decideStrategyVersion", ws.officer, strategy_version_id=held["strategy_version_id"],
            json={"spec_hash": held["spec_hash"], "decision": "APPROVE"},
        )  # fmt: skip
    back = await p.call(
        "rollBackStrategy", who, strategy_id=strategies[0],
        json={"strategy_version_id": version["strategy_version_id"], "spec_hash": version["spec_hash"]},
    )  # fmt: skip
    assert back["current_version_id"] == version["strategy_version_id"], back
    await p.call("suspendStrategy", who, strategy_id=strategies[0])


WALK = Walk(
    order=50,
    run=walk,
    # A record of a version of another workspace would be one in the caller's own.
    keeps_own_copy={"signStrategyVersion"},
    # Strategies and backtests belong to the whole workspace, not to an account.
    everyone={
        "listStrategyTemplates",
        "listCostModels",
        "previewStrategy",
        "listStrategies",
        "getStrategy",
        "getStrategyVersion",
        "listBacktests",
        "getBacktest",
        "getBacktestEquityCurve",
        "getBacktestTrades",
        "listEvaluations",
        "getEvaluation",
        "compareStrategyVersions",
    },
    lacks={
        "createStrategy": R.RISK_OFFICER,
        "createStrategyVersion": R.RISK_OFFICER,
        "createBacktest": R.RISK_OFFICER,
        "createEvaluation": R.RISK_OFFICER,
    },
)
