"""AT-13.16 on the whole platform: a bot's signal is costed in the currency the account was
opened in, at the rate the ledger holds for it, whatever the sender says."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from .._platform import Platform, Workspace


@pytest.mark.scenario("AT-13.16")
@pytest.mark.req("V3-09.17")
async def test_a_signal_is_costed_in_the_currency_of_the_account(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    bots = await p.service("oms", ws.tenant_id)
    found = await p.call("listInstruments", who, params={"q": "BTCUSDT", "venue": "SIM"})
    abroad = found["items"][0]
    assert abroad["quote_currency"] == "USDT"
    home = await p.call("getInstrument", who, instrument_id=ws.instrument)
    version = new_id("strategy_version")
    runs = p.apps["research"].state.gate_passing_runs

    def stamp(moment: datetime) -> str:
        return moment.isoformat().replace("+00:00", "Z")

    def signal(listed: dict[str, Any], **fields: Any) -> dict[str, Any]:
        runs.stand_in(ws.tenant_id, version, listed["instrument_id"])
        now = p.market_clock()
        return {
            "account_id": ws.account, "strategy_version_id": version,
            "instrument_id": listed["instrument_id"], "venue_id": "PAPER",
            "asset_class": listed["asset_class"], "side": "BUY",
            "quantity": str(100 * Decimal(listed["min_quantity"])),
            "currency": listed["quote_currency"], "bar_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER", **fields,
        }  # fmt: skip

    async def told(listed: dict[str, Any], **fields: Any) -> dict[str, Any]:
        answer = await p.call("submitSignal", bots, json=signal(listed, **fields))
        return dict(answer["candidate"])

    def conversion(candidate: dict[str, Any]) -> dict[str, Any]:
        return next(dict(c) for c in candidate["cost_coverage"] if c["component"] == "FX")

    async def rate(value: str, as_of: datetime) -> str:
        kept = await p.call(
            "recordFxRate", who, account_id=ws.account,
            json={"from_currency": "USDT", "rate": value, "as_of": stamp(as_of), "origin": "SIMULATED"},
        )  # fmt: skip
        ws.own(kept["fx_rate_id"])
        return str(kept["fx_rate_id"])

    # The account was opened in rupees. A trade in rupees converts nothing, and says so.
    same = await told(home)
    assert same["settlement_currency"] == "INR" and Decimal(same["cost_breakdown"]["fx"]) == 0
    assert (conversion(same)["applies"], conversion(same)["reason"]) == (False, "SETTLES_IN_THE_SAME_CURRENCY")  # fmt: skip

    # A trade in dollars with no rate recorded: no estimate and no trade, never "the same".
    unpriced = await told(abroad)
    assert unpriced["settlement_currency"] == "INR" and unpriced.get("cost_breakdown") is None
    assert (unpriced["decision_code"], unpriced["reason_codes"]) == ("NO_TRADE", ["INCOMPLETE_EVIDENCE"])  # fmt: skip
    assert "fx_quote" in [a["field"] for a in unpriced["absences"]]

    # With a rate the conversion is charged, inside the total, and the record names the rate.
    now = p.market_clock()
    used = await rate("83", now - timedelta(hours=2))
    priced = await told(abroad, signal_id="with-a-rate")
    costs = priced["cost_breakdown"]
    assert Decimal(costs["fx"]) > 0
    assert (conversion(priced)["applies"], conversion(priced)["reason"]) == (True, "SETTLES_IN_ANOTHER_CURRENCY")  # fmt: skip
    parts = [v for k, v in costs.items() if k not in ("total", "currency", "fee_schedule_version") and v is not None]  # fmt: skip
    assert sum(Decimal(v) for v in parts) == Decimal(costs["total"])
    assert Decimal(priced["net_edge"]["amount"]) == Decimal(priced["gross_edge"]["amount"]) - Decimal(costs["total"])  # fmt: skip
    assert (priced["fx_quote"]["fx_rate_id"], priced["fx_quote"]["origin"]) == (used, "SIMULATED")
    assert priced["simulated"] is True
    # The signed decision is re-made from its own record, conversion and all.
    replayed = await p.call(
        "createReplay", who, json={"decision_id": priced["decision_id"], "replay_type": "EVIDENCE"}
    )
    models.ScenarioJob.model_validate(replayed)
    assert (replayed["status"], replayed["differences"]) == ("MATCHED", [])

    # The sender has no say: not in a signal, and not where the field exists.
    refused = await p.ask("submitSignal", bots, json=signal(abroad, settlement_currency="USDT"))
    assert refused.status_code == 422
    claimed = await p.call(
        "submitOpportunity", await p.service("research", ws.tenant_id),
        json=await ws.opportunity(settlement_currency="USDT"),
    )  # fmt: skip
    assert claimed["candidate"]["settlement_currency"] == "INR"

    # An account the ledger does not know has no currency, and so no estimate.
    unknown = await told(home, account_id=new_id("account"), signal_id="unknown-account")
    assert unknown.get("cost_breakdown") is None and unknown["decision_code"] == "NO_TRADE"
    assert "settlement_currency" in [a["field"] for a in unknown["absences"]]
    # And while the ledger is away nothing is decided at all.
    before = len((await p.call("listOpportunities", who))["items"])
    p.down.add("ledger")
    away = await p.ask("submitSignal", bots, json=signal(home, signal_id="ledger-away"))
    p.down.clear()
    assert (away.status_code, away.json()["reason_codes"]) == (503, ["LEDGER_UNAVAILABLE"])
    assert len((await p.call("listOpportunities", who))["items"]) == before
