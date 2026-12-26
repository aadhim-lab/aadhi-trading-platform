"""AT-19, Passport: what the running platform leaves on record, from the idea to the money."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing
from aadhi_passport.verifier import verify_manifest

pytestmark = pytest.mark.at("AT-19")

R = models.Role
DECIDED = {"APPROVED", "REJECTED", "NO_TRADE", "EXPIRED"}
UNDECIDED = {"RECEIVED", "PROPOSED"}


async def record(
    platform: Any, who: Any, decision_id: str, *, complete: bool
) -> list[dict[str, Any]]:
    timeline = await platform.call("getDecisionTimeline", who, decision_id=decision_id)
    assert timeline["complete"] is complete and timeline["simulated"] is True
    events: list[dict[str, Any]] = timeline["events"]
    return events


@pytest.mark.scenario("AT-19.09")
@pytest.mark.req("V3-05.05", "V3-06.10", "V3-06.11", "V3-06.24", "V3-12.07", "V3-13.19",
                 "V3-17.11", "V3-27.05", "V3-27.09")  # fmt: skip
async def test_an_order_can_be_followed_from_the_request_to_the_money(
    platform: Any, organisation: Any
) -> None:
    """A filled order is followed by ID through its record: candidate, risk decision with
    its checks, policy version and reservation, approval, each order state, the fill and
    the ledger's reconciliation; then into the ledger and the cost analysis. The risk decision comes from the risk
    service, before the order exists at the venue. A refused order's record ends in the
    refusal, with the limit that refused it, and no order state."""
    ws, who = organisation, organisation.manager
    order = await platform.call("submitOrder", who, json=await ws.order())
    await platform.deliver()
    intent, [fill] = order["intent"], order["fills"]
    # Complete: the ledger has compared the finished order with its books and said so.
    events = await record(platform, who, intent["decision_id"], complete=True)
    kinds = [e["event_type"] for e in events]
    assert kinds[:3] == ["CANDIDATE_ADMITTED", "RISK_DECIDED", "DECISION_MADE"]
    assert set(kinds[3:-1]) == {"ORDER_STATE", "FILL"} and kinds[-1] == "RECONCILED", kinds
    assert [e["sequence"] for e in events] == list(range(len(events)))
    times = [e["knowledge_time"] for e in events]
    assert times == sorted(times)

    candidate, risk, decision = (e["payload"] for e in events[:3])
    assert candidate["account_scope"] == ws.account
    assert candidate["trace_id"] == intent["intent_id"], "the trace ties the record to the request"
    assert candidate["strategy_version"] and candidate["policy_version"]
    assert risk["risk_decision_id"] == order["risk_decision_id"]
    assert (risk["intent_id"], risk["intent_hash"]) == (intent["intent_id"], intent["intent_hash"])
    assert risk["outcome"] == "APPROVED" and risk["policy_version"] == 1
    assert len(risk["checks"]) > 15 and all(c["passed"] for c in risk["checks"])
    assert risk["reservation"]["intent_hash"] == intent["intent_hash"]
    assert (decision["decided_by"], decision["approval_refs"]) == (
        "risk", [risk["risk_decision_id"]],
    )  # fmt: skip
    states = [e["payload"] for e in events if e["event_type"] == "ORDER_STATE"]
    assert {s["order_id"] for s in states} == {order["order_id"]}
    assert (states[0]["state"], states[-1]["state"]) == ("APPROVED", "FILLED")
    [filled] = [e["payload"] for e in events if e["event_type"] == "FILL"]
    assert filled["fill_id"] == fill["fill_id"]

    summary = await platform.call("getDecisionPassport", who, decision_id=intent["decision_id"])
    assert summary["order_refs"] == [order["order_id"]]
    assert summary["fill_refs"] == [fill["fill_id"]]
    assert summary["risk_reservation_ref"] == risk["reservation"]["reservation_id"]
    # The record's outcome is the ledger's own finding: fills, position and cash agree.
    [found] = (
        await platform.call(
            "listOrderReconciliations", who, account_id=ws.account,
            params={"order_id": order["order_id"]},
        )
    )["items"]  # fmt: skip
    assert (found["status"], found["decision_id"]) == ("RECONCILED", intent["decision_id"])
    assert [c["name"] for c in found["checks"]] == ["FILL", "POSITION", "CASH"]
    assert all(c["agrees"] for c in found["checks"]) and found["simulated"] is True
    assert Decimal(found["checks"][0]["expected"]) == Decimal(order["filled_quantity"])
    assert events[-1]["payload"] == {"status": "RECONCILED", "outcome_ref": found["reconciliation_id"]}  # fmt: skip
    assert (summary["reconciliation_status"], summary["outcome_ref"]) == (
        "RECONCILED", found["reconciliation_id"],
    )  # fmt: skip
    booked = (await platform.call("listLedgerEntries", who, account_id=ws.account))["items"]
    from_fill = [e for e in booked if e["source_id"] == fill["fill_id"]]
    assert {e["source_type"] for e in from_fill} == {"FILL", "FEE"}
    cost = await platform.call("getOrderTca", who, order_id=order["order_id"])
    assert (cost["subject_id"], cost["fill_vwap"]) == (order["order_id"], fill["price"]["amount"])

    refused = await platform.call("submitOrder", who, json=await ws.order(quantity="100000000"))
    assert (refused["state"], refused["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])
    events = await record(platform, who, refused["intent"]["decision_id"], complete=True)
    assert [e["event_type"] for e in events] == [
        "CANDIDATE_ADMITTED", "RISK_DECIDED", "DECISION_MADE",
    ]  # fmt: skip
    assert events[1]["payload"]["outcome"] == events[2]["payload"]["decision_code"] == "REJECTED"
    failed = [c for c in events[1]["payload"]["checks"] if not c["passed"]]
    assert failed and all(c["limit"] and c["observed"] for c in failed), "says which limit"
    assert events[2]["payload"]["reason_codes"] == ["RISK_LIMIT"]


@pytest.mark.scenario("AT-19.10")
@pytest.mark.req("V3-25.10", "V3-27.03", "V3-27.04", "V3-27.07", "V3-27.14")
async def test_every_decision_of_a_busy_workspace_has_a_complete_verifiable_record(
    platform: Any, busy: Any
) -> None:
    """After every operation of the platform has been used, each decision that risk, VORO or
    the order manager holds is exported and checked with the public keys alone. Each has
    reason codes, every sequence number, an attributable signing key, both times on every
    event, and ends decided or is plainly still open."""
    ws, who = busy, busy.manager
    held = {
        decision
        for table, column in (
            ("oms.orders", "decision_id"),
            ("research.voro_candidates", "decision_id"),
        )
        for (decision,) in platform.sql(
            f"SELECT {column} FROM {table} WHERE tenant_id = %s", [ws.tenant_id]
        )
    }
    recorded = {
        decision
        for (decision,) in platform.sql(
            # The signed records of a governed model change and of a strategy version are kept
            # in chains of their own. They are no decisions; the model changes walk and AT-09.14
            # check them.
            "SELECT DISTINCT decision_id FROM passport.passport_events "
            "WHERE tenant_id = %s AND event_type NOT IN ('MODEL_CHANGE', 'STRATEGY_VERSION')",
            [ws.tenant_id],
        )
    }
    assert len(held) >= 5 and held <= recorded, "a decision without a record"
    keys = KeyRing.from_wire(await platform.call("listPassportKeys", None))
    outcomes = set()
    for decision_id in sorted(recorded):
        export = await platform.call(
            "createPassportExport", who, decision_id=decision_id, json={"formats": ["JSON_MANIFEST"]}
        )  # fmt: skip
        manifest = await platform.call(
            "downloadPassportExportFile", who,
            export_id=export["export_id"], export_format="JSON_MANIFEST",
        )  # fmt: skip
        verdict = verify_manifest(manifest, keys)
        assert verdict["valid"] is True, verdict
        previous = None
        for number, event in enumerate(manifest["events"]):
            assert event["sequence"] == number and event.get("previous_hash") == previous
            previous = event["event_hash"]
            assert event["signing_key_id"] and event["schema_version"] and event["simulated"]
            assert event["event_time"] and event["knowledge_time"]
        first = manifest["events"][0]
        assert first["event_type"] == "CANDIDATE_ADMITTED"
        assert first["payload"]["candidate_hash"] and first["payload"]["strategy_version"]
        summary = await platform.call("getDecisionPassport", who, decision_id=decision_id)
        assert summary["decision_code"] in DECIDED | UNDECIDED and summary["plain_reason"]
        assert bool(summary["reason_codes"]) or summary["decision_code"] in UNDECIDED, summary
        missing = {a["field"]: a["reason"] for a in summary["absences"]}
        assert all(missing.values()), "a missing input says why"
        outcomes.add(summary["decision_code"])
    assert "APPROVED" in outcomes


@pytest.mark.scenario("AT-19.11")
@pytest.mark.req("V3-27.03", "V3-27.06", "V3-27.16")
async def test_an_export_is_readable_verifiable_and_only_for_those_who_may_see_it(
    platform: Any, organisation: Any
) -> None:
    """The three formats are offered; the readable ones carry the same events and say they
    are simulated. A colleague without the account and another organisation get nothing.
    The service's own database role cannot change or remove a stored event."""
    ws, who = organisation, organisation.manager
    order = await platform.call("submitOrder", who, json=await ws.order())
    decision = order["intent"]["decision_id"]
    export = await platform.call(
        "createPassportExport", who, decision_id=decision,
        json={"formats": ["JSON_MANIFEST", "CSV", "PDF"]},
    )  # fmt: skip
    assert export["status"] == "READY" and export["expires_at"] > export["created_at"]

    async def download(caller: Any, kind: str) -> Any:
        return await platform.ask(
            "downloadPassportExportFile", caller, export_id=export["export_id"], export_format=kind
        )

    manifest = (await download(who, "JSON_MANIFEST")).json()
    table = (await download(who, "CSV")).text
    assert all(event["event_hash"] in table for event in manifest["events"])
    assert "simulated" in table.lower()
    assert (await download(who, "PDF")).content.startswith(b"%PDF")

    colleague = await platform.member(ws.admin, R.RESEARCHER)
    outsider = await type(ws).create(platform)
    for caller in (colleague, outsider.manager, outsider.admin):
        for kind in ("JSON_MANIFEST", "CSV", "PDF"):
            assert (await download(caller, kind)).status_code in {403, 404}
        denied = await platform.ask(
            "createPassportExport", caller, decision_id=decision,
            json={"formats": ["JSON_MANIFEST"]},
        )  # fmt: skip
        assert denied.status_code in {403, 404}

    with psycopg.connect(platform.database.service_dsn("passport")) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [ws.tenant_id])
        conn.commit()
        for change in (
            "UPDATE passport.passport_events SET event_hash = 'x' WHERE decision_id = %s",
            "DELETE FROM passport.passport_events WHERE decision_id = %s",
        ):
            with pytest.raises(psycopg.Error):
                conn.execute(change, [decision])
            conn.rollback()
    assert (await download(who, "JSON_MANIFEST")).json() == manifest


@pytest.mark.scenario("AT-19.12")
@pytest.mark.req("V3-13.19", "V3-27.01", "V3-06.18")
async def test_a_candidate_can_be_followed_through_the_validator_to_its_order_or_refusal(
    platform: Any, organisation: Any
) -> None:
    """One timeline leads from a proposed candidate through its eligibility, the signed
    verdict of the validator and the risk decision to the order and its fill. A candidate
    VORO declined, one that had expired and one risk refused each end in their refusal."""
    ws, who = organisation, organisation.manager
    research = await platform.service("research", ws.tenant_id)

    async def candidate(**fields: Any) -> dict[str, Any]:
        answer = await platform.call(
            "submitOpportunity", research, json=await ws.opportunity(**fields)
        )
        assert answer["attestation"]["candidate_hash"] == answer["candidate"]["candidate_hash"]
        return dict(answer["candidate"])

    async def order(source: dict[str, Any], **fields: Any) -> dict[str, Any]:
        body = await ws.order(decision_id=source["decision_id"], **fields)
        return dict(await platform.call("submitOrder", who, json=body))

    bought, too_much = await candidate(), await candidate()
    declined = await candidate(confidence="0.10")
    late = await candidate(
        observation_time="2020-01-01T00:00:00Z", expiry_time="2020-01-01T00:05:00Z"
    )
    assert late["decision_code"] == "EXPIRED"
    assert (await order(bought))["state"] == "FILLED"
    assert (await order(too_much, quantity="100000000"))["state"] == "RISK_REJECTED"
    await platform.deliver()

    before = ["CANDIDATE_ADMITTED", "ELIGIBILITY_CHECKED", "VALIDATION_ATTESTED"]
    ends = {
        bought["decision_id"]: ["PROPOSED", "RISK_DECIDED", "DECISION_MADE"],
        too_much["decision_id"]: ["PROPOSED", "RISK_DECIDED", "DECISION_MADE"],
        declined["decision_id"]: ["DECISION_MADE"],
        late["decision_id"]: ["DECISION_MADE"],
    }
    for decision, rest in ends.items():
        events = await record(platform, who, decision, complete=True)
        kinds = [e["event_type"] for e in events]
        assert kinds[: 3 + len(rest)] == before + rest, kinds
        assert all(e["signature"] and e["signing_key_id"] for e in events)
        attested = events[2]["payload"]
        assert attested["result"] == "ATTESTED" and attested["validator_identity"]
        assert attested["candidate_hash"] == events[0]["payload"]["candidate_hash"]
        after = kinds[3 + len(rest) :]
        verdict = events[2 + len(rest)]["payload"]
        if decision == bought["decision_id"]:
            assert {"ORDER_STATE", "FILL"} <= set(after) and after[-1] == "RECONCILED"
            assert verdict["decision_code"] == "APPROVED"
        else:
            assert after == [] and verdict["reason_codes"] != ["OK"]
            assert verdict["decision_code"] in {"REJECTED", "NO_TRADE", "EXPIRED"}


@pytest.mark.scenario("AT-19.13")
@pytest.mark.req("V3-28.08")
async def test_every_export_and_download_is_on_the_audit_trail_and_ends_by_itself(
    platform: Any, organisation: Any
) -> None:
    """Who exported and who downloaded what is written down before the file is handed over.
    Without the trail nothing is handed over, and a day later the file is gone."""
    p, ws, who = platform, organisation, organisation.manager
    decision = (await p.call("submitOrder", who, json=await ws.order()))["intent"]["decision_id"]
    made = await p.call(
        "createPassportExport", who, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
    )
    file = {"export_id": made["export_id"], "export_format": "JSON_MANIFEST"}
    manifest = await p.call("downloadPassportExportFile", ws.officer, **file)

    async def trail() -> list[tuple[Any, ...]]:
        found = (await p.call("listAuditEvents", ws.officer, params={"limit": 200}))["items"]
        return [
            (e["action"], e["actor_id"], e["resource_id"], e["after"]["decision_id"])
            for e in reversed(found) if e["action"].startswith("passport.")
        ]  # fmt: skip

    expected = [
        ("passport.export.created", who.user_id, made["export_id"], decision),
        ("passport.export.downloaded", ws.officer.user_id, made["export_id"], decision),
    ]
    assert await trail() == expected
    [entry] = (
        await p.call("listAuditEvents", ws.officer, params={"action": "passport.export.created"})
    )["items"]
    assert entry["after"]["head_hash"] == manifest["head_hash"]
    assert (await p.call("verifyAuditTrail", ws.officer))["intact"] is True

    p.down.add("control")
    again = {"decision_id": decision, "json": {"formats": ["CSV"]}}
    assert (await p.ask("createPassportExport", who, **again)).status_code == 503
    assert (await p.ask("downloadPassportExportFile", who, **file)).status_code == 503
    p.down.clear()
    assert await trail() == expected

    p.advance(hours=25)
    assert (await p.call("getPassportExport", who, export_id=made["export_id"]))["status"] == "EXPIRED"  # fmt: skip
    assert (await p.ask("downloadPassportExportFile", who, **file)).status_code == 404
    assert await trail() == expected, "a refused download is not a download"
