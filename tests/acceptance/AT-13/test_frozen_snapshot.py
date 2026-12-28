"""AT-13.13: what a decision was based on is frozen, and a changed copy is found."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_research.voro import forecast
from aadhi_sdk.canonical import canonical_json, sha256_hex

from .._platform import Platform, Workspace

ALL = ("CONTENT", "SIGNED_RECORD", "INPUTS", "FORECAST")


def results(frozen: dict[str, Any]) -> dict[str, str]:
    return {check["name"]: check["result"] for check in frozen["checks"]}


async def _signal(ws: Workspace) -> tuple[dict[str, Any], str]:
    """A running strategy's signal, sent by the bot runtime, and the strategy version."""
    p = ws.platform
    idea = await ws.opportunity()
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    templates = await p.call("listStrategyTemplates", ws.manager)
    template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
    version = await ws.strategy_version(template["spec"], template["kind"], "Trend, frozen")
    p.apps["research"].state.gate_passing_runs.stand_in(ws.tenant_id, version, ws.instrument)
    return {
        "account_id": ws.account, "strategy_version_id": version, "instrument_id": ws.instrument,
        "venue_id": "PAPER", "asset_class": terms["asset_class"], "side": "BUY",
        "quantity": idea["quantity"], "currency": terms["quote_currency"],
        "bar_time": idea["observation_time"], "expiry_time": idea["expiry_time"], "mode": "PAPER",
    }, version  # fmt: skip


@pytest.mark.at("AT-13")
@pytest.mark.scenario("AT-13.13")
@pytest.mark.req("V3-06.18")
async def test_what_a_decision_was_based_on_is_frozen_and_a_changed_copy_is_found(
    platform: Platform, organisation: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    research = await p.service("research", ws.tenant_id)

    async def read(candidate: dict[str, Any], caller: Any = who) -> dict[str, Any]:
        frozen: dict[str, Any] = await p.call(
            "getOpportunitySnapshot", caller, candidate_id=candidate["candidate_id"]
        )
        models.OpportunitySnapshot.model_validate(frozen)
        return frozen

    signal, version = await _signal(ws)
    answer = await p.call("submitSignal", await p.service("oms", ws.tenant_id), json=signal)
    tested = answer["candidate"]
    # Another market: priced in another currency, and declined because nothing is known of it.
    found = await p.call("listInstruments", who, params={"q": "BTCUSDT", "venue": "SIM"})
    unknown = (
        await p.call(
            "submitOpportunity", research,
            json=await ws.opportunity(
                instrument_id=found["items"][0]["instrument_id"], currency="USDT",
                asset_class="CRYPTO_SPOT", forecast_range=None, confidence=None,
                feature_snapshot_id="the strategy's own data",
            ),
        )
    )["candidate"]  # fmt: skip
    assert unknown["decision_code"] == "NO_TRADE" and unknown["quote"]["bid"]

    # What was known, when, and by which versions the candidate was scored.
    before = await read(tested)
    copy, trades = before["snapshot"], before["tested_trades"]
    assert results(before) == dict.fromkeys(ALL, "PASSED") and before["intact"] is True
    assert before["feature_snapshot_id"] == f"features:{sha256_hex(copy)}"
    assert copy["inputs"]["quote"] == tested["quote"]
    assert copy["inputs"]["forecast_range"] == tested["forecast_range"]
    seen, priced, known = (
        datetime.fromisoformat(moment)
        for moment in (copy["observed_at"], copy["inputs"]["quote"]["as_of"], copy["known_at"])
    )
    assert max(seen, priced) <= known, "nothing in it is from later"
    assert (copy["policy"]["version"], copy["cost_schedule_version"]) == (
        tested["policy_version"], tested["assumptions_id"],
    )  # fmt: skip
    assert Decimal(copy["policy"]["min_confidence"]) > 0
    assert (trades["strategy_version_id"], len(trades["trades"])) == (version, 40)
    assert copy["dataset_hash"] == trades["dataset_hash"] and copy["forecast_rule"]["version"]
    assert before["simulated"] is True and before.get("sharing_notice") is None

    other = await read(unknown)
    assert results(other) == {**dict.fromkeys(ALL, "PASSED"), "FORECAST": "NOT_APPLICABLE"}
    assert other["snapshot"]["source_snapshot_ref"] == "the strategy's own data"
    assert {a["field"] for a in other["snapshot"]["missing"]} == {
        "forecast_range", "confidence", "tested_trades",
        "fx_quote",  # a trade in dollars for an account in rupees, with no rate recorded
    }  # fmt: skip

    # The signed record of each decision names its copy.
    for candidate, frozen in ((tested, before), (unknown, other)):
        passport = await p.call("getDecisionPassport", who, decision_id=candidate["decision_id"])
        assert passport["snapshot_refs"] == [frozen["feature_snapshot_id"]]

    # The market moves on and the strategy gets other test results: the copy stays the same.
    p.advance(seconds=3600)
    p.apps["research"].state.gate_passing_runs.stand_in(ws.tenant_id, version, ws.instrument)
    assert await read(tested) == before
    assert await read(tested, ws.officer) == before

    # A later release has another forecast rule: the copy still says which one was used, and is
    # not called changed for it.
    with monkeypatch.context() as later:
        later.setattr(forecast, "MIN_TRADES", 50)
        later.setattr(forecast, "RULE", {**forecast.RULE, "version": "next", "min_trades": 50})
        moved = await read(tested)
        assert moved["snapshot"] == copy and moved["intact"] is True
        assert results(moved) == {**results(before), "FORECAST": "NOT_APPLICABLE"}

    # A colleague without the account and another organisation see nothing of it.
    colleague = await p.member(ws.admin, models.Role.RESEARCHER)
    outsider = await Workspace.create(p)
    for caller in (colleague, outsider.manager):
        denied = await p.ask("getOpportunitySnapshot", caller, candidate_id=tested["candidate_id"])
        assert denied.status_code in {403, 404}
    p.down.add("passport")
    away = await p.ask("getOpportunitySnapshot", who, candidate_id=tested["candidate_id"])
    assert away.status_code == 503, "it is never called unchanged without the signed record"
    p.down.clear()

    # Nobody changes a row, the administrator of the database included.
    row = [ws.tenant_id, before["feature_snapshot_id"].removeprefix("features:")]
    for statement in ("UPDATE research.voro_frozen SET content = '{}'", "DELETE FROM research.voro_frozen"):  # fmt: skip
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
            p.sql(f"{statement} WHERE tenant_id = %s AND content_hash = %s", row)
    # Somebody who can write to every table of the service stores a better-looking copy under
    # its own right hash and points the opportunity at it. The signed record gives it away.
    forged = json.loads(json.dumps(copy))
    forged["inputs"]["confidence"] = "0.99"
    name = sha256_hex(forged)
    p.sql(
        "INSERT INTO research.voro_frozen (tenant_id, content_hash, content) VALUES (%s, %s, %s)",
        [ws.tenant_id, name, canonical_json(forged)],
    )
    p.sql(
        "UPDATE research.voro_candidates SET record = replace(record, %s, %s) "
        "WHERE tenant_id = %s AND candidate_id = %s",
        [before["feature_snapshot_id"], f"features:{name}", ws.tenant_id, tested["candidate_id"]],
    )
    after = await read(tested)
    assert after["intact"] is False
    assert results(after) == {
        "CONTENT": "PASSED", "SIGNED_RECORD": "FAILED", "INPUTS": "FAILED", "FORECAST": "FAILED",
    }  # fmt: skip
    assert "confidence" in next(c["detail"] for c in after["checks"] if c["name"] == "INPUTS")
