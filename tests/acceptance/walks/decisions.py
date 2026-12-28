"""Opportunities, their signed records, exports and replays."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    research = await p.service("research", ws.tenant_id)
    evidence = await p.call("submitOpportunity", research, json=await ws.opportunity())
    candidate = evidence["candidate"]
    decision = candidate["decision_id"]
    ws.own(candidate["candidate_id"], decision)
    await p.call("listOpportunities", who)
    await p.call("getOpportunityEvidence", who, candidate_id=candidate["candidate_id"])
    frozen = await p.call("getOpportunitySnapshot", who, candidate_id=candidate["candidate_id"])
    assert frozen["intact"] is True and frozen["simulated"] is True
    counts = await p.call("getOpportunityIntake", ws.officer)
    assert counts["reconciled"] is True and counts["simulated"] is True
    passport = await p.call("getDecisionPassport", who, decision_id=decision)
    assert passport["simulated"] is True
    await p.call("getDecisionTimeline", who, decision_id=decision)
    export = await p.call(
        "createPassportExport", who, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
    )
    ws.own(export["export_id"])
    await p.call("getPassportExport", who, export_id=export["export_id"])
    manifest = await p.call(
        "downloadPassportExportFile", who, export_id=export["export_id"],
        export_format="JSON_MANIFEST",
    )  # fmt: skip
    assert (await p.call("verifyPassportManifest", who, json=manifest))["valid"] is True
    replayed = await p.call(
        "createReplay", who, json={"decision_id": decision, "replay_type": "EVIDENCE"}
    )
    ws.own(replayed["replay_id"])
    await p.call("getReplay", who, replay_id=replayed["replay_id"])
    report = await p.call("downloadReplayReport", who, replay_id=replayed["replay_id"])
    assert b"HYPOTHETICAL" in report.content and b"ACTUAL" in report.content
    alternative = {"kind": "NO_TRADE"}
    what_if = await p.call(
        "createReplay",
        who,
        json={
            "decision_id": decision,
            "replay_type": "COUNTERFACTUAL",
            "alternative": alternative,
        },
    )
    assert what_if["counterfactual"]["simulated"] is True
    ws.own(what_if["replay_id"])
    # An idea that is dropped at once: both events are recorded in one step.
    first = ws.candidate(await ws.intent())
    first["payload"]["strategy_version"] = "dropped-idea@1"
    dropped = {"decision_code": "NO_TRADE", "reason_codes": ["COST_EXCEEDS_EDGE"]}
    last = {**first, "event_type": "DECISION_MADE", "payload": dropped}
    both = await p.call("appendPassportEventBatch", research, json={"events": [first, last]})
    assert [e["event_type"] for e in both["events"]] == ["CANDIDATE_ADMITTED", "DECISION_MADE"]
    ws.own(first["decision_id"])


WALK = Walk(
    order=60,
    run=walk,
    everyone={"listOpportunities", "verifyPassportManifest"},
    keeps_own_copy={"submitOpportunity", "appendPassportEvent", "appendPassportEventBatch"},
    carries_tenant={"appendPassportEvent", "appendPassportEventBatch"},
    stateless={"verifyPassportManifest"},
)
