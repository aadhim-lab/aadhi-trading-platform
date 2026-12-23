"""The live-trading lock.

Live execution stays disabled until broker, exchange, regulatory, security and independent
risk-validation approvals exist (execution plan rule 1, Version 3.0 section 1.2). The lock
is a constant in code, not a setting: no environment variable, database row or API call can
turn it on. Enabling live trading is a reviewed code change with its own decision record.
"""

from __future__ import annotations

from typing import Final

from aadhi_contracts import models

from aadhi_sdk.errors import ApiError

__all__ = [
    "ALLOWED_EXECUTION_VENUES",
    "LIVE_TRADING_ENABLED",
    "SIMULATED_MODES",
    "assert_execution_venue_allowed",
    "assert_simulated_mode",
    "is_simulated",
]

LIVE_TRADING_ENABLED: Final = False
"""Never read from configuration. See the module docstring."""

SIMULATED_MODES: Final = frozenset({models.ExecutionMode.RESEARCH, models.ExecutionMode.PAPER})
ALLOWED_EXECUTION_VENUES: Final = frozenset({"PAPER"})
"""Venues an order may be routed to. Only the simulated venue exists."""


def is_simulated(mode: models.ExecutionMode | str) -> bool:
    return models.ExecutionMode(mode) in SIMULATED_MODES


def assert_simulated_mode(mode: models.ExecutionMode | str) -> None:
    """Refuse any live mode. Call this wherever a mode enters the system."""
    if LIVE_TRADING_ENABLED:  # pragma: no cover - unreachable while the lock holds
        raise AssertionError("live trading must not be enabled in this build")
    if not is_simulated(mode):
        raise ApiError.live_trading_disabled()


def assert_execution_venue_allowed(venue: str) -> None:
    """Refuse routing to anything but the simulated venue."""
    if venue not in ALLOWED_EXECUTION_VENUES:
        raise ApiError.live_trading_disabled(
            f"Venue {venue} is not available. Orders are simulated on the paper venue only."
        )
