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


WALK = Walk(
    order=60,
    run=walk,
    everyone={"listOpportunities", "verifyPassportManifest"},
    keeps_own_copy={"submitOpportunity", "appendPassportEvent"},
    carries_tenant={"appendPassportEvent"},
    stateless={"verifyPassportManifest"},
)
