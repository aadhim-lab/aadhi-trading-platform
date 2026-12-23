"""Canonical JSON and hashing.

Intent hashes, candidate hashes, Passport event hashes and audit hashes must be computed
the same way by every service and by the independent verifier. This module is the one
implementation: RFC 8785 (JSON Canonicalization Scheme) restricted to the value types the
contracts allow. Floats are refused, because money never travels as a JSON number and a
float has no single canonical text.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from aadhi_contracts.base import ContractModel, format_decimal

__all__ = ["canonical_bytes", "canonical_json", "hash_excluding", "sha256_hex"]

_MAX_SAFE_INTEGER = 2**53 - 1


def _normalise(value: Any) -> Any:
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE_INTEGER:
            raise ValueError("integer outside the interoperable range; send it as a string")
        return value
    if isinstance(value, float):
        raise TypeError("floats cannot be canonicalised; use a decimal string")
    if isinstance(value, Decimal):
        return format_decimal(value)
    if isinstance(value, datetime):
        raise TypeError("pass timestamps as they appear on the wire (a contract model or string)")
    if isinstance(value, ContractModel):
        return _normalise(value.to_wire())
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("object keys must be strings")
            out[key] = _normalise(item)
        return out
    if isinstance(value, list | tuple):
        return [_normalise(item) for item in value]
    if hasattr(value, "value") and isinstance(value.value, str):  # enums
        return value.value
    raise TypeError(f"cannot canonicalise {type(value).__name__}")


def _sort_key(key: str) -> bytes:
    # RFC 8785 orders object keys by UTF-16 code units.
    return key.encode("utf-16-be")


def _emit(value: Any) -> str:
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: _sort_key(kv[0]))
        body = ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_emit(v)}" for k, v in items)
        return "{" + body + "}"
    if isinstance(value, list):
        return "[" + ",".join(_emit(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def canonical_json(value: Any) -> str:
    """Canonical JSON text of a contract model or plain JSON-like value."""
    return _emit(_normalise(value))


def canonical_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def sha256_hex(value: Any) -> str:
    """Lowercase hex SHA-256 of the canonical JSON of ``value``."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def hash_excluding(value: Any, *fields: str) -> str:
    """Hash a record without some of its top-level fields (for example its own hash)."""
    data = _normalise(value)
    if not isinstance(data, dict):
        raise TypeError("hash_excluding needs an object")
    return sha256_hex({k: v for k, v in data.items() if k not in fields})
