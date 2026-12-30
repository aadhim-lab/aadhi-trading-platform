"""Runs about an account and about a decision. Both belong to an account, so the
isolation tests can ask for them as people who may not see it."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    await p.call("listAssistantAgents", who)
    about_account = await p.call(
        "createAssistantRun", who,
        json={"agent_id": "RISK_ASSISTANT", "account_id": ws.account},
    )  # fmt: skip
    orders = await p.call("listOrders", who)
    decision = next(o["intent"]["decision_id"] for o in orders["items"])
    about_decision = await p.call(
        "createAssistantRun", who,
        json={"agent_id": "SUPPORT_EXPLAINER", "decision_id": decision},
    )  # fmt: skip
    for run in (about_account, about_decision):
        assert run["status"] == "COMPLETED" and run["simulated"] is True, run
        assert run["statements"] and run["sources"], run
        ws.own(run["run_id"])
    await p.call("getAssistantRun", who, run_id=about_account["run_id"])
    await p.call("getAssistantUsage", ws.admin)
    steps = await p.call("getNextSteps", who, params={"account_id": ws.account})
    assert steps["simulated"] is True and steps["complete"] is True, steps


WALK = Walk(
    order=120,
    run=walk,
    # Which assistants exist and whether an outside model is on: no record of anyone's.
    everyone={"listAssistantAgents"},
)
