"""AT-01.15 and AT-01.16: what a researcher and a risk officer may do, and where it ends.

Every refusal is of a request that is accepted when somebody with the right role sends it.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from aadhi_contracts import models

from .._platform import Caller, Platform, Workspace

R = models.Role
CONTRACT = Path(__file__).parents[3] / "packages/contracts/dist/openapi.json"


async def _template(p: Platform, who: Caller) -> tuple[str, dict[str, Any]]:
    found = (await p.call("listStrategyTemplates", who))["items"]
    template = next(t for t in found if t["kind"] == "TREND_FOLLOWING")
    return template["kind"], template["spec"]


async def _refused(p: Platform, who: Caller, operation: str, **request: Any) -> None:
    answer = await p.ask(operation, who, **request)
    assert answer.status_code in {403, 404}, f"{operation}: {answer.status_code} {answer.text}"
    assert answer.headers["content-type"].startswith("application/problem+json")


def _operations_answering_a_secret() -> set[str]:
    """The operations of the whole contract with a secret, key, password or token anywhere in
    an answer. Counts of a language model's tokens are not that."""
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    secret = re.compile(r"secret|credential|password|passphrase|api_?key|private|(access|refresh|mfa|invitation|request|session|sign_in)_token$", re.I)  # fmt: skip

    def found(node: Any, seen: frozenset[str]) -> bool:
        if isinstance(node, list):
            return any(found(value, seen) for value in node)
        if not isinstance(node, dict):
            return False
        if (ref := node.get("$ref")) is not None:
            target: Any = contract
            for step in ref[2:].split("/"):
                target = target[step]
            return ref not in seen and found(target, seen | {ref})
        fields = node.get("properties")
        if isinstance(fields, dict) and any(secret.search(name) for name in fields):
            return True
        return any(found(value, seen) for value in node.values())

    return {
        operation["operationId"]
        for path in contract["paths"].values()
        for operation in path.values()
        if isinstance(operation, dict) and found(operation.get("responses"), frozenset())
    }


@pytest.mark.scenario("AT-01.15")
@pytest.mark.req("V3-03.02")
async def test_a_researcher_builds_and_tests_and_approves_nothing(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    researcher = await p.member(ws.admin, R.RESEARCHER)
    kind, spec = await _template(p, researcher)
    made = await p.call(
        "createStrategy", researcher, json={"name": "Trend", "kind": kind, "spec": spec}
    )
    version = await p.call(
        "createStrategyVersion", researcher, strategy_id=made["strategy_id"], json={"spec": spec}
    )
    terms = await p.call("getInstrument", researcher, instrument_id=ws.instrument)
    costs = (await p.call("listCostModels", researcher))["items"]
    model = next(c["version"] for c in costs if terms["asset_class"] in c["asset_classes"])
    test = await p.call(
        "createBacktest", researcher,
        json={"strategy_version_id": version["strategy_version_id"],
              "instrument_ids": [ws.instrument], "from": "2025-01-02T00:00:00Z",
              "to": "2025-06-20T00:00:00Z", "mode": "SINGLE",
              "initial_capital": {"amount": "1000000", "currency": "INR"},
              "cost_model_version": model},
    )  # fmt: skip
    for _ in range(200):
        test = await p.call("getBacktest", researcher, backtest_id=test["backtest_id"])
        if test["status"] not in {"QUEUED", "RUNNING"}:
            break
        await asyncio.sleep(0.05)
    assert test["status"] == "SUCCEEDED" and test["simulated"] is True

    # Its own work is approved by somebody else, and so is every permission to trade it.
    approval = {"spec_hash": version["spec_hash"], "decision": "APPROVE"}
    wanted = {
        "account_id": ws.account, "strategy_version_ids": [version["strategy_version_id"]],
        "instrument_ids": [ws.instrument], "mode": "PAPER",
        "max_capital": {"amount": "50000", "currency": "INR"},
        "max_loss": {"amount": "5000", "currency": "INR"},
        "expires_at": p.market_clock().replace(year=p.market_clock().year + 1).isoformat(),
    }  # fmt: skip
    mandate = await p.call("createMandate", ws.manager, json=wanted)
    policy = (await p.call("getRiskPolicy", ws.officer, account_id=ws.account))["limits"]
    order = await ws.order()
    chosen = {"strategy_version_id": version["strategy_version_id"]}
    await _refused(p, researcher, "decideStrategyVersion", json=approval, **chosen)
    await _refused(p, researcher, "approveMandate", mandate_id=mandate["mandate_id"])
    await _refused(p, researcher, "submitOrder", json=order)
    await _refused(
        p, researcher, "updateRiskPolicy", account_id=ws.account, json=policy,
        headers={"If-Match": '"1"'},
    )  # fmt: skip
    seen = await p.call("listMandates", ws.manager)
    assert [m["status"] for m in seen["items"]] == ["PROPOSED"]
    assert (await p.call("listOrders", ws.manager))["items"] == []

    # No broker's secret can be read, by a researcher or anyone: the only operations whose
    # answers have a place for a secret are those of signing in, and no broker is connected.
    assert _operations_answering_a_secret() == {
        "signIn", "verifyMfa", "refreshSession", "startTotpEnrolment", "confirmTotpEnrolment",
        "createInvitation", "issueServiceToken",
        "startOrganizationSignIn", "finishOrganizationSignIn",
    }  # fmt: skip
    connect = await p.ask(
        "createConnection", researcher, json={"broker": "ANY", "scopes": ["READ_FUNDS"]}
    )
    assert connect.status_code in {403, 404}, connect.text

    await p.call("decideStrategyVersion", ws.officer, json=approval, **chosen)
    await p.call("approveMandate", ws.officer, mandate_id=mandate["mandate_id"])
    assert (await p.call("submitOrder", ws.manager, json=order))["state"] == "FILLED"


@pytest.mark.scenario("AT-01.16")
@pytest.mark.req("V3-03.05")
async def test_a_risk_officer_limits_approves_and_halts_and_never_trades(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, officer = platform, organisation, organisation.officer
    kind, spec = await _template(p, ws.manager)
    version = await ws.strategy_version(spec, kind, "Trend")  # the officer approves it
    mandate = await ws.mandate(version)  # and the mandate the manager proposed
    seen = (await p.call("listMandates", ws.manager))["items"]
    assert [m["status"] for m in seen] == ["APPROVED"]

    # Ways to trade. The officer sees the account, and may start none of them.
    resting = await ws.resting_order()
    assert (await p.call("getOrder", officer, order_id=resting["order_id"]))["state"] == "WORKING"
    bot = await ws.bot(version, mandate)
    await _refused(p, officer, "submitOrder", json=await ws.order())
    await _refused(
        p, officer, "replaceOrder", order_id=resting["order_id"],
        json={"quantity": resting["intent"]["quantity"]},
    )  # fmt: skip
    await _refused(p, officer, "controlBot", bot_id=bot, action="start")
    await _refused(p, officer, "submitOpportunity", json=await ws.opportunity())
    await _refused(p, officer, "reserveRisk", json=await ws.intent())

    # A lower limit holds for the next order.
    limits = (await p.call("getRiskPolicy", officer, account_id=ws.account))["limits"]
    limits["max_order_notional"] = {**limits["max_order_notional"], "amount": "1"}
    await p.call(
        "updateRiskPolicy", officer, account_id=ws.account, json=limits, headers={"If-Match": '"1"'}
    )
    over = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert (over["state"], over["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])
    # A halt stops the account, and what rested in the market is cancelled.
    await ws.halt(officer)
    halted = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert "HALTED" in halted["reason_codes"]
    await p.deliver()
    assert (await p.call("getOrder", officer, order_id=resting["order_id"]))["state"] == "CANCELED"
    assert (await p.call("listPositions", ws.manager, account_id=ws.account))["items"] == []
