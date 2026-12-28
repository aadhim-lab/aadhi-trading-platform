"""AT-21.04 to .06: signed signals from outside, through the whole platform.

A program outside the platform holds a private key; a person registered the public half with
the most it may ever say. The tests send real signed messages to the gateway and look at
what came of them in the opportunity rules, the signed record, the risk service and the
order manager.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import string
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_ingress.signals.ports import Away
from aadhi_sdk import signals
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from .._outside import Sender, stamp
from .._platform import REPO, Platform, Workspace

pytestmark = [pytest.mark.at("AT-21"), pytest.mark.req("V3-28.03", "V3-28.07")]


def kept(sender: Sender) -> int:
    """How many messages the gateway kept of this source."""
    counted = sender.ws.platform.sql(
        "SELECT count(*) FROM ingress.signals WHERE source_id = %s", [sender.source["source_id"]]
    )
    return int(counted[0][0])


async def orders_and_reservations(p: Platform) -> tuple[int, int, int]:
    """Everything that could be exposure, in every workspace."""
    counts = [
        p.sql(f"SELECT count(*) FROM {table}")[0][0]
        for table in ("oms.orders", "risk.reservations", "oms.fills")
    ]
    return counts[0], counts[1], counts[2]


@pytest.fixture
async def sender(platform: Platform) -> Sender:
    ws = await (await Workspace.create(platform)).open_accounts()
    return await Sender.registered(ws)


# Who sent it ------------------------------------------------------------------------------------


@pytest.mark.scenario("AT-21.04")
async def test_a_signed_signal_is_taken_and_can_be_followed(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    receipt = await sender.send(external_id="vendor-1")
    assert receipt["status"] == "ACCEPTED_AS_CANDIDATE", receipt
    assert (receipt["external_id"], receipt["quantity"], receipt["side"]) == (
        "vendor-1",
        "2",
        "BUY",
    )
    assert await p.call("getSignal", ws.manager, signal_id=receipt["signal_id"]) == receipt

    # The candidate is on the ordinary record: the forecast is from the strategy's own tested
    # trades, and the signed record names the signal it came from.
    evidence = await p.call(
        "getOpportunityEvidence", ws.manager, candidate_id=receipt["candidate_id"]
    )
    candidate = evidence["candidate"]
    assert candidate["source_signal_id"] == f"outside:{receipt['signal_id']}"
    assert candidate["strategy_version"] == sender.version
    assert candidate["calibration_ref"] and candidate["decision_code"] == receipt["decision_code"]
    passport = await p.call("getDecisionPassport", ws.manager, decision_id=receipt["decision_id"])
    assert passport["source_signal_id"] == candidate["source_signal_id"]


@pytest.mark.scenario("AT-21.04")
async def test_a_message_without_a_good_signature_leaves_no_trace(sender: Sender) -> None:
    p = sender.ws.platform
    honest = sender.signed()
    stranger = Ed25519PrivateKey.generate()
    forged = [
        # Tampered: every field is covered by the signature, also one that is added.
        {**honest, "side": "SELL"},
        {**honest, "parameters": {"quantity": "9"}},
        {**honest, "expires_at": stamp(datetime.now(UTC) + timedelta(minutes=50))},
        {**honest, "external_id": "another"},
        {**honest, "desired_allocation": "0.5"},
        # Signed with a key that was never registered, or naming one that does not exist.
        signals.sign(sender.message(), stranger),
        signals.sign(sender.message(key_id="sgk_none"), sender.key),
        {**honest, "signature": ""},
        {**honest, "signature": "not base64"},
        # A good signature of the same key made for something else.
        {
            **sender.message(),
            "signature": base64.b64encode(sender.key.sign(b"{}")).decode(),
        },
    ]
    answers = [await sender.deliver(message) for message in forged]
    assert {a.status_code for a in answers} == {401}
    # The same words whatever was wrong, so that nobody can feel their way in.
    assert len({(a.json()["code"], a.json()["detail"]) for a in answers}) == 1
    unsigned = await sender.deliver({k: v for k, v in honest.items() if k != "signature"})
    assert unsigned.status_code == 422
    assert kept(sender) == 0
    # A sign-in does not stand in for a signature.
    signed_in = await p.ask("ingestSignal", sender.ws.manager, json=forged[0])
    assert signed_in.status_code == 401


@pytest.mark.scenario("AT-21.04")
async def test_a_message_is_small_plain_text(sender: Sender) -> None:
    p = sender.ws.platform
    big = signals.sign(sender.message(parameters={"quantity": "1", "note": "x" * 9000}), sender.key)
    number = signals.sign(sender.message(parameters={"quantity": 2}), sender.key)
    spaced = signals.sign(sender.message(external_id="two words"), sender.key)
    extra = signals.sign(sender.message(confidence="0.99"), sender.key)
    for message in (big, number, spaced, extra):
        assert (await sender.deliver(message)).status_code == 422, message
    for raw in (b"", b"[]", b"{", b"\xff\xfe", b'{"a":' * 3000):
        answer = await p.http["ingress"].post("/v1/signals", content=raw)
        assert answer.status_code == 422, raw[:20]
    assert kept(sender) == 0


@pytest.mark.scenario("AT-21.04")
async def test_a_key_is_changed_without_a_gap_and_ends_when_it_should(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    source_id, old = sender.source["source_id"], sender.key
    new = Ed25519PrivateKey.generate()
    body = {"public_key": signals.public_key_text(new), "overlap_hours": 1}
    changed = await p.call("addSignalKey", ws.manager, source_id=source_id, json=body)
    newest, earlier = changed["keys"]
    assert newest["ends_at"] is None and earlier["ends_at"] is not None
    # Both work during the overlap.
    assert (await sender.send())["status"] == "ACCEPTED_AS_CANDIDATE"
    by_new = signals.sign(sender.message(key_id=newest["key_id"]), new)
    assert (await sender.deliver(by_new)).status_code == 202
    # The name of one key with the signature of the other is nobody's.
    mixed = signals.sign(sender.message(key_id=newest["key_id"]), old)
    assert (await sender.deliver(mixed)).status_code == 401
    # No overlap: only the third key works from now on.
    third = Ed25519PrivateKey.generate()
    body = {"public_key": signals.public_key_text(third), "overlap_hours": 0}
    changed = await p.call("addSignalKey", ws.manager, source_id=source_id, json=body)
    assert (await sender.deliver(sender.signed())).status_code == 401
    third_id = changed["keys"][0]["key_id"]
    by_third = signals.sign(sender.message(key_id=third_id), third)
    assert (await sender.deliver(by_third)).status_code == 202

    ended = await p.call("revokeSignalSource", ws.manager, source_id=source_id)
    assert ended["status"] == "REVOKED"
    last = signals.sign(sender.message(key_id=third_id), third)
    assert (await sender.deliver(last)).status_code == 401
    again = await p.ask("addSignalKey", ws.manager, source_id=source_id, json=body)
    assert again.status_code == 409, "a revoked source stays revoked"
    trail = await p.call("listAuditEvents", ws.admin)
    actions = [e["action"] for e in trail["items"] if e["resource_id"] == source_id]
    assert sorted(actions) == [
        "ingress.signal_source.created", "ingress.signal_source.key_added",
        "ingress.signal_source.key_added", "ingress.signal_source.revoked",
    ]  # fmt: skip


@pytest.mark.scenario("AT-21.04")
async def test_only_a_person_of_the_account_can_let_a_source_in(
    sender: Sender, platform: Platform
) -> None:
    ws, p = sender.ws, platform
    other = await (await Workspace.create(platform)).open_accounts()

    def fresh(**changes: Any) -> dict[str, Any]:
        key = signals.public_key_text(Ed25519PrivateKey.generate())
        return sender.registration(**{"public_key": key, **changes})

    refused = [
        (other.manager, fresh(), 403),  # another workspace's account
        (ws.officer, fresh(), 403),  # a role that cannot trade
        (await p.service("research", ws.tenant_id), fresh(), 403),
        (ws.manager, fresh(max_quantity="0"), 422),
        (ws.manager, fresh(instrument_ids=["ins_" + "0" * 26]), 422),
        (ws.manager, fresh(public_key=sender.registration()["public_key"]), 422),  # used before
        (ws.manager, fresh(public_key="A" * 43 + "="), 422),  # a key anybody can sign for
    ]
    for who, body, status in refused:
        answer = await p.ask("createSignalSource", who, json=body)
        assert answer.status_code == status, (body, answer.text)
    # Another workspace sees neither the source nor its signals, and cannot end it.
    receipt = await sender.send()
    source_id = sender.source["source_id"]
    assert (await p.call("listSignalSources", other.manager))["items"] == []
    for answer in (
        await p.ask("getSignal", other.manager, signal_id=receipt["signal_id"]),
        await p.ask("listSignals", other.manager, params={"source_id": source_id}),
        await p.ask("revokeSignalSource", other.manager, source_id=source_id),
    ):
        assert answer.status_code == 404
    # The people who watch over risk can end what they did not set up.
    ended = await p.call("revokeSignalSource", ws.officer, source_id=source_id)
    assert ended["status"] == "REVOKED"


# When and how often -------------------------------------------------------------------------------


@pytest.mark.scenario("AT-21.05")
async def test_a_stale_signal_is_refused_and_kept_with_the_reason(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    cases = [
        ({"age": 400, "lives": 3000}, "STALE"),
        ({"age": 60, "lives": 30}, "EXPIRED"),
        ({"age": -120}, "SENT_IN_THE_FUTURE"),
        ({"lives": 7200}, "LIFETIME_NOT_ALLOWED"),
        ({"lives": -5}, "LIFETIME_NOT_ALLOWED"),
    ]
    for changes, reason in cases:
        receipt = await sender.send(**changes)
        assert (receipt["status"], receipt["reason_code"]) == ("REJECTED", reason)
        assert receipt["candidate_id"] is None and receipt["detail"]
    listed = await p.call(
        "listSignals", ws.manager, params={"source_id": sender.source["source_id"]}
    )
    assert [s["reason_code"] for s in listed["items"]] == [reason for _, reason in reversed(cases)]
    assert (await p.call("listOpportunities", ws.manager))["items"] == []


@pytest.mark.scenario("AT-21.05")
async def test_a_signal_counts_once_however_often_it_arrives(sender: Sender) -> None:
    p = sender.ws.platform
    message = sender.signed()
    # Ten copies at the same moment, as after a network fault.
    answers = await asyncio.gather(*(sender.deliver(message) for _ in range(10)))
    receipts = [a.json() for a in answers if a.status_code == 202]
    assert {a.status_code for a in answers} <= {202, 503}, "503 asks for the same message again"
    assert len({r["signal_id"] for r in receipts}) == 1
    # Captured and played back later, it is still the same one. The order of fields is no change.
    replayed = await sender.deliver(dict(reversed(message.items())))
    assert replayed.json()["status"] == "DUPLICATE"
    first = next(r for r in receipts if r["candidate_id"])
    assert replayed.json()["candidate_id"] == first["candidate_id"]
    assert kept(sender) == 1
    opportunities = await p.call("listOpportunities", sender.ws.manager)
    assert len(opportunities["items"]) == 1
    # The nonce or the name of a used signal cannot carry another one.
    for name, reason in (("nonce", "NONCE_REUSED"), ("external_id", "EXTERNAL_ID_REUSED")):
        receipt = await sender.send(**{name: message[name]})
        assert (receipt["status"], receipt["reason_code"]) == ("REJECTED", reason)
    assert len((await p.call("listOpportunities", sender.ws.manager))["items"]) == 1
    # What happened is told once: one accepted, two refused.
    told = p.sql(
        "SELECT envelope->>'event_type', count(*) FROM ingress.outbox "
        "WHERE tenant_id = %s AND envelope->>'event_type' LIKE 'signal.%%' GROUP BY 1 ORDER BY 1",
        [sender.ws.tenant_id],
    )
    assert told == [("signal.ingested/v1", 1), ("signal.rejected/v1", 2)]


@pytest.mark.scenario("AT-21.05")
async def test_a_lost_answer_is_picked_up_by_the_same_message(
    sender: Sender, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, p = sender.ws, sender.ws.platform
    gateway = p.apps["ingress"].state.signals
    assess = gateway._ports.assess
    message = sender.signed()

    async def lost(*args: Any) -> dict[str, Any]:
        await assess(*args)  # the rules did decide, and the answer never came back
        raise Away("lost")

    monkeypatch.setattr(gateway._ports, "assess", lost)
    answer = await sender.deliver(message)
    assert answer.status_code == 503 and "same message again" in answer.json()["detail"]
    source = {"source_id": sender.source["source_id"]}
    (waiting,) = (await p.call("listSignals", ws.manager, params=source))["items"]
    assert (waiting["status"], waiting["reason_code"]) == ("QUARANTINED", "BEING_ASSESSED")
    monkeypatch.setattr(gateway._ports, "assess", assess)
    receipt = (await sender.deliver(message)).json()
    assert (receipt["status"], receipt["signal_id"]) == (
        "ACCEPTED_AS_CANDIDATE",
        waiting["signal_id"],
    )
    assert len((await p.call("listOpportunities", ws.manager))["items"]) == 1


@pytest.mark.scenario("AT-21.05")
async def test_a_source_cannot_flood(platform: Platform) -> None:
    ws = await (await Workspace.create(platform)).open_accounts()
    sender = await Sender.registered(ws, max_per_minute=3)
    message = sender.signed(age=400, lives=3000)
    assert [(await sender.deliver(m)).status_code for m in (message, sender.signed(), sender.signed())] == [202] * 3  # fmt: skip
    held = await sender.deliver(sender.signed())
    assert held.status_code == 429 and held.headers["retry-after"]
    # Asking for a receipt again is not another signal.
    assert (await sender.deliver(message)).json()["status"] == "DUPLICATE"


# What it may do --------------------------------------------------------------------------------


@pytest.mark.scenario("AT-21.06")
async def test_a_signal_says_no_more_than_the_source_was_registered_for(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    other = await ws.another_account()
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"account_scope_ref": other}, "REJECTED", "ACCOUNT_OUT_OF_SCOPE"),
        ({"provider_id": "sgs_" + "0" * 26}, "REJECTED", "PROVIDER_MISMATCH"),
        ({"parameters": {"quantity": "11"}}, "REJECTED", "QUANTITY_OUT_OF_SCOPE"),
        ({"parameters": {"quantity": "-1"}}, "REJECTED", "QUANTITY_NOT_VALID"),
        ({"parameters": {"quantity": "1e3"}}, "REJECTED", "QUANTITY_NOT_VALID"),
        ({"parameters": {}}, "REJECTED", "QUANTITY_NOT_VALID"),
        ({"side": None}, "REJECTED", "SIDE_NEEDED"),
        # What the sender expects of the trade, or wants of the order, has no place.
        ({"parameters": {"quantity": "1", "confidence": "0.99"}}, "REJECTED", "PARAMETER_NOT_ALLOWED"),
        ({"parameters": {"quantity": "1", "mode": "LIVE"}}, "REJECTED", "PARAMETER_NOT_ALLOWED"),
        ({"strategy_ref": "unknown-idea"}, "QUARANTINED", "STRATEGY_NOT_MAPPED"),
        ({"instrument_id": "ins_" + "0" * 26}, "QUARANTINED", "INSTRUMENT_NOT_MAPPED"),
    ]  # fmt: skip
    for changes, status, reason in cases:
        receipt = await sender.send(**changes)
        assert (receipt["status"], receipt["reason_code"]) == (status, reason), changes
        assert receipt["candidate_id"] is None
    assert (await p.call("listOpportunities", ws.manager))["items"] == []


@pytest.mark.scenario("AT-21.06")
async def test_a_strategy_without_tested_trades_makes_no_candidate(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    p.apps["research"].state.gate_passing_runs._stood_in.clear()
    receipt = await sender.send()
    assert (receipt["status"], receipt["reason_code"]) == ("REJECTED", "NO_TESTED_FORECAST")
    assert (await p.call("listOpportunities", ws.manager))["items"] == []


@pytest.mark.scenario("AT-21.06")
async def test_a_signal_never_becomes_an_order_by_itself(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    before = await orders_and_reservations(p)
    p.record = asked = []
    receipts = [await sender.send() for _ in range(3)]
    for _ in range(3):  # every background worker and every event delivery gets its turn
        await p.work()
        await p.deliver()
    p.record = None
    assert [r["status"] for r in receipts] == ["ACCEPTED_AS_CANDIDATE"] * 3
    assert await orders_and_reservations(p) == before
    assert {sent.operation.operation_id for sent in asked} == {"ingestSignal"}

    # Its record holds an assessment. The risk service was never asked, so nothing is approved.
    for receipt in receipts:
        timeline = await p.call(
            "getDecisionTimeline", ws.manager, decision_id=receipt["decision_id"]
        )
        kinds = {event["event_type"] for event in timeline["events"]}
        assert kinds.isdisjoint({"RISK_DECIDED", "ORDER_STATE", "FILL"}), kinds
        assert receipt["decision_code"] != "APPROVED"

    # The gateway has no way to the order manager or the risk service: a token of its own is
    # refused there, whatever it asks for.
    own = await p.service("ingress", ws.tenant_id)
    for operation in ("submitOrder", "reserveRisk"):
        body = await ws.intent() if operation == "reserveRisk" else {"account_id": ws.account}
        answer = await p.ask(operation, own, json=body)
        assert answer.status_code in (403, 422), (operation, answer.status_code)
    assert await orders_and_reservations(p) == before


@pytest.mark.scenario("AT-21.06")
async def test_an_order_after_a_signal_still_passes_the_risk_service(sender: Sender) -> None:
    ws, p = sender.ws, sender.ws.platform
    receipt = await sender.send()
    assert receipt["status"] == "ACCEPTED_AS_CANDIDATE"
    halt = await ws.halt(ws.officer)
    # During a halt a signal is still recorded, and a person who acts on it is refused.
    assert (await sender.send())["status"] == "ACCEPTED_AS_CANDIDATE"
    order = await p.ask("submitOrder", ws.manager, json=await ws.order())
    refused = order.status_code == 423 or order.json().get("state") == "RISK_REJECTED"
    assert halt and refused, order.text


@pytest.mark.scenario("AT-21.04")
def test_the_signed_text_is_the_one_the_guide_describes() -> None:
    """A sender in any language gets the same bytes: sorted keys, no spaces, plain text."""
    message = {"b": "₹", "a": {"y": "1", "x": None}, "signature": "left out"}
    by_hand = 'aadhi-signal/v1\n{"a":{"x":null,"y":"1"},"b":"₹"}'
    assert signals.signed_bytes(message) == by_hand.encode()
    plain = {k: v for k, v in message.items() if k != "signature"}
    text = json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert signals.signed_bytes(message) == f"aadhi-signal/v1\n{text}".encode()


@pytest.mark.scenario("AT-21.04")
async def test_the_program_in_the_guide_works_as_it_is_printed(sender: Sender) -> None:
    """Whoever copies the program from the guide gets a signal through."""
    guide = (REPO / "docs" / "SIGNAL_GATEWAY.md").read_text(encoding="utf-8")
    (program,) = re.findall(r"```python\n(.*?)```", guide, re.DOTALL)
    names: dict[str, Any] = {}
    exec(compile(program, "SIGNAL_GATEWAY.md", "exec"), names)
    pem = sender.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    settings = {name: sender.message()[name] for name in ("provider_id", "key_id", "account_scope_ref", "strategy_ref", "instrument_id")}  # fmt: skip
    receipt = (await sender.deliver(names["signed"](settings, pem, "guide-1", "BUY", "2"))).json()
    assert receipt["status"] == "ACCEPTED_AS_CANDIDATE", receipt
    # Every reason the gateway can give is in the guide.
    service = REPO / "services" / "ingress" / "src" / "aadhi_ingress" / "signals" / "service.py"
    codes = set(re.findall(r'_(?:rejected|quarantined)\(\s*"([A-Z_]+)"', service.read_text()))
    assert len(codes) >= 14 and not [code for code in codes if f"`{code}`" not in guide]


def respelled(text: str) -> str:
    """The same bytes in base64 with another last letter, whose low bits stand for nothing."""
    letters = string.ascii_uppercase + string.ascii_lowercase + string.digits + "+/"
    body = text.rstrip("=")
    return body[:-1] + letters[letters.index(body[-1]) + 1] + "=" * (len(text) - len(body))


@pytest.mark.scenario("AT-21.05")
async def test_a_signature_and_a_key_have_one_spelling(sender: Sender) -> None:
    """Otherwise one message would count as two, and one key could belong to two sources."""
    message = sender.signed()
    other = {**message, "signature": respelled(message["signature"])}
    assert base64.b64decode(other["signature"]) == base64.b64decode(message["signature"])
    assert (await sender.deliver(other)).status_code == 401
    assert kept(sender) == 0
    assert (await sender.deliver(message)).json()["status"] == "ACCEPTED_AS_CANDIDATE"
    body = sender.registration()
    body["public_key"] = respelled(body["public_key"])
    platform = sender.ws.platform
    answer = await platform.ask("createSignalSource", sender.ws.manager, json=body)
    assert answer.status_code == 422, answer.text
