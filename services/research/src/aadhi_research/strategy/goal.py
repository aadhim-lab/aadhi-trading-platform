"""The goal of a strategy: its market, objective, money and largest loss.

The author states it before the rules, in a form, in plain words or in both. This module
puts the two together without choosing between them when they differ, and compares the
rules with the goal. Everything here is a fixed rule. A caution points at something the
author should look at; it is not advice and says nothing about what the rules will earn.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_contracts.base import format_decimal

from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.spec import (
    MARKETS,
    DcaParams,
    Goal,
    GridParams,
    Issue,
    RebalanceParams,
    RulesParams,
    StrategySpec,
    tuning_combinations,
    with_parameters,
)

__all__ = ["MARKET_OPTIONS", "OBJECTIVES", "cautions", "combine", "describe_goal", "outside"]

K = models.StrategyKind
M = models.StrategyMarket
Aim = models.StrategyObjective

MARKET_OPTIONS: Final = (
    models.StrategyMarketOption(
        market=M.SHARES, title="Indian shares and exchange traded funds",
        asset_classes=sorted(MARKETS[M.SHARES]), currencies=["INR"],
    ),
    models.StrategyMarketOption(
        market=M.CRYPTO, title="Crypto coins",
        asset_classes=sorted(MARKETS[M.CRYPTO]), currencies=["INR", "USDT"],
    ),
)  # fmt: skip


def _option(objective: Aim, title: str, description: str, *kinds: K) -> models.StrategyObjectiveOption:  # fmt: skip
    return models.StrategyObjectiveOption(objective=objective, title=title, description=description, kinds=list(kinds))  # fmt: skip


OBJECTIVES: Final = (
    _option(Aim.BUY_REGULARLY, "Buy a little at a time",
            "Spread the buying over time instead of choosing one moment.", K.DCA),
    _option(Aim.FOLLOW_RISES, "Follow a rise",
            "Buy once a price is already rising and leave when it turns.",
            K.TREND_FOLLOWING, K.MOMENTUM, K.BREAKOUT, K.CUSTOM_RULES),
    _option(Aim.BUY_DIPS, "Buy after a fall",
            "Buy when a price has fallen quickly and sell when it has recovered.",
            K.MEAN_REVERSION, K.GRID, K.CUSTOM_RULES),
    _option(Aim.TRADE_A_RANGE, "Trade inside a range",
            "Buy low and sell higher while a price moves between two values.",
            K.GRID, K.MEAN_REVERSION, K.CUSTOM_RULES),
    _option(Aim.KEEP_A_MIX, "Keep a fixed mix",
            "Hold several instruments in fixed shares and trade back to them.", K.REBALANCING),
    _option(Aim.OWN_RULES, "Something of my own",
            "Rules that follow none of these.",
            K.TREND_FOLLOWING, K.MOMENTUM, K.BREAKOUT, K.MEAN_REVERSION, K.CUSTOM_RULES, K.GRID,
            K.DCA, K.REBALANCING),
)  # fmt: skip

_OBJECTIVE: Final = {option.objective: option for option in OBJECTIVES}
_MARKET: Final = {option.market: option for option in MARKET_OPTIONS}
_NAMES: Final = {
    "market": "the market",
    "objective": "what the rules should do",
    "capital": "the money",
    "max_loss": "the largest loss",
}


def _money(amount: Decimal, currency: str) -> str:
    return f"{format_decimal(amount)} {currency}"


def _same(first: Any, second: Any) -> bool:
    if isinstance(first, Mapping) and isinstance(second, Mapping):
        try:
            return models.Money.model_validate(first) == models.Money.model_validate(second)
        except ValueError:
            return False
    return bool(first == second)


def combine(
    form: Mapping[str, Any], words: Mapping[str, Any]
) -> tuple[dict[str, Any], list[Issue]]:
    """The two goals as one, and an issue for each value they disagree on. Neither wins."""
    goal = {name: value for name, value in words.items() if value is not None}
    issues = []
    for name, value in form.items():
        if value is None:
            continue
        if name in goal and not _same(goal[name], value):
            issues.append(Issue(
                path=f"goal.{name}", code="goal_differs",
                message=f"The text and the form say different things about {_NAMES[name]}. Change one of them.",
            ))  # fmt: skip
        goal[name] = value
    return goal, issues


def describe_goal(goal: Goal) -> str:
    return (
        f"Written for {_MARKET[goal.market].title}, to do this: {_OBJECTIVE[goal.objective].title.lower()}. "
        f"A bot of it may use up to {_money(goal.capital.amount, goal.capital.currency)} "
        f"and be allowed to lose up to {_money(goal.max_loss.amount, goal.max_loss.currency)}."
    )


def outside(goal: Goal | None, asset_class: models.AssetClass, symbol: str) -> str | None:
    """Why the goal does not cover this instrument, or None when it does."""
    if goal is None or asset_class in MARKETS[goal.market]:
        return None
    return f"{symbol} is not in the market this strategy is written for: {_MARKET[goal.market].title}."  # fmt: skip


def _at_risk(spec: StrategySpec, capital: Decimal) -> Decimal | None:
    """What is lost before costs if everything the rules can hold is sold at its stop, with no
    gap. None when nothing in the rules stops a loss."""
    stops = [p for p in (spec.risk.stop_loss_pct, spec.risk.trailing_stop_pct) if p is not None]
    params = spec.params
    if isinstance(params, RebalanceParams) or not stops:
        return None
    if isinstance(params, GridParams):
        if spec.risk.stop_loss_pct is None:  # a grid has no trailing stop
            return None
        step = CONTEXT.divide(params.upper - params.lower, Decimal(params.levels - 1))
        stop = params.lower * (1 - spec.risk.stop_loss_pct / 100)
        return sum(
            (CONTEXT.divide(params.order_amount * (price - stop), price)
             for price in (params.lower + step * k for k in range(params.levels - 1))),
            Decimal(0),
        )  # fmt: skip
    if isinstance(params, DcaParams):
        used = capital if params.max_buys is None else min(capital, params.amount * params.max_buys)
        if params.dip is not None:
            # Every buy can be the larger one, the buys are counted for each instrument, and
            # the rules do not know how many instruments there will be. So all the money.
            used = capital
    else:
        assert isinstance(params, RulesParams)
        used = capital * params.allocation_pct / 100
        if spec.contracts is not None and spec.contracts.kind != "FUTURE":
            # The contracts before may have lost almost up to the stop, and the option bought
            # then can lose all that was paid for it before the stop is met.
            return min(capital, used + used * min(stops) / 100)
    return used * min(stops) / 100


def cautions(spec: StrategySpec) -> list[str]:
    """What the author should look at: the rules set against the goal they stated."""
    goal = spec.goal
    if goal is None:
        return []
    found = []
    option = _OBJECTIVE[goal.objective]
    if spec.kind not in option.kinds:
        found.append(f"You chose: {option.title.lower()}. These rules do something else. Check that they are the ones you want.")  # fmt: skip
    if spec.contracts is not None and spec.contracts.kind == "PUT" and goal.objective is Aim.FOLLOW_RISES:  # fmt: skip
        found.append(f"You chose: {option.title.lower()}. These rules buy a put, which gains when the price falls. Check that they are the ones you want.")  # fmt: skip
    limit = _money(goal.max_loss.amount, goal.max_loss.currency)
    choices = [spec, *(with_parameters(spec, each) for each in tuning_combinations(spec))]
    losses = [_at_risk(each, goal.capital.amount) for each in choices]
    lost = None if None in losses else max(loss for loss in losses if loss is not None)
    if lost is None:
        found.append(f"Nothing in these rules sells a holding because it has lost money, so what is held can lose more than {limit}.")  # fmt: skip
    elif lost > goal.max_loss.amount:
        shown = lost.quantize(Decimal("0.01"))
        if spec.contracts is not None and spec.contracts.kind != "FUTURE":
            found.append(f"An option can lose all that was paid for it before its stop is met, also after earlier ones lost. About {_money(shown, goal.capital.currency)} can be lost that way before costs. That is more than your largest loss of {limit}.")  # fmt: skip
        else:
            found.append(f"If everything these rules can hold is sold at its stop, about {_money(shown, goal.capital.currency)} is lost before costs. That is more than your largest loss of {limit}.")  # fmt: skip
    return found
