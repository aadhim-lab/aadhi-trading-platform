"""The signer: the only place a private key is used.

It signs Passport events and export manifests and does nothing else. It has no client for
the order manager, a venue or any other service, so it cannot create an order.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from aadhi_passport import chain
from aadhi_passport.keys import SigningKey, b64url_encode

__all__ = ["Signer"]


class Signer:
    def __init__(self, key: SigningKey) -> None:
        self._key = key

    @property
    def key_id(self) -> str:
        return self._key.key_id

    def sign_event(self, unsigned: Mapping[str, Any]) -> dict[str, Any]:
        """Return the event with ``signing_key_id``, ``event_hash`` and ``signature`` set."""
        event = {k: v for k, v in unsigned.items() if k not in ("event_hash", "signature")}
        event["signing_key_id"] = self._key.key_id
        message = chain.event_signing_bytes(event)
        event["event_hash"] = chain.event_hash(event)
        event["signature"] = b64url_encode(self._key.private.sign(message))
        return event

    def sign_manifest(
        self, decision_id: str, events: list[dict[str, Any]], exported_at: datetime
    ) -> dict[str, Any]:
        """A portable manifest of a whole chain, signed over its head hash and contents."""
        if not events:
            raise ValueError("a manifest needs at least one event")
        manifest: dict[str, Any] = {
            "manifest_version": chain.MANIFEST_VERSION,
            "decision_id": decision_id,
            "events": events,
            "head_hash": events[-1]["event_hash"],
            "signing_key_id": self._key.key_id,
            "exported_at": chain.wire_time(exported_at),
        }
        message = chain.manifest_signing_bytes(manifest)
        manifest["signature"] = b64url_encode(self._key.private.sign(message))
        return manifest
