"""The hash chain: how an event is hashed and what a signature covers.

Shared by the signer and the verifier so both compute the same bytes. Everything here works
on the wire form of an event (plain JSON values), because that is what an outside verifier
receives. Nothing in this module can sign.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from aadhi_sdk.canonical import canonical_bytes, sha256_hex

__all__ = [
    "EVENT_SCHEMA_VERSION",
    "MANIFEST_VERSION",
    "event_hash",
    "event_signing_bytes",
    "manifest_signing_bytes",
    "payload_hash",
    "wire_time",
]

EVENT_SCHEMA_VERSION: Final = 1
MANIFEST_VERSION: Final = 1

_EVENT_UNSIGNED: Final = frozenset({"event_hash", "signature"})
_MANIFEST_UNSIGNED: Final = frozenset({"signature"})


def wire_time(moment: datetime) -> str:
    """RFC 3339 in UTC, exactly as the contract models write it."""
    if moment.tzinfo is None:
        raise ValueError("a timestamp needs a time zone")
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def payload_hash(payload: Mapping[str, Any]) -> str:
    return sha256_hex(dict(payload))


def event_signing_bytes(event: Mapping[str, Any]) -> bytes:
    """Canonical JSON of every field except ``event_hash`` and ``signature``."""
    return canonical_bytes({k: v for k, v in event.items() if k not in _EVENT_UNSIGNED})


def event_hash(event: Mapping[str, Any]) -> str:
    """SHA-256 of the signed bytes, so the hash and the signature cover the same content."""
    return sha256_hex({k: v for k, v in event.items() if k not in _EVENT_UNSIGNED})


def manifest_signing_bytes(manifest: Mapping[str, Any]) -> bytes:
    """Canonical JSON of the manifest without its own signature."""
    return canonical_bytes({k: v for k, v in manifest.items() if k not in _MANIFEST_UNSIGNED})
