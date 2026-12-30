"""A guided start: the manager gives an amount and an accepted loss, and the research
service tests its candidates. The manager lets the plan run by itself, the order manager
asks which strategy may buy, and the manager turns it off. No bot exists, so nothing trades."""

from __future__ import annotations

import asyncio

from .._platform import R, Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    accepted = await p.call(
        "planGuidedStart", who,
        json={"amount": {"amount": "20000", "currency": "INR"}, "max_loss_pct": "10",
              "market": "CRYPTO_SPOT"},
    )  # fmt: skip
    assert accepted["simulated"] is True and accepted["candidates_tried"] == 2, accepted
    ws.own(accepted["guided_start_id"], account=False)
    for item in accepted["candidates"]:
        ws.own(item["strategy_id"], item["strategy_version_id"], account=False)
    plan = accepted
    for _ in range(1200):
        plan = await p.call("getGuidedStartPlan", who, guided_start_id=accepted["guided_start_id"])
        if plan["status"] != "TESTING":
            break
        await asyncio.sleep(0.05)
    assert plan["status"] == "DONE" and plan["outcome"] in {"SUGGESTED", "NONE_SUITABLE"}, plan
    for item in plan["candidates"]:
        if item["backtest_id"]:
            ws.own(item["backtest_id"], account=False)
    plan_id = plan["guided_start_id"]
    mine = await p.call("listGuidedStarts", who)
    assert [item["guided_start_id"] for item in mine["items"]] == [plan_id], mine
    on = await p.call("turnOnGuidedAutopilot", who, guided_start_id=plan_id, json={"allow_practice": False})  # fmt: skip
    assert on["autopilot"]["status"] == "ON" and on["autopilot"]["simulated"] is True, on
    chosen = await p.call("getGuidedSelection", await p.service("oms", ws.tenant_id), guided_start_id=plan_id)  # fmt: skip
    assert chosen["created_by"] == plan["created_by"] and chosen["simulated"] is True, chosen
    off = await p.call("turnOffGuidedAutopilot", who, guided_start_id=plan_id)
    assert off["autopilot"]["status"] == "OFF", off


WALK = Walk(
    order=55,
    run=walk,
    everyone={"listGuidedStarts"},  # each gets their own only
    # A plan is read by its author and by those who oversee the workspace; nobody else.
    lacks={"planGuidedStart": R.RISK_OFFICER, "turnOnGuidedAutopilot": R.RISK_OFFICER},
)
