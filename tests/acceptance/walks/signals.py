"""What a running strategy decided, sent to VORO by the bot runtime (WP-10)."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p = ws.platform
    idea = await ws.opportunity()
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    templates = await p.call("listStrategyTemplates", ws.manager)
    template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
    version = await ws.strategy_version(template["spec"], template["kind"], "Trend, signalled")
    # A gate-passing run is stood in for this version: see services/research.py.
    p.apps["research"].state.gate_passing_runs.stand_in(ws.tenant_id, version, ws.instrument)
    shown = await p.call(
        "submitSignal", await p.service("oms", ws.tenant_id),
        json={
            "account_id": ws.account, "strategy_version_id": version,
            "instrument_id": ws.instrument, "venue_id": "PAPER",
            "asset_class": terms["asset_class"], "side": "BUY",
            "quantity": idea["quantity"], "currency": terms["quote_currency"],
            "bar_time": idea["observation_time"], "expiry_time": idea["expiry_time"],
            "mode": "PAPER",
        },
    )  # fmt: skip
    candidate = shown["candidate"]
    assert candidate["calibration_ref"] and shown["simulated"] is True, shown
    ws.own(candidate["candidate_id"], candidate["decision_id"])


WALK = Walk(order=65, run=walk, keeps_own_copy={"submitSignal"})
