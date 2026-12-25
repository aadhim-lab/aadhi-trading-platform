"""AT-13.10 and AT-13.11: which idea a candidate is, and how it is announced.

All services run together; the candidates are submitted as the strategy runtime does.
"""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_sdk.events import parse_event

from .._platform import Platform, Workspace

pytestmark = pytest.mark.at("AT-13")

DOWN = {"side": "SELL", "forecast": ("0.95", "0.97", "1.005")}


def _announced(p: Platform, ws: Workspace) -> list[dict[str, Any]]:
    """The research service's announcements about this organisation, in order."""
    rows = p.sql(
        "SELECT topic, envelope FROM research.outbox WHERE tenant_id = %s ORDER BY position",
        [ws.tenant_id],
    )
    return [
        envelope for topic, envelope in rows
        if topic.startswith(("opportunity.", "validation.", "decision."))
    ]  # fmt: skip


@pytest.mark.scenario("AT-13.10")
@pytest.mark.req("V3-09.16", "V3-06.18")
async def test_a_signal_is_one_candidate_however_often_it_is_seen(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    research = await p.service("research", ws.tenant_id)

    async def submit(**fields: Any) -> dict[str, Any]:
        body = await ws.opportunity(**fields)
        answer: dict[str, Any] = await p.call("submitOpportunity", research, json=body)
        return answer

    signal = {"source_signal_id": "signal-1", "feature_snapshot_id": "snapshot-2026-12-25"}
    first = await submit(**signal)
    found = first["candidate"]
    assert found["candidate_id"].startswith("cnd_") and first["duplicate"] is False
    # What was seen, where, by which strategy version, what it expects and on which data.
    assert (found["instrument_ids"], found["venue_ids"]) == ([ws.instrument], ["PAPER"])
    assert (found["strategy_version"], found["side"]) == ("momentum@3", "BUY")
    assert found["forecast_range"]["expected"] and found["forecast_range"]["horizon_seconds"]
    frozen = await p.call("getOpportunitySnapshot", ws.manager, candidate_id=found["candidate_id"])
    assert found["feature_snapshot_id"] == frozen["feature_snapshot_id"]
    assert frozen["snapshot"]["source_snapshot_ref"] == signal["feature_snapshot_id"]
    assert found["quote"]["as_of"] <= found["expiry_time"] and found["assumptions_id"]

    # Seen again: later, at another price, on another venue. Then once the service was away.
    p.advance(seconds=20)
    for again in ({}, {"venue_id": "NSE"}, {"confidence": "0.10"}):
        repeat = await submit(**signal, **again)
        assert repeat["duplicate"] is True and repeat["candidate"] == found
    p.down.add("passport")
    broken = await p.ask(
        "submitOpportunity", research, json=await ws.opportunity(source_signal_id="signal-2")
    )
    assert broken.status_code == 503
    p.down.clear()
    second = (await submit(source_signal_id="signal-2"))["candidate"]

    # Another idea is another candidate, though it carries the same signal's name.
    others = [
        (await submit(**signal, **change))["candidate"]
        for change in (DOWN, {"strategy_version": "momentum@4"})
    ]
    listed = (await p.call("listOpportunities", ws.manager))["items"]
    expected = [c["candidate_id"] for c in (found, second, *others)]
    assert len(set(expected)) == 4
    assert sorted(c["candidate_id"] for c in listed) == sorted(expected)
    assert len({c["decision_id"] for c in listed}) == 4
    [(recorded,)] = p.sql(
        "SELECT count(*) FROM passport.passport_events "
        "WHERE tenant_id = %s AND event_type = 'CANDIDATE_ADMITTED'",
        [ws.tenant_id],
    )
    assert recorded == 4


@pytest.mark.scenario("AT-13.11")
@pytest.mark.req("V3-13.21", "V3-06.18")
async def test_what_voro_decided_is_announced_once_and_orders_nothing(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    research = await p.service("research", ws.tenant_id)
    decided = []
    for number, fields in enumerate(
        ({}, {"confidence": "0.10"}, {"eligibility_status": "INELIGIBLE"}, {"confidence": None})
    ):
        body = await ws.opportunity(source_signal_id=f"signal-{number}", **fields)
        for _ in range(2):  # a request is repeated when its answer is lost
            answer = await p.call("submitOpportunity", research, json=body)
        decided.append(answer)
    codes = [a["candidate"]["decision_code"] for a in decided]
    assert codes == ["PROPOSED", "NO_TRADE", "REJECTED", "NO_TRADE"]

    told = _announced(p, ws)
    by_decision: dict[str, list[dict[str, Any]]] = {}
    for envelope in told:
        event, _ = parse_event(envelope)  # it has the envelope and payload its topic promises
        assert event.tenant_id == ws.tenant_id and envelope["schema_version"]
        by_decision.setdefault(envelope["correlation_id"], []).append(envelope)
    assert len({e["event_id"] for e in told}) == len(told) == 4 + 4 + 3
    for answer in decided:
        candidate = answer["candidate"]
        events = by_decision[candidate["decision_id"]]
        kinds = [e["event_type"] for e in events]
        assert kinds == ["opportunity.candidate/v1", "validation.attested/v1"] + (
            [] if candidate["decision_code"] == "PROPOSED" else ["decision.abstained/v1"]
        )
        assert events[0]["payload"]["candidate_hash"] == candidate["candidate_hash"]
        assert events[1]["payload"]["candidate_hash"] == candidate["candidate_hash"]
        for event in (events[0], *events[2:]):
            assert event["payload"]["reason_codes"] == candidate["reason_codes"] != []
            assert event["payload"]["simulated"] is event["simulated"] is True

    # A proposal is only that: after every service has worked, there is no order from it.
    for _ in range(3):
        await p.deliver()
    assert (await p.call("listOrders", ws.manager))["items"] == []
    assert not [key for key in p.venue._books if key[0] == ws.account]
    [(held,)] = p.sql("SELECT count(*) FROM risk.risk_decisions WHERE tenant_id = %s", [ws.tenant_id])  # fmt: skip
    assert held == 0
