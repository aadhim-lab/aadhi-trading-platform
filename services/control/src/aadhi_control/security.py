"""Credentials: password hashing, authenticator codes, recovery codes, secrets at rest and
the opaque tokens (refresh and invitation). No database access here, so every rule in this
module is tested on its own."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import struct
import time
from dataclasses import dataclass
from urllib.parse import quote

from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

__all__ = [
    "OpaqueToken",
    "Passwords",
    "SecretBox",
    "check_password_policy",
    "new_opaque_token",
    "new_recovery_codes",
    "new_totp_secret",
    "normalise_email",
    "otpauth_uri",
    "parse_opaque_token",
    "recovery_code_hash",
    "sha256_text",
    "totp_code",
    "verify_totp",
]

# Passwords ---------------------------------------------------------------------------------

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
_COMMON_PASSWORDS = frozenset({
    "password1234", "password12345", "passwordpassword", "123456789012", "1234567890123",
    "qwertyuiop12", "qwertyuiop123", "qwerty123456", "iloveyou1234", "letmein12345",
    "admin1234567", "administrator", "welcome12345", "changeme1234", "trustno12345",
    "abcdefghijkl", "abcd12345678", "111111111111", "000000000000", "aaaaaaaaaaaa",
})  # fmt: skip
_EMAIL = re.compile(
    r"^[^@\s,;:<>()\"\[\]]{1,64}@[^@\s,;:<>()\"\[\]]{1,189}\.[^@\s.,;:<>()\"\[\]]{2,}$"
)


def normalise_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or not _EMAIL.match(value):
        raise ApiError.validation("Enter a valid email address.")
    return value


def check_password_policy(password: str, *, email: str, display_name: str = "") -> None:
    """Refuse weak passwords: too short, a known common one, one repeated character, or one
    built from the person's own email or name."""
    problem: str | None = None
    lowered = password.lower()
    local_part = email.split("@", 1)[0].lower()
    if len(password) < PASSWORD_MIN_LENGTH:
        problem = f"Use at least {PASSWORD_MIN_LENGTH} characters."
    elif len(password) > PASSWORD_MAX_LENGTH:
        problem = f"Use at most {PASSWORD_MAX_LENGTH} characters."
    elif lowered in _COMMON_PASSWORDS or len(set(password)) < 5:
        problem = "This password is too easy to guess."
    elif (len(local_part) >= 4 and local_part in lowered) or lowered == email.lower():
        problem = "Do not use your email address in your password."
    elif len(display_name) >= 4 and display_name.lower() in lowered:
        problem = "Do not use your name in your password."
    if problem:
        raise ApiError.validation(problem)


class Passwords:
    """Argon2id password hashing. Hashing and verifying are slow on purpose; callers run
    them off the event loop."""

    def __init__(self, *, time_cost: int = 3, memory_kib: int = 65536) -> None:
        self._hasher = PasswordHasher(time_cost=time_cost, memory_cost=memory_kib, parallelism=4)
        # Verified when the email is unknown, so a wrong email costs the same time as a
        # wrong password and the response does not reveal which accounts exist.
        self._decoy = self._hasher.hash(secrets.token_urlsafe(24))

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str | None, password: str) -> bool:
        try:
            self._hasher.verify(password_hash or self._decoy, password)
        except (VerificationError, InvalidHashError):
            return False
        return password_hash is not None

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)


# Authenticator codes (RFC 6238) --------------------------------------------------------------

TOTP_DIGITS = 6
TOTP_PERIOD_SECONDS = 30
_TOTP_WINDOW = 1  # steps accepted either side, for clock drift


def _clock() -> float:
    return time.time()


def new_totp_secret() -> bytes:
    return os.urandom(20)


def totp_code(secret: bytes, step: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**TOTP_DIGITS).zfill(TOTP_DIGITS)


def verify_totp(
    secret: bytes, code: str, *, last_step: int, now: float | None = None
) -> int | None:
    """Return the matched time step, or None. A step at or before ``last_step`` is refused,
    so a code that was seen once cannot be used again."""
    current = int((_clock() if now is None else now) // TOTP_PERIOD_SECONDS)
    matched: int | None = None
    for step in range(current - _TOTP_WINDOW, current + _TOTP_WINDOW + 1):
        if hmac.compare_digest(totp_code(secret, step), code) and step > last_step:
            matched = step
    return matched


def otpauth_uri(secret: bytes, *, account: str, issuer: str) -> str:
    encoded = base64.b32encode(secret).decode("ascii").rstrip("=")
    label = quote(f"{issuer}:{account}")
    return (
        f"otpauth://totp/{label}?secret={encoded}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
    )


def totp_secret_text(secret: bytes) -> str:
    return base64.b32encode(secret).decode("ascii").rstrip("=")


# Recovery codes ----------------------------------------------------------------------------

_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def new_recovery_codes(count: int = 10) -> list[str]:
    """Ten single-use codes of about 50 bits each, shown to the person once."""
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def recovery_code_hash(code: str) -> str:
    return sha256_text("recovery:" + code.strip().lower().replace("-", "").replace(" ", ""))


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# Secrets at rest -----------------------------------------------------------------------------


class SecretBox:
    """AES-256-GCM for the few secrets the database must hold (authenticator secrets). The
    owner's ID is bound to the ciphertext, so a row copied to another user does not decrypt."""

    _VERSION = b"\x01"

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("data key must be 32 bytes")
        self._aead = AESGCM(key)

    def seal(self, plaintext: bytes, *, owner: str) -> bytes:
        nonce = os.urandom(12)
        return self._VERSION + nonce + self._aead.encrypt(nonce, plaintext, owner.encode("utf-8"))

    def open(self, sealed: bytes, *, owner: str) -> bytes:
        if sealed[:1] != self._VERSION:
            raise ValueError("unknown secret format")
        try:
            return self._aead.decrypt(sealed[1:13], sealed[13:], owner.encode("utf-8"))
        except InvalidTag as exc:
            raise ValueError("secret cannot be opened") from exc


# Opaque tokens -------------------------------------------------------------------------------
# "<kind>.<tenant_id>.<record_id>.<secret>": the tenant and record are named so the row can
# be found under row-level security; only the SHA-256 of the secret is stored, and a token
# that names the wrong tenant simply finds nothing.


@dataclass(frozen=True, slots=True)
class OpaqueToken:
    kind: str
    tenant_id: str
    record_id: str
    secret_hash: str


def new_opaque_token(kind: str, tenant_id: str, record_id: str) -> tuple[str, str]:
    """Return (token to hand out, hash to store)."""
    secret = secrets.token_urlsafe(32)
    return f"{kind}.{tenant_id}.{record_id}.{secret}", sha256_text(secret)


def parse_opaque_token(token: str, kind: str) -> OpaqueToken | None:
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != kind:
        return None
    _, tenant_id, record_id, secret = parts
    if not ID_PATTERN.match(tenant_id) or not ID_PATTERN.match(record_id):
        return None
    if not 40 <= len(secret) <= 64:
        return None
    return OpaqueToken(kind, tenant_id, record_id, sha256_text(secret))
