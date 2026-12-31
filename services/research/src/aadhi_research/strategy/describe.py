"""A specification read back in plain language.

The builder shows this next to the rules, and the plain-language drafter shows it as its
interpretation, so that a person can check what will actually run.
"""

from __future__ import annotations

from decimal import Decimal

from aadhi_contracts.base import format_decimal

from aadhi_research.strategy.goal import describe_goal
from aadhi_research.strategy.spec import (
    All,
    AnyOf,
    Comparison,
    Condition,
    ContractUse,
    DcaParams,
    GapParams,
    GridParams,
    Not,
    Operand,
    RebalanceParams,
    Risk,
    RulesParams,
    StrategySpec,
)

__all__ = ["summarise"]

_INDICATOR = {
    "SMA": "{period}-bar simple average of the {source}",
    "EMA": "{period}-bar exponential average of the {source}",
    "RSI": "{period}-bar RSI",
    "ROC": "{period}-bar rate of change in percent",
    "HIGHEST": "highest {source} of {period} bars",
    "LOWEST": "lowest {source} of {period} bars",
    "ATR": "{period}-bar average true range",
    "BOLLINGER_UPPER": "upper Bollinger band ({period} bars, {width} deviations)",
    "BOLLINGER_LOWER": "lower Bollinger band ({period} bars, {width} deviations)",
}
_OP = {
    "GT": "is above", "GTE": "is at or above", "LT": "is below", "LTE": "is at or below",
    "CROSSES_ABOVE": "crosses above", "CROSSES_BELOW": "crosses below",
}  # fmt: skip


def _n(value: Decimal) -> str:
    return format_decimal(value)


def _operand(operand: Operand, params: RulesParams) -> str:
    if operand.value is not None:
        return _n(operand.value)
    if operand.indicator is not None:
        spec = params.indicators[operand.indicator]
        text = "the " + _INDICATOR[spec.type].format(
            period=spec.period, source=spec.source, width=_n(spec.width)
        )
    else:
        text = f"the {operand.price}"
    if operand.offset:
        text += f" {operand.offset} bar{'s' if operand.offset > 1 else ''} earlier"
    return text


def _condition(condition: Condition, params: RulesParams) -> str:
    if isinstance(condition, All):
        return " and ".join(f"({_condition(c, params)})" if not isinstance(c, Comparison) else _condition(c, params) for c in condition.all)  # fmt: skip
    if isinstance(condition, AnyOf):
        return " or ".join(f"({_condition(c, params)})" if not isinstance(c, Comparison) else _condition(c, params) for c in condition.any)  # fmt: skip
    if isinstance(condition, Not):
        return f"it is not true that ({_condition(condition.not_, params)})"
    assert isinstance(condition, Comparison)
    return f"{_operand(condition.left, params)} {_OP[condition.op]} {_operand(condition.right, params)}"


def _risk(risk: Risk) -> list[str]:
    parts = []
    if risk.stop_loss_pct is not None:
        parts.append(f"Sell if the price falls {_n(risk.stop_loss_pct)}% below the average cost.")
    if risk.trailing_stop_pct is not None:
        parts.append(f"Sell if the price falls {_n(risk.trailing_stop_pct)}% below its highest close since buying.")  # fmt: skip
    if risk.breakeven_after_pct is not None:
        parts.append(
            f"Once the price has closed {_n(risk.breakeven_after_pct)}% above the average cost, sell if it "
            "falls back to the average cost. Selling has its own costs, so that sale ends a little "
            "below even, and a fall that jumps past that price is sold lower."
        )
    if risk.first_target is not None:
        parts.append(
            f"Sell {_n(risk.first_target.sell_pct)}% of what is held, once, at the next price after a close "
            f"{_n(risk.first_target.rise_pct)}% above the average cost, in whole lots. The rest stays held "
            "under the other rules."
        )
    if risk.take_profit_pct is not None:
        parts.append(f"Sell if the price rises {_n(risk.take_profit_pct)}% above the average cost.")
    return parts


def _contracts(use: ContractUse) -> list[str]:
    what = {"FUTURE": "the future", "CALL": "a call at the money", "PUT": "a put at the money"}[use.kind]  # fmt: skip
    parts = [
        f"The rules read the instrument itself. What is bought is {what} on it, the one that ends next in {use.min_days} days or later.",
        f"It is sold {use.close_days} days before its end, and the next one is bought if the exit rule does not hold.",
        "Stops and targets count from the price of the contract, not of the instrument, and what earlier contracts of the same position made or lost counts too.",
    ]
    if use.kind == "FUTURE":
        parts.append("Its full value is set aside.")
    else:
        parts.append("An option can end worthless, and then all that was paid for it is lost.")
    return parts


def summarise(spec: StrategySpec) -> str:
    params = spec.params
    interval = spec.interval.value
    parts: list[str]
    if isinstance(params, RulesParams):
        parts = [f"On {interval} candles: buy when {_condition(params.entry, params)}."]
        if params.exit is not None:
            parts.append(f"Sell when {_condition(params.exit, params)}.")
        parts.append(f"Uses up to {_n(params.allocation_pct)}% of the account, split equally between the instruments.")  # fmt: skip
        if params.sizing is not None:
            sized_by = params.indicators[params.sizing.indicator]
            parts.append(
                "Buys less of an instrument the more it moves: a purchase is sized so that the usual "
                f"move of one bar (its {sized_by.period}-bar average true range) changes the account by "
                f"about {_n(params.sizing.move_pct)}%, and never uses more than the instrument's equal part."
            )
        parts += _risk(spec.risk)
        if params.exit is None and not _risk(spec.risk):
            parts.append("There is no exit rule and no stop: a position is held to the end.")
    elif isinstance(params, GridParams):
        parts = [
            f"On {interval} candles: keep {params.levels} price levels between {_n(params.lower)} and {_n(params.upper)}.",
            f"Buy {_n(params.order_amount)} worth at each level the price falls to, and sell that lot one level higher.",
            "While something is waiting to be sold, nothing is bought at that price or above it.",
        ]
        if spec.risk.stop_loss_pct is not None:
            parts.append(f"Stop and sell everything if the price closes {_n(spec.risk.stop_loss_pct)}% below the lowest level.")  # fmt: skip
        else:
            parts.append(
                "There is no stop: if the price falls below the range the strategy keeps what it bought."
            )
    elif isinstance(params, DcaParams):
        every = "every bar" if params.every_bars == 1 else f"every {params.every_bars} bars"
        whatever = "" if params.dip is not None else ", whatever the price"
        parts = [f"On {interval} candles: buy {_n(params.amount)} worth of each instrument {every}{whatever}."]  # fmt: skip
        if params.dip is not None:
            parts.append(
                f"Buy {_n(params.dip.multiple)} times as much while the price is at least "
                f"{_n(params.dip.below_pct)}% below its average of {params.dip.average_bars} bars. "
                "A price that keeps falling is bought at the larger amount every time, so at most "
                f"{_n(params.amount * params.dip.multiple * (params.max_buys or 0))} is spent on "
                "each instrument, until a take profit starts the count again."
            )
        if params.max_buys is not None:
            parts.append(f"Stop after {params.max_buys} buys.")
        if params.take_profit_pct is not None:
            parts.append(f"Sell everything when the price is {_n(params.take_profit_pct)}% above the average cost, then start again.")  # fmt: skip
        parts += _risk(spec.risk)
    elif isinstance(params, GapParams):
        parts = [
            "Watches the same share or coin on two or more exchanges. When it is cheaper on one, buys it there and sells as much at once where it is dearer.",
            f"Acts only when at least {_n(params.min_net_pct)}% of the purchase is left after the fees and taxes of both orders and an allowance for a moving price, and only when two looks in a row show the gap.",
            f"Puts {_n(params.stock_pct)}% of the money into holdings on the exchanges first, because it can only sell what it has there. Those holdings rise and fall with the price.",
            f"One purchase uses at most {_n(params.trade_pct)}% of the money.",
            "If the sale does not fill, what was bought too much is sold at the next price, and it waits longer before the next try.",
        ]
        if spec.risk.stop_loss_pct is not None:
            parts.append(f"Sell everything and stop once the whole is worth {_n(spec.risk.stop_loss_pct)}% less than the money it was given.")  # fmt: skip
        else:
            parts.append("There is no stop: it keeps its holdings however far the price falls.")
    else:
        assert isinstance(params, RebalanceParams)
        held = ", ".join(f"{_n(weight)}% in {instrument_id}" for instrument_id, weight in params.weights.items())  # fmt: skip
        cash = Decimal(100) - sum(params.weights.values())
        parts = [f"On {interval} candles: hold {held}" + (f" and {_n(cash)}% in cash." if cash > 0 else ".")]  # fmt: skip
        parts.append(f"Trade back to these shares when any one is {_n(params.threshold_pct)} points away from its target.")  # fmt: skip
        if params.every_bars is not None:
            parts.append(f"Also rebalance every {params.every_bars} bars.")
    if spec.contracts is not None:
        parts += _contracts(spec.contracts)
    if spec.tunable:
        parts.append(
            f"A walk-forward test may choose between values for: {', '.join(sorted(spec.tunable))}."
        )
    if spec.goal is not None:
        parts.append(describe_goal(spec.goal))
    parts.append("Long only. Orders are simulated.")
    return " ".join(parts)
