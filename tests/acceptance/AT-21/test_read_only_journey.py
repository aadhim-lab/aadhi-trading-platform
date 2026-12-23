"""AT-21, the read-only journey: what someone gets without trading here at all.

The first release solves one narrow problem: check a strategy from imported history, with
its costs and its evidence. This walks that path as one person on the whole platform.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest

from .._platform import tradebook

pytestmark = pytest.mark.at("AT-21")


@pytest.mark.scenario("AT-21.07")
@pytest.mark.req("V3-01.07", "V3-01.16", "V3-34.02", "V3-00.03", "V3-06.08", "V3-33.12")
async def test_history_leads_to_evidence_without_an_order(platform: Any, organisation: Any) -> None:
    """Import a broker file, read the holding and what the trade cost, test a strategy with
    costs, have an idea judged, verify its signed record and replay it. No order, fill or
    risk reservation exists at the end, and the imported history was never tradable."""
    ws, p = organisation, platform
    who = ws.manager

    job = await p.call(
        "createImport", who, file=tradebook(10),
        data={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
    )  # fmt: skip
    await p.call("confirmImport", who, import_id=job["import_id"])
    await p.deliver()
    [holding] = (await p.call("listPositions", who, account_id=ws.imported))["items"]
    assert Decimal(holding["quantity"]) == 10
    [cost] = (await p.call("listOrderTca", who, params={"account_id": ws.imported}))["items"]
    assert cost["coverage"] == "FILL_ONLY", "a file cannot say what was intended"
    assert Decimal(cost["explicit_costs"]["total"]) > 0

    templates = await p.call("listStrategyTemplates", who)
    template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    models_of_cost = (await p.call("listCostModels", who))["items"]
    strategy = await p.call(
        "createStrategy", who,
        json={"name": "Trend", "kind": template["kind"], "spec": template["spec"]},
    )  # fmt: skip
    version = await p.call(
        "createStrategyVersion", who, strategy_id=strategy["strategy_id"],
        json={"spec": template["spec"]},
    )  # fmt: skip
    test = await p.call(
        "createBacktest", who,
        json={"strategy_version_id": version["strategy_version_id"],
              "instrument_ids": [ws.instrument], "from": "2025-01-02T00:00:00Z",
              "to": "2025-06-20T00:00:00Z", "mode": "SINGLE",
              "initial_capital": {"amount": "1000000", "currency": "INR"},
              "cost_model_version": next(
                  c["version"] for c in models_of_cost if terms["asset_class"] in c["asset_classes"])},
    )  # fmt: skip
    for _ in range(100):
        test = await p.call("getBacktest", who, backtest_id=test["backtest_id"])
        if test["status"] not in {"QUEUED", "RUNNING"}:
            break
        await asyncio.sleep(0.05)
    assert test["status"] == "SUCCEEDED" and test["simulated"] is True, test

    research = await p.service("research", ws.tenant_id)
    judged = (await p.call("submitOpportunity", research, json=await ws.opportunity()))["candidate"]
    decision = judged["decision_id"]
    export = await p.call(
        "createPassportExport", who, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
    )
    manifest = await p.call(
        "downloadPassportExportFile", who, export_id=export["export_id"],
        export_format="JSON_MANIFEST",
    )  # fmt: skip
    assert (await p.call("verifyPassportManifest", who, json=manifest))["valid"] is True
    replay = await p.call(
        "createReplay", who, json={"decision_id": decision, "replay_type": "EVIDENCE"}
    )
    replay = await p.call("getReplay", who, replay_id=replay["replay_id"])
    assert replay["status"] == "MATCHED" and replay["simulated"] is True, replay

    refused = await p.ask(
        "submitOrder", who, json=await ws.order(account_id=ws.imported, quantity="1")
    )
    assert not refused.is_success or refused.json()["state"].endswith("REJECTED"), refused.text
    assert (await p.call("listOrders", who, params={"account_id": ws.account}))["items"] == []
    [after] = (await p.call("listPositions", who, account_id=ws.imported))["items"]
    assert after["quantity"] == holding["quantity"]
    passport = await p.call("getDecisionPassport", who, decision_id=decision)
    assert passport["order_refs"] == [] and passport["fill_refs"] == []
