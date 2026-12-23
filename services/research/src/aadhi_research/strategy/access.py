"""Who may read and who may change research work (Version 3.0 section 3.1)."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Final, TypeVar

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import service_scope

__all__ = ["page", "request_hash", "require_read", "require_write"]

R = models.Role
_WRITE: Final = frozenset(
    {R.RESEARCHER, R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TRADER_OPERATOR, R.TENANT_ADMIN, R.STRATEGY_PUBLISHER}
)  # fmt: skip
_READ: Final = _WRITE | {R.RISK_OFFICER, R.COMPLIANCE_OFFICER}
SERVICE_READ_SCOPE: Final = "research:read"
# The order manager runs bots from strategy versions, so it reads them. It changes nothing.
_READING_SERVICES: Final = frozenset({SERVICE_READ_SCOPE, service_scope("oms")})

T = TypeVar("T")


def require_read(principal: Principal) -> None:
    if principal.actor_type == "SERVICE":
        if _READING_SERVICES.isdisjoint(principal.scopes):
            raise ApiError.forbidden()
    elif not principal.has_any_role(_READ):
        raise ApiError.forbidden()


def require_write(principal: Principal) -> None:
    """Only people build and test strategies; a service identity never does."""
    if principal.actor_type != "USER" or not principal.has_any_role(_WRITE):
        raise ApiError.forbidden()


def page[T](items: Sequence[T], ids: Sequence[str], cursor: str | None, limit: int) -> tuple[list[T], str | None]:  # fmt: skip
    """One page of ``items`` (already ordered), resuming after the ID inside ``cursor``."""
    start = 0
    if cursor:
        try:
            last = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
            start = ids.index(last) + 1
        except (ValueError, UnicodeDecodeError):
            raise ApiError.validation("The cursor is not valid.") from None
    chosen = list(items[start : start + limit])
    following = None
    if start + limit < len(items) and chosen:
        following = base64.urlsafe_b64encode(ids[start + limit - 1].encode()).decode().rstrip("=")
    return chosen, following


def request_hash(operation: str, *parts: object) -> str:
    """Fingerprint of a change, for telling a retry from a different request."""
    try:
        return sha256_hex({"op": operation, "parts": list(parts)})
    except TypeError:
        # The only thing canonical JSON refuses in a request body is a floating-point number.
        raise ApiError.validation(
            'Send numbers that have a decimal point as strings, for example "8.5".'
        ) from None
