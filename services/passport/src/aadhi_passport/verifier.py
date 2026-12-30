"""The verifier: checks a Passport manifest with public keys only.

It is independent of the signer. It imports no private-key code, reads nothing from the
database and trusts nothing in the manifest: every hash is recomputed from the JSON as it
was received. Anyone can run the same check offline:

    python -m aadhi_passport.verifier manifest.json keys.json

where ``keys.json`` is the answer of ``GET /v1/passport/keys``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from aadhi_passport import chain
from aadhi_passport.keys import REVOKED, KeyRing, PublicKeyRecord, b64url_decode

__all__ = ["verify_manifest", "verify_text"]

VALID: Final = "VALID"
TAMPERED: Final = "TAMPERED"
EVENT_MISSING: Final = "EVENT_MISSING"
REORDERED: Final = "REORDERED"
UNKNOWN_KEY: Final = "UNKNOWN_KEY"
REVOKED_KEY: Final = "REVOKED_KEY"
BAD_SIGNATURE: Final = "BAD_SIGNATURE"
UNSUPPORTED_VERSION: Final = "UNSUPPORTED_VERSION"

_EVENT_FIELDS: Final = frozenset(
    {
        "decision_id", "tenant_id", "sequence", "event_type", "event_time", "knowledge_time",
        "payload", "payload_hash", "previous_hash", "event_hash", "schema_version",
        "signing_key_id", "signature", "simulated",
    }
)  # fmt: skip
_MANIFEST_FIELDS: Final = frozenset(
    {"manifest_version", "decision_id", "events", "head_hash", "signing_key_id", "signature", "exported_at"}
)  # fmt: skip


class _NameTwice(Exception):
    """An object in the file has the same name twice."""


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise _NameTwice
    return found


def _result(
    status: str, checked: int, failed_sequence: int | None = None, detail: str = ""
) -> dict[str, Any]:
    return {
        "valid": status == VALID,
        "status": status,
        "checked_events": checked,
        "first_failed_sequence": failed_sequence,
        "detail": detail,
    }


def _moment(text: Any) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else None


def _check_signature(
    keys: KeyRing, key_id: Any, signature: Any, message: bytes, signed_at: Any
) -> tuple[str, str]:
    """Status and detail for one signature. ``VALID`` when it holds."""
    record: PublicKeyRecord | None = keys.get(key_id) if isinstance(key_id, str) else None
    if record is None:
        return UNKNOWN_KEY, f"signing key {key_id!r} is not in the key history"
    if record.status == REVOKED:
        return REVOKED_KEY, f"signing key {record.key_id} was revoked"
    try:
        raw = b64url_decode(signature)
    except (ValueError, TypeError):
        return BAD_SIGNATURE, "the signature is not base64url"
    if not record.verify(raw, message):
        return BAD_SIGNATURE, "the signature does not match the content"
    moment = _moment(signed_at)
    if moment is None or not record.covers(moment):
        return BAD_SIGNATURE, f"signing key {record.key_id} was not in use at {signed_at}"
    return VALID, ""


def _sequence_problem(sequences: list[Any]) -> tuple[str, int, str] | None:
    for index, sequence in enumerate(sequences):
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            return TAMPERED, index, "a sequence number is not an integer"
    if sorted(sequences) == list(range(len(sequences))):
        # Every event is here; the only possible fault is their order.
        for index, sequence in enumerate(sequences):
            if sequence != index:
                return REORDERED, index, f"event {sequence} appears where event {index} belongs"
        return None
    for index, sequence in enumerate(sequences):
        if sequence > index:
            return EVENT_MISSING, index, f"event {index} is missing"
        if sequence < index:
            return REORDERED, index, f"event {sequence} appears where event {index} belongs"
    return None


def verify_manifest(manifest: Any, keys: KeyRing) -> dict[str, Any]:
    """Check hashes, order, completeness and signatures. Returns a ``PassportVerification``."""
    if not isinstance(manifest, Mapping) or not set(manifest) >= _MANIFEST_FIELDS:
        return _result(TAMPERED, 0, None, "this is not a Passport manifest")
    if manifest["manifest_version"] != chain.MANIFEST_VERSION:
        return _result(UNSUPPORTED_VERSION, 0, None, "this manifest version is not supported")
    events = manifest["events"]
    if not isinstance(events, list) or not events:
        return _result(EVENT_MISSING, 0, 0, "the manifest holds no events")
    for index, event in enumerate(events):
        if not isinstance(event, Mapping) or not set(event) >= _EVENT_FIELDS:
            return _result(TAMPERED, 0, index, "an event has lost fields")
        if event["schema_version"] != chain.EVENT_SCHEMA_VERSION:
            return _result(UNSUPPORTED_VERSION, 0, index, "this event version is not supported")
    problem = _sequence_problem([event["sequence"] for event in events])
    if problem is not None:
        return _result(problem[0], 0, problem[1], problem[2])

    previous_hash: str | None = None
    for index, event in enumerate(events):
        try:
            payload_hash = chain.payload_hash(event["payload"])
            recomputed = chain.event_hash(event)
            message = chain.event_signing_bytes(event)
        except (TypeError, ValueError, RecursionError):
            return _result(TAMPERED, index, index, "the event holds a value that was never signed")
        if event["decision_id"] != manifest["decision_id"]:
            return _result(TAMPERED, index, index, "the event belongs to another decision")
        if event["tenant_id"] != events[0]["tenant_id"]:
            return _result(TAMPERED, index, index, "the events belong to different tenants")
        if event["payload_hash"] != payload_hash:
            return _result(TAMPERED, index, index, "the payload does not match its hash")
        if event["previous_hash"] != previous_hash:
            return _result(TAMPERED, index, index, "the link to the previous event is broken")
        if event["event_hash"] != recomputed:
            return _result(TAMPERED, index, index, "the event does not match its hash")
        status, detail = _check_signature(
            keys, event["signing_key_id"], event["signature"], message, event["knowledge_time"]
        )
        if status != VALID:
            return _result(status, index, index, detail)
        previous_hash = recomputed

    checked = len(events)
    if manifest["head_hash"] != previous_hash:
        return _result(
            EVENT_MISSING, checked, checked, "events after the last one shown are missing"
        )
    try:
        message = chain.manifest_signing_bytes(manifest)
    except (TypeError, ValueError, RecursionError):
        return _result(TAMPERED, checked, None, "the manifest holds a value that was never signed")
    status, detail = _check_signature(
        keys, manifest["signing_key_id"], manifest["signature"], message, manifest["exported_at"]
    )
    if status != VALID:
        return _result(status, checked, None, f"manifest: {detail}")
    return _result(VALID, checked, None, "every hash, link and signature holds")


def verify_text(text: str | bytes, keys: KeyRing) -> dict[str, Any]:
    """Check a manifest as it stands in its file. Raises ``ValueError`` when it is not JSON.

    A name that stands twice in one object is refused: a program keeps one of the two values
    and a person may read the other, so a genuine record could be made to look different.
    """
    try:
        manifest = json.loads(text, object_pairs_hook=_once)
    except _NameTwice:
        return _result(TAMPERED, 0, None, "a name stands twice in one object of the file")
    except RecursionError:
        raise ValueError("the file is nested too deeply") from None
    return verify_manifest(manifest, keys)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write(__doc__ or "")
        return 2
    keys = KeyRing.from_wire(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    result = verify_text(Path(argv[0]).read_bytes(), keys)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0 if result["valid"] else 1


if __name__ == "__main__":  # pragma: no cover - thin command-line wrapper
    raise SystemExit(main(sys.argv[1:]))
