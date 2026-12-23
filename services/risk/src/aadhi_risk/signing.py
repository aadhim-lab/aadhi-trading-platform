"""The risk service's own signature on a halt (Version 3.0 section 11, kill switch).

A halt is signed with the risk service's Ed25519 key over the canonical JSON of the fields
that never change after it is created, so anyone holding the public key can tell a genuine
halt from a forged or altered one. The private key never lives in the repository: it comes
from ``AADHI_RISK_SIGNING_KEY`` or the file named by ``AADHI_RISK_SIGNING_KEY_FILE``. In
development and tests a throwaway key is made at start-up.

A halt is a safety action and is never refused for want of a key: without one the halt is
stored unsigned, the service reports not ready, and the gap is logged.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

from aadhi_sdk import canonical
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)

__all__ = ["SIGNED_FIELDS", "HaltSigner", "verify_halt"]

SIGNED_FIELDS = (
    "halt_id", "tenant_id", "scope", "scope_id", "reason", "kill_epoch", "created_by", "created_at",
)  # fmt: skip


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _message(halt: dict[str, Any]) -> bytes:
    return canonical.canonical_bytes({name: halt.get(name) for name in SIGNED_FIELDS})


def _key_id(key: Ed25519PublicKey) -> str:
    raw = key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return "risk-" + hashlib.sha256(raw).hexdigest()[:16]


class HaltSigner:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._key = private_key
        self.public_key = private_key.public_key()
        self.key_id = _key_id(self.public_key)

    @classmethod
    def from_pem(cls, pem: str) -> HaltSigner:
        key = load_pem_private_key(pem.encode("utf-8"), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise RuntimeError("the risk signing key must be an Ed25519 private key")
        return cls(key)

    @classmethod
    def ephemeral(cls) -> HaltSigner:
        return cls(Ed25519PrivateKey.generate())

    def sign(self, halt: dict[str, Any]) -> str:
        """Signature over the wire form of the halt's fixed fields."""
        return _b64url(self._key.sign(_message(halt)))


def verify_halt(halt: dict[str, Any], public_key: Ed25519PublicKey) -> bool:
    """True if ``halt`` (its wire form) carries a valid signature by ``public_key``."""
    signature = halt.get("signature")
    if not isinstance(signature, str) or not signature:
        return False
    try:
        raw = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        public_key.verify(raw, _message(halt))
    except (InvalidSignature, ValueError):
        return False
    return True
