"""The fixed rules of a guided start.

Everything a guided start decides is decided here, before any result is seen, and carries
a version. Changing a number means a new version. Nothing here reads a clock, a price or
a model, and nothing ranks by return: a candidate is suitable only when it passed the
research gate by a margin that counts how many strategies were tried with it and fell no
further in its test than the person accepts, and among suitable candidates the one that fell
least is named.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from statistics import NormalDist
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

from aadhi_research.strategy.templates import TEMPLATES

__all__ = [
    "CURRENCY", "FOLDS", "LOOKBACK_DAYS", "MARKETS", "MAX_AMOUNT", "MAX_LOSS_PCT", "MIN_LOSS_PCT",
    "NOTES", "PERMISSION_DAYS", "REAL_PRICES", "RULES_VERSION", "TEMPLATE_IDS", "MarketRule", "candidate_spec",
    "checks", "choose", "holds_among", "keep_or_choose", "limits", "share_of", "template", "tried_together",
]  # fmt: skip

RULES_VERSION: Final = "guided-start@3"
_NOT_COUNTED: Final = frozenset({"guided-start@1", "guided-start@2"})
"""Versions whose plans are judged without counting how many strategies were tried. A plan
keeps the rules it was made with, also in its daily checks."""
LUCK: Final = 0.05
"""The research gate's range of likely results leaves this share of results below it. With
several strategies tried, this is the chance that is left to all of them together."""
CURRENCY: Final = "INR"
MIN_LOSS_PCT: Final = Decimal(2)
MAX_LOSS_PCT: Final = Decimal(30)
MAX_AMOUNT: Final = Decimal(100_000_000)
LOOKBACK_DAYS: Final = 1095
FOLDS: Final = 5
PERMISSION_DAYS: Final = 30
_HALF: Final = Decimal(2)
RISK_COLLAR_PCT: Final = Decimal(5)
"""Risk counts a market order at the worst price its collar allows, and 5 percent is the
collar of a policy that sets none. The bot's own budget is the amount less that margin, so a
buy of the whole budget still fits inside a mandate for the amount."""

G = models.GuidedMarket


@dataclass(frozen=True, slots=True)
class MarketRule:
    """One instrument of a market of the guided start, named beforehand. Its prices come from
    the first of ``places`` (venue, symbol) that has prices the person may see."""

    market: models.GuidedMarket
    places: tuple[tuple[str, str], ...]
    cost_model: str


# Named before any test, and few: every one more widens the margin each has to pass by. The
# coins are those the platform has rupee prices for. Crypto first: it is where the person
# starts. A real exchange's prices come before generated ones, for the few who may use them (ADR 0044).
# Whatever the prices, the simulated venue is the only one that takes orders.
MARKETS: Final[tuple[MarketRule, ...]] = (
    *(
        MarketRule(G.CRYPTO_SPOT, (("COINDCX", coin), ("SIM", coin)), "in-crypto-spot-v1")
        for coin in ("BTCINR", "ETHINR", "SOLINR", "XRPINR")
    ),
    MarketRule(G.SHARES, (("SIM", "SIMINDEXETF"),), "in-equity-delivery-v1"),
)
# Templates that sell at a stop below the cost of the position. Regular buying, grids and
# rebalancing have no such stop, so the accepted loss could not be turned into their rules.
# The slow average cross is left out since version 3: on daily candles it trades too rarely to
# reach the trades the gate asks for, and would only widen the margin of the others.
TEMPLATE_IDS: Final = (
    "trend-fast-average-cross", "breakout-channel", "mean-reversion-rsi", "pullback-in-uptrend",
    "price-band-return",
)  # fmt: skip

NOTES: Final = (
    "Every figure is from a test on past prices in simulation, after the costs of the cost model. "
    "It is not a forecast, and passing the test does not mean a strategy will make money.",
    "Several strategies were tried and at most one is named. The one picked from several looks "
    "better than it is. So the more are tried, the wider the margin each has to pass by.",
    "The fall seen in a test can be exceeded. A stop sells after the price has passed it, so a "
    "price that jumps loses more than the stop.",
)

REAL_PRICES: Final = (
    "The prices are real {provider} prices. The money and every order are simulated, and no order "
    "is sent to {provider}."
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


def tried_together(plan: models.GuidedStartPlan) -> int:
    """How many strategies a pass in this plan has to be held against. One that could not be
    tested counts too, so that the margin is fixed before any result is seen."""
    return 1 if plan.rules_version in _NOT_COUNTED else max(1, plan.candidates_tried)


def holds_among(tried: int, return_pct: Decimal | None, return_low_pct: Decimal | None) -> bool:
    """Whether a result stays above zero once ``tried`` strategies are counted.

    The gate asks that the low end of the likely results, below which one in twenty falls, is
    above zero. The best of many clears that by luck far more often than one in twenty. So the
    distance from the result to its low end is widened to where one in twenty times ``tried``
    falls (Bonferroni's correction, on compounded growth). For one strategy it is the gate's
    own question; for more it is never easier.
    """
    if tried <= 1:
        return True
    if return_pct is None or return_low_pct is None or return_pct <= 0 or return_low_pct <= 0:
        return False
    normal = NormalDist()
    # A ratio of two quantiles, not an amount: rounded up, so that it is the same everywhere.
    wider = Decimal(normal.inv_cdf(1 - LUCK / tried) / normal.inv_cdf(1 - LUCK)).quantize(
        Decimal("0.0001"), rounding=ROUND_UP
    )
    growth, low = (1 + return_pct / 100).ln(), (1 + return_low_pct / 100).ln()
    return growth - max(growth - low, Decimal(0)) * wider > 0


def checks(
    candidate: models.GuidedStartCandidate, max_loss_pct: Decimal, tried: int = 1
) -> list[models.GuidedStartCheck]:
    """Every check of a candidate, passed or not, in plain words. ``tried`` is how many
    strategies were tried together with it, itself included."""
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
    holds = holds_among(tried, candidate.return_pct, candidate.return_low_pct)
    plain = candidate.gate_reason or (
        "It passed the research check." if passed_gate else "It did not pass the research check."
    )
    if passed_gate and not holds:
        plain = (
            f"It would have passed the research check alone, but {tried} strategies were tried and "
            "the best of many can pass by luck. Counting that, a loss is among its likely results."
        )
    elif passed_gate and tried > 1:
        plain += f" It also held up when it was counted that {tried} strategies were tried."
    out.append(C(code="RESEARCH_GATE", passed=passed_gate and holds, plain=plain))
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


def keep_or_choose(
    candidates: Sequence[models.GuidedStartCandidate], current: str | None, *,
    practice: bool, allow_practice: bool,
) -> tuple[str | None, bool]:  # fmt: skip
    """(the candidate that may buy now, whether it is practice), for an autopilot.

    A strategy that still passes keeps its place, so nothing is swapped for another that
    merely fell a little less today. One that no longer passes is replaced by the one the
    plan's own rules would suggest, or by none. Practice is only ever named when the person
    allowed it and nothing passes, and also keeps its place.
    """
    kept = next((c for c in candidates if c.candidate_id == current), None)
    if kept is not None and not practice and kept.suitable:
        return kept.candidate_id, False
    _, suggested, fallback = choose(candidates)
    if suggested is not None:
        return suggested, False
    if not allow_practice:
        return None, False
    if kept is not None and practice and kept.status.value == "TESTED" and kept.trades:
        return kept.candidate_id, True
    return fallback, fallback is not None
