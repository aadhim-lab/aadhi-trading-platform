"""The code that runs a specification.

These classes are the only strategy logic in the platform. A specification selects one and
supplies its numbers; it cannot add behaviour. All of them are long only: they buy, hold and
sell what they hold, which is what spot crypto and delivery equity allow.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from aadhi_sdk.money import Rounding, quantize_to_step

from aadhi_research.strategy import rules
from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.sdk import (
    Context,
    Decision,
    Fill,
    OrderRequest,
    Position,
    Strategy,
    View,
)
from aadhi_research.strategy.spec import (
    All,
    AnyOf,
    Comparison,
    Condition,
    DcaParams,
    GapParams,
    GridParams,
    IndicatorSpec,
    Not,
    Operand,
    RebalanceParams,
    Risk,
    RulesParams,
    StrategySpec,
)

__all__ = ["BuyAndHold", "RuleStrategy", "build_strategy", "evaluate", "fraction"]

_HUNDRED = Decimal(100)
_COMPARE = {
    "GT": rules.above, "GTE": rules.at_or_above, "LT": rules.below, "LTE": rules.at_or_below,
}  # fmt: skip


def fraction(percent: Decimal) -> Decimal:
    return CONTEXT.divide(percent, _HUNDRED)


# -- rules -----------------------------------------------------------------------------


def _read(operand: Operand, view: View, extra_offset: int = 0) -> Decimal | None:
    if operand.value is not None:
        return operand.value
    offset = operand.offset + extra_offset
    if operand.indicator is not None:
        return view.indicator(operand.indicator, offset)
    assert operand.price is not None
    return view.price(operand.price, offset)


def evaluate(condition: Condition, view: View) -> bool:
    """Whether a rule holds on the latest bar of ``view``. Unknown values make it false."""
    if isinstance(condition, All):
        return all(evaluate(part, view) for part in condition.all)
    if isinstance(condition, AnyOf):
        return any(evaluate(part, view) for part in condition.any)
    if isinstance(condition, Not):
        return not evaluate(condition.not_, view)
    assert isinstance(condition, Comparison)
    left, right = _read(condition.left, view), _read(condition.right, view)
    if condition.op in _COMPARE:
        return _COMPARE[condition.op](left, right)
    before = _read(condition.left, view, 1), _read(condition.right, view, 1)
    if condition.op == "CROSSES_ABOVE":
        return rules.crosses_above(left, right, before=before)
    return rules.crosses_below(left, right, before=before)


def _protective(
    risk: Risk, instrument_id: str, position: Position, quantity: Decimal | None = None
) -> list[OrderRequest]:
    """Stop and take-profit orders that rest in the market while a position is open.
    They speak for everything held, or for ``quantity`` while a part is being sold."""
    orders = []
    stops = []
    if risk.stop_loss_pct is not None:
        stops.append(position.average_cost * (1 - fraction(risk.stop_loss_pct)))
    if risk.trailing_stop_pct is not None:
        stops.append(position.highest_close * (1 - fraction(risk.trailing_stop_pct)))
    if risk.breakeven_after_pct is not None and position.highest_close >= position.average_cost * (
        1 + fraction(risk.breakeven_after_pct)
    ):
        # The price has been far enough above what was paid: never sell below that again.
        stops.append(position.average_cost)
    if stops:
        orders.append(
            OrderRequest(instrument_id, "SELL", "STOP", sell_all=quantity is None, quantity=quantity, price=max(stops),
                         tag=f"stop:{instrument_id}", reason="stop loss")
        )  # fmt: skip
    if risk.take_profit_pct is not None:
        target = position.average_cost * (1 + fraction(risk.take_profit_pct))
        orders.append(
            OrderRequest(instrument_id, "SELL", "LIMIT", sell_all=quantity is None, quantity=quantity, price=target,
                         tag=f"take:{instrument_id}", reason="take profit")
        )  # fmt: skip
    return orders


def _protective_tags(instrument_id: str) -> tuple[str, str]:
    return (f"stop:{instrument_id}", f"take:{instrument_id}")


def _part_tag(instrument_id: str) -> str:
    return f"part:{instrument_id}"


class RuleStrategy:
    def __init__(self, params: RulesParams, risk: Risk, instrument_ids: Sequence[str]) -> None:
        self._params = params
        self._risk = risk
        self._share = CONTEXT.divide(fraction(params.allocation_pct), Decimal(len(instrument_ids)))
        # Instruments whose first target was sold from the position held now.
        self._parted: set[str] = set()

    def _first_target(
        self, context: Context, instrument_id: str, view: View, position: Position
    ) -> list[OrderRequest] | None:
        """The sale of a part at the next price, once the close is far enough above the cost,
        and with it the stop and take profit for what is left, so that the rest is never
        without them. Whole lots only. It is asked for on every such bar until some of it
        is filled. No part is sold when the part or the rest would be too small an order
        for the instrument: a rest that cannot be sold by its stop would have none."""
        target = self._risk.first_target
        if target is None or instrument_id in self._parted:
            return None
        if view.close < position.average_cost * (1 + fraction(target.rise_pct)):
            return None
        limits = context.rules[instrument_id]
        quantity = quantize_to_step(
            position.quantity * fraction(target.sell_pct), limits.lot_size, Rounding.DOWN
        )
        left = position.quantity - quantity
        resting = _protective(self._risk, instrument_id, position, left)
        floor = limits.min_notional if limits.min_notional is not None else Decimal(0)
        prices = [view.close] + [order.price for order in resting if order.price is not None]
        if quantity <= 0 or quantity < limits.min_quantity or quantity * view.close < floor:
            return None
        if left < limits.min_quantity or any(left * price < floor for price in prices):
            return None
        part = OrderRequest(
            instrument_id, "SELL", quantity=quantity, tag=_part_tag(instrument_id), reason="first target"
        )  # fmt: skip
        return [part, *resting]

    def _part(self, view: View) -> Decimal | None:
        """The part of the account one purchase uses, or None while it cannot be sized."""
        sizing = self._params.sizing
        if sizing is None:
            return self._share
        usual_move = view.indicator(sizing.indicator)
        if usual_move is None or usual_move <= 0 or view.close <= 0:
            return None
        sized = CONTEXT.divide(fraction(sizing.move_pct) * view.close, usual_move)
        return min(self._share, sized)

    @property
    def indicators(self) -> Mapping[str, IndicatorSpec]:
        return self._params.indicators

    def on_fill(self, fill: Fill) -> None:
        if fill.tag == _part_tag(fill.instrument_id):
            # Once for a position, also when only some of the part was filled.
            self._parted.add(fill.instrument_id)

    def snapshot(self) -> dict[str, Any]:
        # Rules without a first target keep nothing, as before it existed.
        return {} if self._risk.first_target is None else {"parted": sorted(self._parted)}

    def restore(self, state: Mapping[str, Any]) -> None:
        self._parted = {str(one) for one in state.get("parted", [])}

    def purchase(self, context: Context, instrument_id: str) -> OrderRequest:
        """What an entry buys, without asking whether the entry rule holds."""
        return OrderRequest(instrument_id, "BUY", quote_amount=context.equity * self._share)

    def on_bar(self, context: Context) -> Decision:
        orders: list[OrderRequest] = []
        cancel: list[str] = []
        for instrument_id, view in context.views.items():
            position = context.positions.get(instrument_id)
            if position is None:
                self._parted.discard(instrument_id)  # the next position has its own first target
            if position is not None:
                if self._params.exit is not None and evaluate(self._params.exit, view):
                    cancel.extend(_protective_tags(instrument_id))
                    orders.append(
                        OrderRequest(instrument_id, "SELL", sell_all=True, reason="exit rule")
                    )
                elif (early := self._first_target(context, instrument_id, view, position)) is not None:  # fmt: skip
                    # The resting stop and target speak for everything held, so they are
                    # replaced in this same decision by ones for what is left.
                    cancel.extend(_protective_tags(instrument_id))
                    orders.extend(early)
                else:
                    orders.extend(_protective(self._risk, instrument_id, position))
            elif evaluate(self._params.entry, view):
                part = self._part(view)
                if part is None:
                    continue
                orders.append(
                    OrderRequest(instrument_id, "BUY", quote_amount=context.equity * part,
                                 reason="entry rule")
                )  # fmt: skip
        return Decision(orders, cancel)


# -- grid ------------------------------------------------------------------------------


class GridStrategy:
    """Rest a buy at every level below the price; when one fills, rest a sell one level up.

    No buy rests at or above a price it has something to sell at. That sale fills first, and the
    level buys again on the next bar. Otherwise the strategy would trade with itself, which
    risk refuses, and which costs two fees for nothing."""

    indicators: Mapping[str, IndicatorSpec] = {}

    def __init__(self, params: GridParams, risk: Risk, instrument_id: str) -> None:
        self._params = params
        self._risk = risk
        self._instrument_id = instrument_id
        step = CONTEXT.divide(params.upper - params.lower, Decimal(params.levels - 1))
        self._prices = [params.lower + step * k for k in range(params.levels)]
        self._held = [Decimal(0)] * params.levels
        self._stopped = False

    def on_fill(self, fill: Fill) -> None:
        kind, _, level = fill.tag.rpartition(":")
        if kind == "grid:buy":
            self._held[int(level)] += fill.quantity
        elif kind == "grid:sell":
            self._held[int(level)] -= fill.quantity

    def snapshot(self) -> dict[str, Any]:
        return {"held": [format(q, "f") for q in self._held], "stopped": self._stopped}

    def restore(self, state: Mapping[str, Any]) -> None:
        held = [Decimal(q) for q in state.get("held", [])]
        if len(held) == len(self._held):
            self._held = held
        self._stopped = bool(state.get("stopped", False))

    def on_bar(self, context: Context) -> Decision:
        view = context.views.get(self._instrument_id)
        if view is None or self._stopped:
            return Decision()
        close = view.close
        resting = {order.tag for order in context.open_orders}
        if self._risk.stop_loss_pct is not None and close < self._params.lower * (
            1 - fraction(self._risk.stop_loss_pct)
        ):
            # The price has left the range downwards: stop buying and get out.
            self._stopped = True
            orders = []
            if self._instrument_id in context.positions:
                orders.append(
                    OrderRequest(self._instrument_id, "SELL", sell_all=True, reason="grid stop")
                )
            return Decision(orders, sorted(resting))
        rules = context.rules[self._instrument_id]
        orders = []
        cancel = []
        # The lowest sale is one level above the lowest level that holds something.
        lowest = next((k for k, held in enumerate(self._held[:-1]) if held > 0), None)
        for level, price in enumerate(self._prices[:-1]):
            held = self._held[level]
            if held > 0:
                if f"grid:buy:{level}" in resting:
                    cancel.append(f"grid:buy:{level}")
                orders.append(
                    OrderRequest(self._instrument_id, "SELL", "LIMIT", quantity=held,
                                 price=self._prices[level + 1], tag=f"grid:sell:{level}",
                                 reason=f"grid level {level + 1}")
                )  # fmt: skip
            elif lowest is not None and level > lowest:
                if f"grid:buy:{level}" in resting:
                    cancel.append(f"grid:buy:{level}")
            elif price < close and f"grid:buy:{level}" not in resting:
                quantity = quantize_to_step(
                    CONTEXT.divide(self._params.order_amount, price), rules.lot_size, Rounding.DOWN
                )
                if quantity > 0:
                    orders.append(
                        OrderRequest(self._instrument_id, "BUY", "LIMIT", quantity=quantity,
                                     price=price, tag=f"grid:buy:{level}",
                                     reason=f"grid level {level}")
                    )  # fmt: skip
        return Decision(orders, cancel)


# -- dollar-cost averaging --------------------------------------------------------------


class DcaStrategy:
    def __init__(self, params: DcaParams, risk: Risk) -> None:
        self._params = params
        self._risk = risk
        self._buys: dict[str, int] = {}
        self.indicators: Mapping[str, IndicatorSpec] = (
            {}
            if params.dip is None
            else {"average": IndicatorSpec(type="SMA", period=params.dip.average_bars)}
        )

    def _amount(self, view: Any) -> Decimal:
        """The usual amount, or its multiple while the close is far enough below the average.
        While the average has no value yet, the usual amount."""
        dip = self._params.dip
        if dip is None:
            return self._params.amount
        average = view.indicator("average")
        if average is None or view.close > average * (1 - fraction(dip.below_pct)):
            return self._params.amount
        return self._params.amount * dip.multiple

    def on_fill(self, fill: Fill) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return {"buys": dict(self._buys)}

    def restore(self, state: Mapping[str, Any]) -> None:
        self._buys = {str(k): int(v) for k, v in dict(state.get("buys", {})).items()}

    def on_bar(self, context: Context) -> Decision:
        orders: list[OrderRequest] = []
        cancel: list[str] = []
        due = context.step % self._params.every_bars == 0
        for instrument_id, view in context.views.items():
            position = context.positions.get(instrument_id)
            target = self._params.take_profit_pct
            if (
                position is not None
                and target is not None
                and view.close >= position.average_cost * (1 + fraction(target))
            ):
                cancel.extend(_protective_tags(instrument_id))
                orders.append(
                    OrderRequest(instrument_id, "SELL", sell_all=True, reason="take profit")
                )
                self._buys[instrument_id] = 0
                continue
            if position is not None:
                orders.extend(_protective(self._risk, instrument_id, position))
            bought = self._buys.get(instrument_id, 0)
            if due and (self._params.max_buys is None or bought < self._params.max_buys):
                self._buys[instrument_id] = bought + 1
                amount = self._amount(view)
                orders.append(
                    OrderRequest(instrument_id, "BUY", quote_amount=amount,
                                 reason="scheduled buy" if amount == self._params.amount else "larger buy in a dip")
                )  # fmt: skip
        return Decision(orders, cancel)


# -- rebalancing ------------------------------------------------------------------------


class RebalanceStrategy:
    indicators: Mapping[str, IndicatorSpec] = {}

    def __init__(self, params: RebalanceParams) -> None:
        self._params = params

    def on_fill(self, fill: Fill) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        return None

    def on_bar(self, context: Context) -> Decision:
        weights = self._params.weights
        if any(instrument_id not in context.views for instrument_id in weights):
            return Decision()  # a price is missing; do nothing rather than guess
        if context.equity <= 0:
            return Decision()
        gaps: dict[str, Decimal] = {}
        for instrument_id, target in weights.items():
            position = context.positions.get(instrument_id)
            value = position.quantity * context.views[instrument_id].close if position else 0
            current = CONTEXT.divide(value * _HUNDRED, context.equity)
            gaps[instrument_id] = target - current
        every = self._params.every_bars
        scheduled = context.step == 0 or (every is not None and context.step % every == 0)
        drifted = max(abs(gap) for gap in gaps.values()) >= self._params.threshold_pct
        if not (scheduled or drifted):
            return Decision()
        sells: list[OrderRequest] = []
        buys: list[OrderRequest] = []
        for instrument_id, gap in gaps.items():
            amount = abs(gap) * context.equity / _HUNDRED
            if gap < 0:
                rules = context.rules[instrument_id]
                quantity = quantize_to_step(
                    CONTEXT.divide(amount, context.views[instrument_id].close),
                    rules.lot_size,
                    Rounding.DOWN,
                )
                if quantity > 0:
                    sells.append(
                        OrderRequest(instrument_id, "SELL", quantity=quantity, reason="rebalance")
                    )
            elif gap > 0:
                buys.append(
                    OrderRequest(instrument_id, "BUY", quote_amount=amount, reason="rebalance")
                )
        return Decision([*sells, *buys])  # sells first, so their cash can pay for the buys


# -- baseline ---------------------------------------------------------------------------


class BuyAndHold:
    """The simple baseline: buy every instrument in equal parts at the start and hold."""

    indicators: Mapping[str, IndicatorSpec] = {}

    def __init__(self, instrument_ids: Sequence[str]) -> None:
        self._waiting = list(instrument_ids)
        self._count = len(instrument_ids)

    def on_fill(self, fill: Fill) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return {"waiting": list(self._waiting)}

    def restore(self, state: Mapping[str, Any]) -> None:
        self._waiting = [str(i) for i in state.get("waiting", self._waiting)]

    def on_bar(self, context: Context) -> Decision:
        orders = []
        for instrument_id in [i for i in self._waiting if i in context.views]:
            self._waiting.remove(instrument_id)
            orders.append(
                OrderRequest(instrument_id, "BUY",
                             quote_amount=CONTEXT.divide(context.equity, Decimal(self._count)),
                             reason="buy and hold")
            )  # fmt: skip
        return Decision(orders)


class GapStrategy:
    """Asks for nothing on a candle. A price gap is seen in quotes, not in candles, so the bot
    runtime decides with ``strategy.gaps`` and keeps here what it has to remember."""

    indicators: Mapping[str, IndicatorSpec] = {}

    def __init__(self) -> None:
        self._state: dict[str, Any] = {}

    def on_bar(self, context: Context) -> Decision:
        return Decision()

    def on_fill(self, fill: Fill) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return dict(self._state)

    def restore(self, state: Mapping[str, Any]) -> None:
        self._state = dict(state)


def build_strategy(spec: StrategySpec, instrument_ids: Sequence[str]) -> Strategy:
    """A fresh run of the strategy a specification describes."""
    params = spec.params
    if isinstance(params, RulesParams):
        return RuleStrategy(params, spec.risk, instrument_ids)
    if isinstance(params, GridParams):
        if len(instrument_ids) != 1:
            raise ValueError("a grid strategy trades exactly one instrument")
        return GridStrategy(params, spec.risk, instrument_ids[0])
    if isinstance(params, DcaParams):
        return DcaStrategy(params, spec.risk)
    if isinstance(params, RebalanceParams):
        if set(params.weights) != set(instrument_ids):
            raise ValueError("the weights must name exactly the instruments being traded")
        return RebalanceStrategy(params)
    if isinstance(params, GapParams):
        if len(instrument_ids) < 2:
            raise ValueError("a price gap strategy needs the same thing on two exchanges")
        return GapStrategy()
    raise ValueError(f"{spec.kind.value} strategies are not available in this release")
