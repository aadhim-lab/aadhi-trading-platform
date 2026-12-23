"""Signing keys: the public key history and how the service loads its own key.

The key history is public. It lists every key that ever signed a Passport, so a Passport
signed before a rotation still verifies. A retired key verifies only events from its own
period; a revoked key verifies nothing.

The private key never lives in the repository. In production it is read from the file named
by ``AADHI_PASSPORT_KEY_FILE``; without it the service cannot sign and says so. In
development and tests a throwaway key is made at start-up.

    python -m aadhi_passport.keys new                  a first key file, on standard output
    python -m aadhi_passport.keys rotate keys.json     the same file with a new active key
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from aadhi_passport.chain import wire_time

__all__ = [
    "ALGORITHM",
    "KeyRing",
    "PublicKeyRecord",
    "SigningKey",
    "b64url_decode",
    "b64url_encode",
    "generate_signing_key",
    "load_keys",
    "new_key_file",
    "rotate_key_file",
]

ALGORITHM: Final = "Ed25519"
ACTIVE, RETIRED, REVOKED = "ACTIVE", "RETIRED", "REVOKED"
KEY_FILE_ENV: Final = "AADHI_PASSPORT_KEY_FILE"
_EPHEMERAL_ENVIRONMENTS: Final = frozenset({"development", "test"})


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text or "=" in text:
        raise ValueError("expected unpadded base64url text")
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def _parse_time(text: Any) -> datetime:
    if not isinstance(text, str):
        raise ValueError("expected a timestamp")
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("a timestamp needs a time zone")
    return moment.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class PublicKeyRecord:
    """One entry of the public key history."""

    key_id: str
    public_key: bytes
    valid_from: datetime
    valid_to: datetime | None
    status: str

    def covers(self, moment: datetime) -> bool:
        """True when the key was the signing key at ``moment``."""
        return self.valid_from <= moment and (self.valid_to is None or moment <= self.valid_to)

    def verify(self, signature: bytes, message: bytes) -> bool:
        try:
            Ed25519PublicKey.from_public_bytes(self.public_key).verify(signature, message)
        except Exception:
            return False
        return True

    def to_wire(self) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "algorithm": ALGORITHM,
            "public_key": b64url_encode(self.public_key),
            "valid_from": wire_time(self.valid_from),
            "valid_to": wire_time(self.valid_to) if self.valid_to else None,
            "status": self.status,
        }

    @classmethod
    def from_wire(cls, entry: Mapping[str, Any]) -> PublicKeyRecord:
        if entry.get("algorithm") != ALGORITHM:
            raise ValueError(f"unsupported key algorithm {entry.get('algorithm')!r}")
        status = entry.get("status")
        if status not in (ACTIVE, RETIRED, REVOKED):
            raise ValueError(f"unknown key status {status!r}")
        public_key = b64url_decode(str(entry.get("public_key", "")))
        if len(public_key) != 32:
            raise ValueError("an Ed25519 public key is 32 bytes")
        valid_to = entry.get("valid_to")
        return cls(
            key_id=str(entry["key_id"]),
            public_key=public_key,
            valid_from=_parse_time(entry.get("valid_from")),
            valid_to=_parse_time(valid_to) if valid_to is not None else None,
            status=str(status),
        )


class KeyRing:
    """The public key history. Holds no private key."""

    def __init__(self, records: Iterable[PublicKeyRecord] = ()) -> None:
        self._records: dict[str, PublicKeyRecord] = {}
        for record in records:
            if record.key_id in self._records:
                raise ValueError(f"key {record.key_id} is listed twice")
            self._records[record.key_id] = record
        if sum(r.status == ACTIVE for r in self._records.values()) > 1:
            raise ValueError("only one key may be active")

    def get(self, key_id: str) -> PublicKeyRecord | None:
        return self._records.get(key_id)

    def add(self, record: PublicKeyRecord) -> None:
        """Add a key from the stored history. It can verify; it can never be the signer."""
        if record.key_id in self._records:
            raise ValueError(f"key {record.key_id} is listed twice")
        if record.status == ACTIVE:
            raise ValueError("a key added from the stored history may not be active")
        self._records[record.key_id] = record

    def end(self, key_id: str, valid_to: datetime) -> None:
        """Take the end of a retired key's period from the stored history, which knows
        when the service really stopped signing with it."""
        record = self._records[key_id]
        if record.status == ACTIVE:
            raise ValueError("an active key has no end")
        self._records[key_id] = PublicKeyRecord(
            record.key_id, record.public_key, record.valid_from, valid_to, record.status
        )

    def records(self) -> list[PublicKeyRecord]:
        return sorted(self._records.values(), key=lambda r: (r.valid_from, r.key_id))

    def to_wire(self) -> dict[str, Any]:
        return {"items": [record.to_wire() for record in self.records()]}

    @classmethod
    def from_wire(cls, document: Mapping[str, Any]) -> KeyRing:
        """Read the answer of ``GET /v1/passport/keys`` (or a key file without secrets)."""
        entries = document.get("items", document.get("keys"))
        if not isinstance(entries, list):
            raise ValueError("expected a list of keys under 'items'")
        return cls(PublicKeyRecord.from_wire(entry) for entry in entries)


@dataclass(frozen=True, slots=True)
class SigningKey:
    """The active private key. Only the signer holds one."""

    key_id: str
    private: Ed25519PrivateKey
    valid_from: datetime

    def public_record(self) -> PublicKeyRecord:
        raw = self.private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return PublicKeyRecord(self.key_id, raw, self.valid_from, None, ACTIVE)

    def __repr__(self) -> str:  # never show key material in logs
        return f"SigningKey(key_id={self.key_id!r})"


def _key_id(public_key: bytes) -> str:
    return "pk_" + hashlib.sha256(public_key).hexdigest()[:16]


def generate_signing_key(now: datetime | None = None) -> SigningKey:
    private_key = Ed25519PrivateKey.generate()
    raw = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return SigningKey(_key_id(raw), private_key, (now or datetime.now(UTC)).replace(microsecond=0))


def _private_entry(key: SigningKey) -> dict[str, Any]:
    raw = key.private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    return {**key.public_record().to_wire(), "private_key": b64url_encode(raw)}


def new_key_file(now: datetime | None = None) -> dict[str, Any]:
    """A key file with one new active key."""
    return {"keys": [_private_entry(generate_signing_key(now))]}


def rotate_key_file(document: Mapping[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Retire the active key (its private half is dropped) and add a new active key.

    The file cannot know when the running service stops signing with the old key: that is
    the moment it restarts with this file. With a database the service records that moment
    itself (``keyhistory``) and it replaces the end written here. Without one, stop the
    service before rotating. The end written here is rounded up to the whole second, so an
    event signed earlier in the same second is still covered.
    """
    current = now or datetime.now(UTC)
    moment = current.replace(microsecond=0)
    ended = moment if moment == current else moment + timedelta(seconds=1)
    entries: list[dict[str, Any]] = []
    for entry in document.get("keys", []):
        kept = {k: v for k, v in entry.items() if k != "private_key"}
        if kept.get("status") == ACTIVE:
            kept["status"] = RETIRED
            kept["valid_to"] = wire_time(ended)
        entries.append(kept)
    entries.append(_private_entry(generate_signing_key(moment)))
    return {"keys": entries}


def parse_key_file(document: Mapping[str, Any]) -> tuple[SigningKey | None, KeyRing]:
    entries = document.get("keys")
    if not isinstance(entries, list) or not entries:
        raise ValueError("the key file lists no keys")
    ring = KeyRing(PublicKeyRecord.from_wire(entry) for entry in entries)
    signing: SigningKey | None = None
    for entry in entries:
        if entry.get("status") != ACTIVE:
            if "private_key" in entry:
                raise ValueError(f"key {entry.get('key_id')} is not active; remove its private key")
            continue
        private_key = Ed25519PrivateKey.from_private_bytes(
            b64url_decode(str(entry.get("private_key", "")))
        )
        signing = SigningKey(str(entry["key_id"]), private_key, _parse_time(entry["valid_from"]))
        if signing.public_record().public_key != ring.get(signing.key_id).public_key:  # type: ignore[union-attr]
            raise ValueError(f"key {signing.key_id}: the private and public halves do not match")
    return signing, ring


def load_keys(environ: Mapping[str, str] | None = None) -> tuple[SigningKey | None, KeyRing]:
    """The service's signing key and the public history.

    Returns no signing key when none is configured outside development: the service then
    refuses to sign rather than inventing a key nobody can verify later.
    """
    env = os.environ if environ is None else environ
    path = env.get(KEY_FILE_ENV, "")
    if path:
        return parse_key_file(json.loads(Path(path).read_text(encoding="utf-8")))
    if env.get("AADHI_ENV", "development") in _EPHEMERAL_ENVIRONMENTS:
        key = generate_signing_key()
        return key, KeyRing([key.public_record()])
    return None, KeyRing()


def main(argv: list[str]) -> int:
    if argv[:1] == ["new"] and len(argv) == 1:
        document = new_key_file()
    elif argv[:1] == ["rotate"] and len(argv) == 2:
        document = rotate_key_file(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    else:
        sys.stderr.write(__doc__ or "")
        return 2
    sys.stdout.write(json.dumps(document, indent=2) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - thin command-line wrapper
    raise SystemExit(main(sys.argv[1:]))
