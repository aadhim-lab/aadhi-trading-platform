"""Who may do what: roles, separation of duties and what a session is allowed to reach.

Version 3.0 section 3.1. The rules are data and pure functions, so they are tested without
a server. Other services read the result from the access token (roles, account_ids,
mode_ceiling); they never ask this module.
"""

from __future__ import annotations

from collections.abc import Iterable

from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.safety import LIVE_TRADING_ENABLED

__all__ = [
    "ACCOUNT_CREATORS",
    "ACCOUNT_OVERSEERS",
    "AUDIT_READERS",
    "INDIVIDUAL_OWNER_ROLES",
    "TRADING_ROLES",
    "check_roles",
    "mode_ceiling",
    "surfaces",
]

R = models.Role

TRADING_ROLES = frozenset({R.RETAIL_TRADER, R.TRADER_OPERATOR, R.PORTFOLIO_MANAGER})
"""Roles that can be assigned accounts and act on them, in paper mode only."""

ACCOUNT_CREATORS = frozenset({R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TENANT_ADMIN})
ACCOUNT_OVERSEERS = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER, R.COMPLIANCE_OFFICER})
"""Roles that see every account of the workspace. Seeing is not acting: an administrator
has no implicit ability to trade."""
AUDIT_READERS = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER, R.COMPLIANCE_OFFICER})

INDIVIDUAL_OWNER_ROLES = (R.RETAIL_TRADER, R.RESEARCHER, R.TENANT_ADMIN)
"""A personal workspace has one person, who holds these."""

# Granted by the platform operator only, never by a workspace administrator.
_PLATFORM_GRANTED = frozenset({R.PLATFORM_SUPPORT, R.STRATEGY_PUBLISHER})

# Separation of duties in an organization: whoever sets or reviews limits does not trade
# against them.
_CONFLICTS: tuple[tuple[models.Role, models.Role], ...] = (
    (R.RISK_OFFICER, R.TRADER_OPERATOR),
    (R.RISK_OFFICER, R.PORTFOLIO_MANAGER),
    (R.COMPLIANCE_OFFICER, R.TRADER_OPERATOR),
    (R.COMPLIANCE_OFFICER, R.PORTFOLIO_MANAGER),
)


def check_roles(kind: str, roles: Iterable[models.Role]) -> list[models.Role]:
    """Validate a role set for a workspace of ``kind`` and return it in a stable order."""
    wanted = set(roles)
    if not wanted:
        raise ApiError.validation("Give at least one role.")
    if wanted & _PLATFORM_GRANTED:
        raise ApiError.forbidden("This role is granted by the platform operator only.")
    if kind == "INDIVIDUAL":
        raise ApiError.unsupported("A personal workspace has one person with fixed roles.")
    if R.RETAIL_TRADER in wanted:
        raise ApiError.validation("The retail trader role belongs to personal workspaces.")
    for first, second in _CONFLICTS:
        if first in wanted and second in wanted:
            raise ApiError(
                models.ErrorCode.VALIDATION_FAILED,
                422,
                "Request is not valid",
                f"{first.value} and {second.value} cannot be held by the same person.",
                reason_codes=["SEPARATION_OF_DUTIES"],
            )
    return sorted(wanted, key=lambda role: role.value)


def mode_ceiling(roles: Iterable[models.Role]) -> models.ExecutionMode:
    """The highest mode a session may use. Never a live mode: only research and paper exist."""
    if TRADING_ROLES.intersection(roles):
        return models.ExecutionMode.PAPER
    return models.ExecutionMode.RESEARCH


def surfaces(roles: Iterable[models.Role]) -> list[models.SurfaceStatus]:
    """What each product surface may do for this person, with the reason when it may not."""
    held = set(roles)
    can_trade = bool(held & TRADING_ROLES)

    def surface(name: str, enabled: bool, reason: str | None = None) -> models.SurfaceStatus:
        return models.SurfaceStatus(
            surface=name, enabled=enabled, reason_code=None if enabled else reason
        )

    return [
        surface("research", True),
        surface("paper_trading", can_trade, "ROLE_NOT_PERMITTED"),
        surface("live_trading", LIVE_TRADING_ENABLED, "LIVE_TRADING_DISABLED"),
        surface("broker_connections", False, "NOT_IN_BETA"),
        surface("workspace_administration", R.TENANT_ADMIN in held, "ROLE_NOT_PERMITTED"),
        surface("audit_trail", bool(held & AUDIT_READERS), "ROLE_NOT_PERMITTED"),
    ]
