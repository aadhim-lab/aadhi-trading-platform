"""Stable, time-ordered identifiers.

An ID is ``<prefix>_<26 characters>``: the prefix names the entity and the rest is a
UUIDv7 in lowercase Crockford base32. IDs sort by creation time and reveal nothing else.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from datetime import UTC, datetime

__all__ = ["ID_PATTERN", "PREFIXES", "derived_id", "id_timestamp", "is_valid_id", "new_id"]

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
ID_PATTERN = re.compile(r"^[a-z]{2,5}_[0-9a-hjkmnp-tv-z]{26}$")

# One prefix per entity. Add new prefixes here so they stay unique across services.
PREFIXES: dict[str, str] = {
    "tenant": "ten", "user": "usr", "account": "acc", "connection": "con",
    "instrument": "ins", "strategy": "str", "strategy_version": "stv",
    "backtest": "bt", "evaluation": "evl", "promotion": "prm",
    "mandate": "man", "risk_policy": "rpl", "risk_decision": "rsk",
    "reservation": "rsv", "halt": "hlt", "intent": "int", "order": "ord",
    "fill": "fil", "bot": "bot", "entry": "led", "posting_group": "pg",
    "reconciliation_case": "rec", "report": "rpt", "import": "imp", "trade": "trd",
    "signal": "sig", "decision": "dec", "candidate": "cnd", "attestation": "att",
    "export": "exp", "replay": "rpy", "tca": "tca", "audit": "aud", "event": "evt",
    "incident": "inc", "alert": "alr", "stream_ticket": "stk",
    "calibration": "cal", "model_change": "mch", "journal_note": "note", "reconciliation": "rcn",
    "session": "ses", "invitation": "inv", "service": "svc",
    "watchlist": "wl", "price_alert": "pal", "corporate_action": "cact",
    "assistant_run": "run",
    "limit_breach": "lbr",
    "external_activity": "xact",
    "fx_rate": "fxr",
    "guided_start": "gst",
    "permit": "prt",
    "signal_source": "sgs", "signal_key": "sgk",
    "identity_provider": "idp", "organization_sign_in": "osi",
    "email": "eml",
}  # fmt: skip

_lock = threading.Lock()
_last_ms = 0
_last_rand = 0


def _uuid7_int() -> int:
    """128-bit UUIDv7 value, strictly increasing within this process."""
    global _last_ms, _last_rand
    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            _last_rand = int.from_bytes(os.urandom(10), "big") & ((1 << 74) - 1)
        else:
            _last_rand += 1 + (os.urandom(1)[0] & 0x0F)
            if _last_rand >= 1 << 74:
                _last_ms += 1
                _last_rand = int.from_bytes(os.urandom(10), "big") & ((1 << 74) - 1)
        rand_a = _last_rand >> 62
        rand_b = _last_rand & ((1 << 62) - 1)
        return (_last_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b


def _encode(value: int) -> str:
    chars = []
    for _ in range(26):
        chars.append(_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_id(entity: str) -> str:
    """New ID for a registered entity name, for example ``new_id("order")``."""
    try:
        prefix = PREFIXES[entity]
    except KeyError:
        raise ValueError(
            f"unknown entity {entity!r}; register its prefix in ids.PREFIXES"
        ) from None
    return f"{prefix}_{_encode(_uuid7_int())}"


def derived_id(entity: str, at: datetime, name: str) -> str:
    """The ID of a record that a rule creates, not a request: the same on every machine.

    For reference records that come into being on a schedule, such as the contract of a
    month on the simulated exchange, where every service must arrive at the same ID without
    asking anyone. ``at`` is when the record came into being and ``name`` is its natural key
    within the entity. Everything else gets ``new_id``.
    """
    try:
        prefix = PREFIXES[entity]
    except KeyError:
        raise ValueError(
            f"unknown entity {entity!r}; register its prefix in ids.PREFIXES"
        ) from None
    if at.tzinfo is None:
        raise ValueError("a derived ID needs a time with a time zone")
    millis = int(at.timestamp() * 1000)
    if not 0 <= millis < 1 << 48:
        raise ValueError("the time of a derived ID is out of range")
    digest = int.from_bytes(hashlib.sha256(f"{entity}|{name}".encode()).digest()[:10], "big")
    rest = digest & ((1 << 74) - 1)
    value = (
        (millis << 80)
        | (0x7 << 76)
        | ((rest >> 62) << 64)
        | (0b10 << 62)
        | (rest & ((1 << 62) - 1))
    )
    return f"{prefix}_{_encode(value)}"


def is_valid_id(value: object, entity: str | None = None) -> bool:
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        return False
    return entity is None or value.startswith(PREFIXES[entity] + "_")


def id_timestamp(value: str) -> datetime:
    """Creation time embedded in an ID."""
    if not ID_PATTERN.match(value):
        raise ValueError("not a valid ID")
    number = 0
    for char in value.split("_", 1)[1]:
        number = (number << 5) | _ALPHABET.index(char)
    return datetime.fromtimestamp((number >> 80) / 1000, tz=UTC)
