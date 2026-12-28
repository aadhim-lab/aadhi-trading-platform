"""How a signal from outside is signed (Version 3.0 section 28.1, record 0067).

The sender signs one text: the line ``aadhi-signal/v1``, a line feed, and the canonical JSON
of the message without its ``signature``. The first line ties the signature to this purpose,
so a signature made for anything else can never pass as a signal. Every value of a message is
text, which makes its canonical JSON the same in every language: keys in order, no spaces.

The key is Ed25519. The platform only ever has the public half, so nothing it stores could be
used to send a signal.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from typing import Any, Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from aadhi_sdk.canonical import canonical_bytes

__all__ = ["DOMAIN", "is_weak", "public_key_text", "sign", "signed_bytes", "verify"]

DOMAIN: Final = b"aadhi-signal/v1\n"


_SMALL_ORDER: Final = frozenset(
    bytes.fromhex(text)
    for text in (
        "00" * 32,
        "01" + "00" * 31,
        "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
        "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
        "ec" + "ff" * 30 + "7f",
        "ed" + "ff" * 30 + "7f",
        "ee" + "ff" * 30 + "7f",
    )
)
"""The points of small order, without the sign bit. For such a "key" signatures can be made up
by anybody, so it proves nothing."""


def _decoded(text: str) -> bytes:
    """The bytes of standard base64, in its one proper spelling. The last letter has bits that
    stand for nothing; with them set, one signature or key could be written in several ways."""
    raw = base64.b64decode(text, validate=True)
    if base64.b64encode(raw).decode("ascii") != text:
        raise ValueError("not the standard spelling of this base64")
    return raw


def is_weak(public_key: str) -> bool:
    """Whether this cannot serve as a public key: not 32 bytes in standard base64, or a point
    of small order."""
    try:
        raw = _decoded(public_key)
    except (binascii.Error, ValueError):
        return True
    return len(raw) != 32 or raw[:31] + bytes([raw[31] & 0x7F]) in _SMALL_ORDER


def signed_bytes(message: Mapping[str, Any]) -> bytes:
    """The text that is signed. ``signature`` is left out of it, everything else is in."""
    return DOMAIN + canonical_bytes({k: v for k, v in message.items() if k != "signature"})


def sign(message: Mapping[str, Any], key: Ed25519PrivateKey) -> dict[str, Any]:
    """``message`` with its signature."""
    signature = base64.b64encode(key.sign(signed_bytes(message))).decode("ascii")
    return {**message, "signature": signature}


def verify(message: Mapping[str, Any], public_key: str) -> bool:
    """Whether ``message`` was signed, exactly as it is, with the key of ``public_key``."""
    try:
        signature = _decoded(str(message.get("signature", "")))
        key = Ed25519PublicKey.from_public_bytes(_decoded(public_key))
        key.verify(signature, signed_bytes(message))
    except (InvalidSignature, binascii.Error, ValueError, TypeError):
        return False
    return True


def public_key_text(key: Ed25519PrivateKey) -> str:
    """The public half, as it is registered."""
    return base64.b64encode(key.public_key().public_bytes_raw()).decode("ascii")
