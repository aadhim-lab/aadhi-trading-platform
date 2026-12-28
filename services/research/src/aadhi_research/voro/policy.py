"""VORO policy: the thresholds a candidate is held to. Versioned, so a decision can be
replayed against the exact policy that made it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from typing import Any, Final

__all__ = [
    "DEFAULT_POLICY",
    "POLICIES",
    "POLICY_V1",
    "POLICY_V2",
    "SCHEDULED_POLICY",
    "SCHEDULED_POLICY_V1",
    "PolicyBook",
    "VoroPolicy",
]


@dataclass(frozen=True, slots=True)
class VoroPolicy:
    version: str
    edge_required: bool
    """True for strategies that claim an edge (a forecast). False for rule-driven schedules
    such as cost averaging and rebalancing, which are held to a cost budget instead."""
    min_confidence: Decimal
    min_net_edge_rate: Decimal
    """Least conservative net edge, as a fraction of notional."""
    uncertainty_weight: Decimal
    """Share of the distance from the expected to the adverse forecast taken off the edge."""
    max_cost_rate: Decimal
    """Most a trade may cost, as a fraction of notional, when no edge is claimed."""
    max_quote_age_seconds: int
    max_participation: Decimal = Decimal("0.25")
    """Largest order as a share of the size shown at the touch. Beyond it the book is too
    thin for the cost estimate to mean anything."""
    scored: bool = False
    """Whether a candidate that shows an edge gets an opportunity score with its scenarios."""
    inventory_required: bool = False
    """Whether a sale that is not a short sale has to show what the account holds to sell."""
    settlement_required: bool = False
    """Whether the currency the account settles in has to be known. Where it is not required,
    a candidate that does not state one is costed as if it settled in its own currency."""

    def __post_init__(self) -> None:
        if not (0 <= self.min_confidence <= 1 and 0 <= self.uncertainty_weight <= 1):
            raise ValueError("min_confidence and uncertainty_weight are between 0 and 1")
        if (
            self.min_net_edge_rate < 0
            or self.max_cost_rate < 0
            or self.max_quote_age_seconds <= 0
            or self.max_participation <= 0
        ):
            raise ValueError("thresholds cannot be negative")

    def to_wire(self) -> dict[str, Any]:
        wire = {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(self).items()}
        for name in ("scored", "inventory_required", "settlement_required"):
            if not wire[name]:
                del wire[name]  # a policy from before these existed reads as it always has
        return wire


POLICY_V1: Final = VoroPolicy(
    version="voro-policy@1",
    edge_required=True,
    min_confidence=Decimal("0.55"),
    min_net_edge_rate=Decimal("0.0005"),
    uncertainty_weight=Decimal("0.5"),
    max_cost_rate=Decimal("0.005"),
    max_quote_age_seconds=5,
)
POLICY_V2: Final = replace(POLICY_V1, version="voro-policy@2", scored=True, inventory_required=True)
"""The thresholds of @1. What @2 adds: every candidate with an edge is scored, and a sale has
to show the holding it sells from or say that it is a short sale."""
DEFAULT_POLICY: Final = replace(
    POLICY_V2,
    version="voro-policy@3",
    settlement_required=True,
)
"""@3 asks for the account's settlement currency: not known means no estimate, never "the
same"."""
SCHEDULED_POLICY_V1: Final = VoroPolicy(
    version="voro-scheduled@1",
    edge_required=False,
    min_confidence=Decimal("0"),
    min_net_edge_rate=Decimal("0"),
    uncertainty_weight=Decimal("0.5"),
    max_cost_rate=Decimal("0.005"),
    max_quote_age_seconds=5,
)


SCHEDULED_POLICY: Final = replace(
    SCHEDULED_POLICY_V1,
    version="voro-scheduled@2",
    settlement_required=True,
)

POLICIES: Final = {
    policy.version: policy
    for policy in (POLICY_V1, POLICY_V2, DEFAULT_POLICY, SCHEDULED_POLICY_V1, SCHEDULED_POLICY)
}
"""Every policy version that has ever decided, so an old decision can be replayed against
the policy that made it. A version is never changed or removed; a change is a new version."""


class PolicyBook:
    """Policy by strategy version. Anything not listed gets the default, which is the
    strict one: a strategy has to be named to be excused from showing an edge."""

    def __init__(
        self,
        default: VoroPolicy = DEFAULT_POLICY,
        by_strategy: Mapping[str, VoroPolicy] | None = None,
    ) -> None:
        self._default = default
        self._by_strategy = dict(by_strategy or {})

    def for_strategy(self, strategy_version: str) -> VoroPolicy:
        return self._by_strategy.get(strategy_version, self._default)
