"""The signer, the hash chain and the independent verifier, without the HTTP layer.

Evidence for V3-27.01 (signed Passport, signer separate from agents), V3-27.10 (key
rotation) and AT-19 (omitted, tampered and reordered events are detected).
"""

from __future__ import annotations

import copy
import inspect
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_passport import chain, keys, verifier
from aadhi_passport.keys import KeyRing, PublicKeyRecord, generate_signing_key
from aadhi_passport.signer import Signer
from aadhi_passport.verifier import verify_manifest
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-27.01", "V3-27.10", "V3-28.08"), pytest.mark.at("AT-19")]

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
TENANT, DECISION = new_id("tenant"), new_id("decision")
KEY = generate_signing_key(T0 - timedelta(days=1))
RING = KeyRing([KEY.public_record()])


def signed_chain(
    payloads: list[dict[str, Any]],
    signer: Signer | None = None,
    start: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    signer = signer or Signer(KEY)
    events = list(start or [])
    for payload in payloads:
        moment = chain.wire_time(T0 + timedelta(seconds=len(events)))
        events.append(
            signer.sign_event(
                {
                    "decision_id": DECISION,
                    "tenant_id": TENANT,
                    "sequence": len(events),
                    "event_type": "CANDIDATE_ADMITTED" if not events else "PROPOSED",
                    "event_time": moment,
                    "knowledge_time": moment,
                    "payload": payload,
                    "payload_hash": chain.payload_hash(payload),
                    "previous_hash": events[-1]["event_hash"] if events else None,
                    "supersedes_sequence": None,
                    "schema_version": chain.EVENT_SCHEMA_VERSION,
                    "simulated": True,
                }
            )
        )
    return events


def manifest_of(events: list[dict[str, Any]], signer: Signer | None = None) -> dict[str, Any]:
    exported = T0 + timedelta(hours=1)
    return (signer or Signer(KEY)).sign_manifest(DECISION, copy.deepcopy(events), exported)


@pytest.fixture
def manifest() -> dict[str, Any]:
    return manifest_of(signed_chain([{"step": n, "price": "101.25"} for n in range(4)]))


def test_an_untouched_manifest_verifies(manifest: dict[str, Any]) -> None:
    result = verify_manifest(manifest, RING)
    assert result == {
        "valid": True, "status": "VALID", "checked_events": 4, "first_failed_sequence": None,
        "detail": "every hash, link and signature holds",
    }  # fmt: skip


def test_it_survives_a_json_round_trip(manifest: dict[str, Any]) -> None:
    assert verify_manifest(json.loads(json.dumps(manifest)), RING)["valid"]


def test_a_changed_payload_is_tampered(manifest: dict[str, Any]) -> None:
    manifest["events"][2]["payload"]["price"] = "101.26"
    result = verify_manifest(manifest, RING)
    assert (result["status"], result["first_failed_sequence"]) == ("TAMPERED", 2)
    assert result["checked_events"] == 2


def test_a_changed_payload_with_recomputed_hashes_fails_the_signature(
    manifest: dict[str, Any],
) -> None:
    event = manifest["events"][3]
    event["payload"]["price"] = "1.00"
    event["payload_hash"] = chain.payload_hash(event["payload"])
    event["event_hash"] = chain.event_hash(event)
    manifest["head_hash"] = event["event_hash"]
    result = verify_manifest(manifest, RING)
    assert (result["status"], result["first_failed_sequence"]) == ("BAD_SIGNATURE", 3)


def test_a_float_was_never_signed_so_it_is_tampering(manifest: dict[str, Any]) -> None:
    manifest["events"][1]["payload"]["price"] = 101.25
    assert verify_manifest(manifest, RING)["status"] == "TAMPERED"


@pytest.mark.parametrize("dropped", [0, 1, 2])
def test_an_omitted_event_is_reported_missing(manifest: dict[str, Any], dropped: int) -> None:
    del manifest["events"][dropped]
    result = verify_manifest(manifest, RING)
    assert (result["status"], result["first_failed_sequence"]) == ("EVENT_MISSING", dropped)


def test_a_cut_off_tail_is_reported_missing(manifest: dict[str, Any]) -> None:
    del manifest["events"][-1]
    result = verify_manifest(manifest, RING)
    assert (result["status"], result["first_failed_sequence"]) == ("EVENT_MISSING", 3)


def test_an_empty_manifest_is_reported_missing(manifest: dict[str, Any]) -> None:
    manifest["events"] = []
    assert verify_manifest(manifest, RING)["status"] == "EVENT_MISSING"


@pytest.mark.parametrize("order", [[0, 2, 1, 3], [1, 0, 2, 3], [3, 2, 1, 0], [1, 2, 3, 0]])
def test_shuffled_events_are_reported_reordered(manifest: dict[str, Any], order: list[int]) -> None:
    manifest["events"] = [manifest["events"][index] for index in order]
    result = verify_manifest(manifest, RING)
    first_wrong = next(i for i, sequence in enumerate(order) if i != sequence)
    assert (result["status"], result["first_failed_sequence"]) == ("REORDERED", first_wrong)


def test_a_repeated_or_late_event_is_reported_reordered(manifest: dict[str, Any]) -> None:
    events = manifest["events"]
    manifest["events"] = [events[0], events[1], events[1], events[2], events[3]]
    result = verify_manifest(manifest, RING)
    assert (result["status"], result["first_failed_sequence"]) == ("REORDERED", 2)


def test_an_event_from_another_chain_breaks_the_link(manifest: dict[str, Any]) -> None:
    other = signed_chain([{"step": n, "price": "9"} for n in range(4)])
    manifest["events"][2] = other[2]
    assert verify_manifest(manifest, RING)["status"] == "TAMPERED"


def test_an_unknown_key_is_reported(manifest: dict[str, Any]) -> None:
    stranger = generate_signing_key(T0 - timedelta(days=1))
    result = verify_manifest(manifest, KeyRing([stranger.public_record()]))
    assert (result["status"], result["valid"]) == ("UNKNOWN_KEY", False)


def test_a_forged_chain_signed_with_another_key_is_not_accepted() -> None:
    forger = Signer(generate_signing_key(T0 - timedelta(days=1)))
    forged = manifest_of(signed_chain([{"step": 0}], forger), forger)
    assert verify_manifest(forged, RING)["status"] == "UNKNOWN_KEY"
    for event in forged["events"]:
        event["signing_key_id"] = KEY.key_id  # claim to be the real key
        event["event_hash"] = chain.event_hash(event)
    forged["signing_key_id"] = KEY.key_id
    forged["head_hash"] = forged["events"][-1]["event_hash"]
    assert verify_manifest(forged, RING)["status"] == "BAD_SIGNATURE"


def test_a_revoked_key_verifies_nothing(manifest: dict[str, Any]) -> None:
    record = KEY.public_record()
    revoked = PublicKeyRecord(record.key_id, record.public_key, record.valid_from, T0, "REVOKED")
    assert verify_manifest(manifest, KeyRing([revoked]))["status"] == "REVOKED_KEY"


def test_unsupported_versions_are_refused(manifest: dict[str, Any]) -> None:
    newer = copy.deepcopy(manifest)
    newer["manifest_version"] = 2
    assert verify_manifest(newer, RING)["status"] == "UNSUPPORTED_VERSION"
    manifest["events"][0]["schema_version"] = 99
    assert verify_manifest(manifest, RING)["status"] == "UNSUPPORTED_VERSION"


@pytest.mark.parametrize("junk", [None, [], "manifest", {"events": []}, {"manifest_version": 1}])
def test_something_that_is_not_a_manifest_is_refused(junk: Any) -> None:
    result = verify_manifest(junk, RING)
    assert (result["valid"], result["status"]) == (False, "TAMPERED")


def test_a_changed_export_time_or_head_fails(manifest: dict[str, Any]) -> None:
    later = copy.deepcopy(manifest)
    later["exported_at"] = chain.wire_time(T0 + timedelta(hours=2))
    assert verify_manifest(later, RING)["status"] == "BAD_SIGNATURE"
    manifest["head_hash"] = "0" * 64
    assert verify_manifest(manifest, RING)["status"] == "EVENT_MISSING"


def test_passports_signed_before_a_key_rotation_still_verify() -> None:
    """Key rotation: the old key is retired, not forgotten, and cannot sign afterwards."""
    document = keys.new_key_file(T0 - timedelta(days=30))
    old_key, _ = keys.parse_key_file(document)
    assert old_key is not None
    before = signed_chain([{"step": 0}, {"step": 1}], Signer(old_key))

    rotated_at = T0 + timedelta(seconds=30)
    rotated = keys.rotate_key_file(document, rotated_at)
    new_key, ring = keys.parse_key_file(rotated)
    assert new_key is not None and new_key.key_id != old_key.key_id
    statuses = {record.key_id: record.status for record in ring.records()}
    assert statuses == {old_key.key_id: "RETIRED", new_key.key_id: "ACTIVE"}
    assert all("private_key" not in e for e in rotated["keys"] if e["status"] != "ACTIVE")

    # The chain continues under the new key, and the whole of it verifies.
    events = before
    for step in (2, 3):
        moment = chain.wire_time(rotated_at + timedelta(seconds=step))
        events.append(
            Signer(new_key).sign_event(
                {
                    **{k: before[0][k] for k in ("decision_id", "tenant_id", "schema_version", "simulated")},
                    "sequence": len(events), "event_type": "PROPOSED", "event_time": moment,
                    "knowledge_time": moment, "payload": {"step": step},
                    "payload_hash": chain.payload_hash({"step": step}),
                    "previous_hash": events[-1]["event_hash"], "supersedes_sequence": None,
                }
            )
        )  # fmt: skip
    manifest = Signer(new_key).sign_manifest(DECISION, events, rotated_at + timedelta(minutes=1))
    assert verify_manifest(manifest, ring)["valid"]
    assert {e["signing_key_id"] for e in events} == {old_key.key_id, new_key.key_id}

    # The retired key cannot be used to sign something dated after its retirement.
    late = chain.wire_time(rotated_at + timedelta(hours=1))
    forged = Signer(old_key).sign_event({**events[-1], "knowledge_time": late, "event_time": late})
    late_manifest = Signer(new_key).sign_manifest(
        DECISION, [*events[:-1], forged], rotated_at + timedelta(hours=2)
    )
    result = verify_manifest(late_manifest, ring)
    assert (result["status"], result["first_failed_sequence"]) == ("BAD_SIGNATURE", 3)


def test_the_key_history_round_trips_through_its_public_form() -> None:
    document = keys.rotate_key_file(keys.new_key_file(T0 - timedelta(days=2)), T0)
    _, ring = keys.parse_key_file(document)
    public = ring.to_wire()
    assert all(
        set(item) == {"key_id", "algorithm", "public_key", "valid_from", "valid_to", "status"}
        for item in public["items"]
    )
    assert "private" not in json.dumps(public)
    assert KeyRing.from_wire(public).to_wire() == public


def test_a_key_file_is_checked_when_it_is_loaded() -> None:
    document = keys.new_key_file(T0)
    retired_with_secret = copy.deepcopy(document)
    retired_with_secret["keys"][0]["status"] = "RETIRED"
    with pytest.raises(ValueError, match="remove its private key"):
        keys.parse_key_file(retired_with_secret)
    mismatched = copy.deepcopy(document)
    mismatched["keys"][0]["private_key"] = keys.new_key_file(T0)["keys"][0]["private_key"]
    with pytest.raises(ValueError, match="do not match"):
        keys.parse_key_file(mismatched)
    two_active = {"keys": [document["keys"][0], keys.new_key_file(T0)["keys"][0]]}
    with pytest.raises(ValueError, match="only one key may be active"):
        keys.parse_key_file(two_active)


def test_keys_are_loaded_from_the_configured_file_and_never_invented_in_production(
    tmp_path: Any,
) -> None:
    path = tmp_path / "keys.json"
    path.write_text(json.dumps(keys.new_key_file(T0)))
    signing, ring = keys.load_keys(
        {"AADHI_PASSPORT_KEY_FILE": str(path), "AADHI_ENV": "production"}
    )
    assert signing is not None and ring.get(signing.key_id) is not None
    assert "private" not in repr(signing) and signing.key_id in repr(signing)
    assert keys.load_keys({"AADHI_ENV": "production"})[0] is None
    assert keys.load_keys({"AADHI_ENV": "development"})[0] is not None


def test_the_verifier_holds_no_signing_code() -> None:
    """Separate identities: the verifier cannot sign, and the signer reaches no other service."""
    source = inspect.getsource(verifier) + inspect.getsource(chain)
    assert "PrivateKey" not in source and "signer" not in source.replace("the signer", "")
    from aadhi_passport import signer

    imports = [
        line
        for line in inspect.getsource(signer).splitlines()
        if line.startswith(("import", "from"))
    ]
    assert all(
        "httpx" not in line and "oms" not in line and "adapters" not in line for line in imports
    )


def test_the_offline_command_gives_the_same_answer(
    manifest: dict[str, Any], tmp_path: Any, capsys: Any
) -> None:
    (tmp_path / "m.json").write_text(json.dumps(manifest))
    (tmp_path / "k.json").write_text(json.dumps(RING.to_wire()))
    assert verifier.main([str(tmp_path / "m.json"), str(tmp_path / "k.json")]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "VALID"
    manifest["events"][0]["payload"]["step"] = 7
    (tmp_path / "m.json").write_text(json.dumps(manifest))
    assert verifier.main([str(tmp_path / "m.json"), str(tmp_path / "k.json")]) == 1


json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53) + 1, 2**53 - 1) | st.text(max_size=12),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=6), children, max_size=3)
    ),
    max_leaves=8,
)
payloads = st.dictionaries(st.text(min_size=1, max_size=8), json_values, max_size=4)
_MUTABLE = ["decision_id", "tenant_id", "event_type", "event_time", "knowledge_time", "payload_hash", "previous_hash", "event_hash", "signing_key_id", "signature", "simulated", "sequence", "schema_version"]  # fmt: skip


@given(st.lists(payloads, min_size=1, max_size=5))
@settings(max_examples=60, deadline=None)
def test_any_chain_the_signer_builds_verifies(chain_payloads: list[dict[str, Any]]) -> None:
    manifest = manifest_of(signed_chain(chain_payloads))
    assert verify_manifest(json.loads(json.dumps(manifest)), RING)["valid"]


@given(st.lists(payloads, min_size=1, max_size=4), st.data())
@settings(max_examples=150, deadline=None)
def test_no_single_change_to_any_event_goes_unnoticed(
    chain_payloads: list[dict[str, Any]], data: st.DataObject
) -> None:
    manifest = manifest_of(signed_chain(chain_payloads))
    event = data.draw(st.sampled_from(manifest["events"]))
    name = data.draw(st.sampled_from(_MUTABLE))
    original = event[name]
    if isinstance(original, bool):
        event[name] = not original
    elif isinstance(original, int):
        event[name] = original + data.draw(st.integers(1, 3))
    elif original is None:
        event[name] = "0" * 64
    else:
        position = data.draw(st.integers(0, len(original) - 1))
        swapped = "0" if original[position] != "0" else "1"
        event[name] = original[:position] + swapped + original[position + 1 :]
    assert not verify_manifest(manifest, RING)["valid"]


@given(payloads, st.text(min_size=1, max_size=6), json_values)
@settings(max_examples=100, deadline=None)
def test_no_added_or_changed_payload_value_goes_unnoticed(
    payload: dict[str, Any], name: str, value: Any
) -> None:
    manifest = manifest_of(signed_chain([payload, {"n": 1}]))
    if payload.get(name, object()) == value and type(payload.get(name)) is type(value):
        return
    manifest["events"][0]["payload"][name] = value
    assert not verify_manifest(manifest, RING)["valid"]
