"""The fixed rules of a guided start.

Everything a guided start decides is decided here, before any result is seen, and carries
a version. Changing a number means a new version. Nothing here reads a clock, a price or
a model, and nothing ranks by return: a candidate is suitable only when it passed the
research gate and fell no further in its test than the person accepts, and among suitable
candidates the one that fell least is named.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

from aadhi_research.strategy.templates import TEMPLATES

__all__ = [
    "CHECK_EVERY",
    "CURRENCY",
    "FOLDS",
    "LOOKBACK_DAYS",
    "MARKETS",
    "MAX_AMOUNT",
    "MAX_LOSS_PCT",
    "MIN_LOSS_PCT",
    "NOTES",
    "PERMISSION_DAYS",
    "RULES_VERSION",
    "TEMPLATE_IDS",
    "MarketRule",
    "candidate_spec",
    "checks",
    "choose",
    "limits",
    "next_check",
    "review",
    "share_of",
    "template",
]  # fmt: skip

RULES_VERSION: Final = "guided-start@1"
CURRENCY: Final = "INR"
MIN_LOSS_PCT: Final = Decimal(2)
MAX_LOSS_PCT: Final = Decimal(30)
MAX_AMOUNT: Final = Decimal(100_000_000)
LOOKBACK_DAYS: Final = 1095
FOLDS: Final = 5
PERMISSION_DAYS: Final = 30
_HALF: Final = Decimal(2)
CHECK_EVERY: Final = timedelta(days=1)
"""How often the test of a suggestion is repeated while its bot runs."""
RISK_COLLAR_PCT: Final = Decimal(5)
"""Risk counts a market order at the worst price its collar allows, and 5 percent is the
collar of a policy that sets none. The bot's own budget is the amount less that margin, so a
buy of the whole budget still fits inside a mandate for the amount."""

G = models.GuidedMarket


@dataclass(frozen=True, slots=True)
class MarketRule:
    """Where a market of the guided start trades: one instrument, named beforehand."""

    market: models.GuidedMarket
    venue: str
    symbol: str
    cost_model: str


# One broad, liquid instrument per market on the simulated venue, the only venue that
# takes orders. Crypto first: it is where the person starts.
MARKETS: Final[tuple[MarketRule, ...]] = (
    MarketRule(G.CRYPTO_SPOT, "SIM", "BTCINR", "in-crypto-spot-v1"),
    MarketRule(G.SHARES, "SIM", "SIMINDEXETF", "in-equity-delivery-v1"),
)
# Templates that sell at a stop below the cost of the position. Regular buying, grids and
# rebalancing have no such stop, so the accepted loss could not be turned into their rules.
TEMPLATE_IDS: Final = ("trend-moving-average-cross", "breakout-channel", "mean-reversion-rsi")

NOTES: Final = (
    "Every figure is from a test on past prices in simulation, after the costs of the cost model. "
    "It is not a forecast, and passing the test does not mean a strategy will make money.",
    "Several strategies were tried on the same prices and at most one is named. The one picked "
    "from several looks better than it is.",
    "The fall seen in a test can be exceeded. A stop sells after the price has passed it, so a "
    "price that jumps loses more than the stop.",
)

_TEMPLATES: Final = {template.template_id: template for template in TEMPLATES}


def limits(amount: models.Money, max_loss_pct: Decimal) -> models.GuidedStartLimits:
    """The accepted loss in money, and the two limits that aim at it.

    Half of it is the stop of one position and half is the mandate's limit on closed
    losses: when closed trades have lost the second half the bot can buy no more, and the
    position it may still hold is stopped a further half below its cost.
    """
    step = Decimal(1).scaleb(-currency_exponent(amount.currency))
    possible = quantize_to_step(amount.amount * max_loss_pct / 100, step, Rounding.DOWN)
    loss_limit = quantize_to_step(possible / _HALF, step, Rounding.DOWN)
    stop = max_loss_pct / _HALF
    budget = quantize_to_step(amount.amount * 100 / (100 + RISK_COLLAR_PCT), step, Rounding.DOWN)
    return models.GuidedStartLimits(
        capital=amount,
        bot_capital=models.Money(amount=budget, currency=amount.currency),
        possible_loss=models.Money(amount=possible, currency=amount.currency),
        loss_limit=models.Money(amount=loss_limit, currency=amount.currency),
        stop_loss_pct=stop,
        permission_days=PERMISSION_DAYS,
        statement=(
            f"The bot can use at most {amount.amount} {amount.currency} and cannot spend more. "
            f"It sizes its orders with {budget} {amount.currency}; the rest is a margin, because "
            "the risk check counts an order at the worst price it allows. "
            f"Each position is sold when its price is {stop.normalize():f}% below what it cost. "
            f"Once closed trades have lost {loss_limit} {amount.currency} the bot can buy no more. "
            f"Together they aim at a loss of at most {possible} {amount.currency}. That is an aim, "
            "not a guarantee: a price that jumps past a stop loses more."
        ),
    )


def share_of(amount: models.Money, pct: Decimal) -> models.Money:
    """``pct`` percent of the amount, rounded up to the smallest unit of its currency."""
    step = Decimal(1).scaleb(-currency_exponent(amount.currency))
    return models.Money(
        amount=quantize_to_step(amount.amount * pct / 100, step, Rounding.UP),
        currency=amount.currency,
    )


def template(template_id: str) -> models.StrategyTemplate:
    return _TEMPLATES[template_id]


def candidate_spec(template_id: str, stop_loss_pct: Decimal) -> dict[str, Any]:
    """The template as it stands, with the stop of this guided start and nothing else changed."""
    spec: dict[str, Any] = copy.deepcopy(_TEMPLATES[template_id].spec)
    spec["risk"] = {**(spec.get("risk") or {}), "stop_loss_pct": f"{stop_loss_pct.normalize():f}"}
    return spec


def checks(
    candidate: models.GuidedStartCandidate, max_loss_pct: Decimal
) -> list[models.GuidedStartCheck]:
    """Every check of a candidate, passed or not, in plain words."""
    C = models.GuidedStartCheck
    tested = candidate.status.value == "TESTED"
    out = [
        C(
            code="TESTED",
            passed=tested,
            plain="It was tested on past prices it was not tuned on."
            if tested
            else (candidate.not_tested_reason or "It could not be tested."),
        )
    ]
    if not tested:
        return out
    passed_gate = candidate.verdict is models.BacktestVerdict.PASSES_RESEARCH_GATE
    out.append(
        C(
            code="RESEARCH_GATE",
            passed=passed_gate,
            plain=candidate.gate_reason
            or (
                "It passed the research check."
                if passed_gate
                else "It did not pass the research check."
            ),
        )
    )
    fall = candidate.worst_fall_pct
    within = fall is not None and fall <= max_loss_pct
    out.append(
        C(
            code="FALL_WITHIN_ACCEPTED_LOSS",
            passed=within,
            plain="The test gave no figure for its largest fall."
            if fall is None
            else (
                f"In the test its value fell by at most {fall.normalize():f}%. You accept "
                f"{max_loss_pct.normalize():f}%."
                + ("" if within else " That is more than you accept.")
                + " The future can exceed what a test showed."
            ),
        )
    )
    return out


def choose(candidates: Sequence[models.GuidedStartCandidate]) -> tuple[str, str | None, str | None]:
    """(outcome, suggested candidate, practice candidate).

    The suggestion is the suitable candidate that fell least in its test; ties go to the
    earlier one. Without one, the practice candidate is the tested candidate that traded
    and fell least. Returns are never compared.
    """

    def least(found: list[models.GuidedStartCandidate]) -> str | None:
        ranked = [c for c in found if c.worst_fall_pct is not None]
        if not ranked:
            return None
        return min(ranked, key=lambda c: c.worst_fall_pct or Decimal(0)).candidate_id

    suggested = least([c for c in candidates if c.suitable])
    if suggested is not None:
        return "SUGGESTED", suggested, None
    return "NONE_SUITABLE", None, least([c for c in candidates if c.status.value == "TESTED" and c.trades])  # fmt: skip


def next_check(watch: models.GuidedStartWatch | None) -> datetime | None:
    """When the bot of a plan is due for its next check; None when nothing is watched."""
    if watch is None or watch.status.value != "WATCHING":
        return None
    return (watch.last_checked_at or watch.started_at) + CHECK_EVERY


def review(
    assessment: models.BacktestAssessment, out_of_sample: models.BacktestMetrics,
    max_loss_pct: Decimal,
) -> tuple[models.GuidedStartReasonCode, str] | None:  # fmt: skip
    """Whether the reasons for a suggestion still hold on a repeat of its test.

    The same two checks that made the candidate suitable, in the same order, on the same
    test with newer prices. The bot's own loss is not looked at here: that is the mandate's
    loss limit, which the risk service enforces.
    """
    code = models.GuidedStartReasonCode
    if assessment.verdict is not models.BacktestVerdict.PASSES_RESEARCH_GATE:
        return code.NO_LONGER_PASSES_GATE, (
            "The same test on newer prices no longer passes the research check, so the "
            "reason this strategy was suggested has ended. " + assessment.plain_reason
        )
    fall = out_of_sample.max_drawdown_pct
    if fall > max_loss_pct:
        return code.FALL_ABOVE_ACCEPTED_LOSS, (
            f"In the same test on newer prices its value fell by {fall.normalize():f}%, above "
            f"the {max_loss_pct.normalize():f}% you accept, so the reason this strategy was "
            "suggested has ended."
        )
    return None
