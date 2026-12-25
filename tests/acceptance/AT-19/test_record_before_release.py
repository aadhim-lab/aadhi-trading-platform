"""AT-19, Passport: the signed record comes first, and without it nothing is released."""

from __future__ import annotations

import json
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing
from aadhi_passport.verifier import verify_manifest

pytestmark = [pytest.mark.at("AT-19"), pytest.mark.req("V3-27.01")]


def record_of(platform: Any, decision: str) -> list[dict[str, Any]]:
    """The signed events stored for a decision at this moment."""
    rows = platform.sql(
        "SELECT event FROM passport.passport_events WHERE decision_id = %s ORDER BY sequence",
        [decision],
    )
    return [json.loads(row[0]) for row in rows]


@pytest.mark.scenario("AT-19.01")
async def test_every_candidate_is_recorded_before_anything_is_released(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VORO proposes one candidate, finds one not worth its cost and refuses one that is
    not eligible. A person places one order risk approves and one it rejects, and an order
    for the proposed candidate. At the moment the venue receives an order, its record
    already holds risk's signed approval. Afterwards every candidate and every order of
    the organisation, whatever became of it, has a Passport that verifies."""
    ws = organisation
    research = await platform.service("research", ws.tenant_id)
    at_venue: dict[str, list[dict[str, Any]]] = {}
    take = platform.venue.submit

    async def submit(order: models.Order) -> models.Order:
        at_venue[order.order_id] = record_of(platform, order.intent.decision_id)
        return await take(order)

    monkeypatch.setattr(platform.venue, "submit", submit)

    outcomes = {}
    for name, fields in (
        ("proposed", {}),
        ("no trade", {"forecast": ("0.99", "1.0001", "1.001")}),
        ("rejected", {"eligibility_status": "INELIGIBLE"}),
    ):
        answer = await platform.call(
            "submitOpportunity", research, json=await ws.opportunity(**fields)
        )
        outcomes[name] = answer["candidate"]
    assert {n: c["decision_code"] for n, c in outcomes.items()} == {
        "proposed": "PROPOSED", "no trade": "NO_TRADE", "rejected": "REJECTED",
    }  # fmt: skip
    assert at_venue == {}, "a candidate is not an order"

    async def place(**fields: Any) -> dict[str, Any]:
        order: dict[str, Any] = await platform.call(
            "submitOrder", ws.manager, json=await ws.order(**fields)
        )
        return order

    by_hand = await place()
    too_large = await place(quantity="1000000")
    from_candidate = await place(decision_id=outcomes["proposed"]["decision_id"])
    assert [o["state"] for o in (by_hand, too_large, from_candidate)] == [
        "FILLED", "RISK_REJECTED", "FILLED",
    ]  # fmt: skip
    assert set(at_venue) == {by_hand["order_id"], from_candidate["order_id"]}
    for events in at_venue.values():
        assert events[0]["event_type"] == "CANDIDATE_ADMITTED"
        final = events[-1]
        assert final["event_type"] == "DECISION_MADE" and final["signature"]
        assert final["payload"]["decision_code"] == "APPROVED"

    await platform.deliver()
    ring = KeyRing.from_wire(await platform.call("listPassportKeys", None))
    decisions = {
        row[0]
        for row in platform.sql(
            "SELECT decision_id FROM oms.orders WHERE tenant_id = %(t)s "
            "UNION SELECT record::jsonb->'candidate'->>'decision_id' FROM research.voro_candidates WHERE tenant_id = %(t)s",
            {"t": ws.tenant_id},
        )
    }
    assert len(decisions) == 5
    for decision in decisions:
        made = await platform.call(
            "createPassportExport", ws.manager, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
        )  # fmt: skip
        manifest = await platform.call(
            "downloadPassportExportFile", ws.manager, export_id=made["export_id"],
            export_format="JSON_MANIFEST",
        )  # fmt: skip
        assert verify_manifest(manifest, ring)["status"] == "VALID"


@pytest.mark.req("V3-10.01", "V3-27.07")
@pytest.mark.scenario("AT-19.07")
async def test_without_a_stored_record_no_intent_is_released(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Passport service is up but cannot store, and then cannot be reached. Orders are
    refused, VORO gives no decision, no buying power stays held and the venue receives
    nothing. Once it stores again an order goes through."""
    ws = organisation
    research = await platform.service("research", ws.tenant_id)
    received = []
    take = platform.venue.submit

    async def submit(order: models.Order) -> models.Order:
        received.append(order.order_id)
        return await take(order)

    monkeypatch.setattr(platform.venue, "submit", submit)

    async def refused() -> None:
        order = await platform.call("submitOrder", ws.manager, json=await ws.order())
        assert order["state"] in {"REJECTED", "RISK_REJECTED"}
        assert order["reason_codes"] == ["INCOMPLETE_EVIDENCE"] and order["fills"] == []
        answer = await platform.ask("submitOpportunity", research, json=await ws.opportunity())
        assert answer.status_code == 503, answer.text

    platform.sql("ALTER TABLE passport.passport_events RENAME TO passport_events_gone")
    try:
        await refused()
    finally:
        platform.sql("ALTER TABLE passport.passport_events_gone RENAME TO passport_events")
    platform.down.add("passport")
    await refused()
    platform.down.clear()
    await platform.deliver()

    assert received == []
    assert (await platform.call("listOpportunities", ws.manager))["items"] == []
    held = "SELECT count(*) FROM risk.reservations WHERE tenant_id = %s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')"  # fmt: skip
    assert platform.sql(held, [ws.tenant_id]) == [(0,)]
    order = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert order["state"] == "FILLED" and received == [order["order_id"]]
