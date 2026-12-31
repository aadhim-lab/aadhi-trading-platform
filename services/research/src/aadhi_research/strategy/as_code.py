"""A specification written out as the code it stands for, for a person to review.

The text is made from the checked specification alone, by the fixed patterns below, and is
never run: the platform runs ``builtin.py`` with the numbers of the specification. The tests
hold the two together. They execute this text next to the built-in strategy, bar by bar, and
every order has to be the same.

Nothing a person typed freely, such as a name or a description, is put into the text.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from aadhi_contracts.base import format_decimal

from aadhi_research.strategy.builtin import fraction
from aadhi_research.strategy.spec import (
    All,
    AnyOf,
    Comparison,
    Condition,
    DcaParams,
    GapParams,
    GridParams,
    Not,
    Operand,
    RebalanceParams,
    Risk,
    RulesParams,
    StrategySpec,
    spec_hash,
)

__all__ = ["as_code"]

_CALL = {
    "GT": "above", "GTE": "at_or_above", "LT": "below", "LTE": "at_or_below",
    "CROSSES_ABOVE": "crosses_above", "CROSSES_BELOW": "crosses_below",
}  # fmt: skip


def _dec(value: Decimal) -> str:
    return f'Decimal("{format_decimal(value)}")'


def _less(percent: Decimal) -> str:
    return f"(1 - {_dec(fraction(percent))})"


def _more(percent: Decimal) -> str:
    return f"(1 + {_dec(fraction(percent))})"


def _indent(lines: Sequence[str], by: int) -> list[str]:
    return [" " * by + line if line else line for line in lines]


# -- rules -----------------------------------------------------------------------------


def _operand(operand: Operand, back: int = 0) -> str:
    if operand.value is not None:
        return _dec(operand.value)
    offset = operand.offset + back
    kind, name = ("price", operand.price) if operand.indicator is None else ("indicator", operand.indicator)  # fmt: skip
    return f'view.{kind}("{name}"{f", {offset}" if offset else ""})'


def _condition(condition: Condition) -> list[str]:
    """The lines of one expression. Every part of a longer one stands on lines of its own."""
    if isinstance(condition, Comparison):
        left, right = _operand(condition.left), _operand(condition.right)
        if not condition.op.startswith("CROSSES"):
            return [f"{_CALL[condition.op]}({left}, {right})"]
        before = f"({_operand(condition.left, 1)}, {_operand(condition.right, 1)})"
        return [f"{_CALL[condition.op]}(", f"    {left}, {right},", f"    before={before},", ")"]
    if isinstance(condition, Not):
        return ["not (", *_indent(_condition(condition.not_), 4), ")"]
    assert isinstance(condition, All | AnyOf)
    word, parts = ("all", condition.all) if isinstance(condition, All) else ("any", condition.any)
    lines = [f"{word}(["]
    for part in parts:
        inner = _condition(part)
        lines += _indent([*inner[:-1], inner[-1] + ","], 4)
    return [*lines, "])"]


def _rule(name: str, says: str, condition: Condition) -> list[str]:
    first, *rest = _condition(condition)
    return [f"def {name}(view):", f'    """{says}"""', f"    return {first}", *_indent(rest, 4), "", ""]  # fmt: skip


def _protection(risk: Risk) -> list[str]:
    """The orders that rest in the market while something is held. Empty without any."""
    stops = []
    if risk.stop_loss_pct is not None:
        stops.append((f"position.average_cost * {_less(risk.stop_loss_pct)}", f"{format_decimal(risk.stop_loss_pct)}% below the average cost"))  # fmt: skip
    if risk.trailing_stop_pct is not None:
        stops.append((f"position.highest_close * {_less(risk.trailing_stop_pct)}", f"{format_decimal(risk.trailing_stop_pct)}% below the highest close since buying"))  # fmt: skip
    even = risk.breakeven_after_pct
    if not stops and risk.take_profit_pct is None and even is None:
        return []
    part = risk.first_target is not None
    lines = [
        "def protect(instrument_id, position, quantity=None):"
        if part
        else "def protect(instrument_id, position):",
        '    """Orders that wait in the market for as long as the position is open."""',
        *(
            ["    # for everything held, or for `quantity` while a part is being sold"]
            if part
            else []
        ),
        "    orders = []",
    ]
    amount = "sell_all=quantity is None, quantity=quantity" if part else "sell_all=True"
    if stops or even is not None:
        lines.append("    stops = []")
        lines += [f"    stops.append({price})  # {says}" for price, says in stops]
        if even is not None:
            lines += [
                f"    if position.highest_close >= position.average_cost * {_more(even)}:  # has closed {format_decimal(even)}% above the average cost",
                "        stops.append(position.average_cost)  # never sell below what was paid again",
            ]
        lines += [
            "    if stops:",
            "        orders.append(OrderRequest(",
            f'            instrument_id, "SELL", "STOP", {amount}, price=max(stops),  # the highest is reached first',
            '            tag=f"stop:{instrument_id}", reason="stop loss",',
            "        ))",
        ]
    if risk.take_profit_pct is not None:
        lines += [
            f"    target = position.average_cost * {_more(risk.take_profit_pct)}  # {format_decimal(risk.take_profit_pct)}% above the average cost",
            "    orders.append(OrderRequest(",
            f'        instrument_id, "SELL", "LIMIT", {amount}, price=target,',
            '        tag=f"take:{instrument_id}", reason="take profit",',
            "    ))",
        ]
    return [*lines, "    return orders", "", ""]


_TAGS = '[f"stop:{instrument_id}", f"take:{instrument_id}"]'


def _rules(params: RulesParams, risk: Risk) -> tuple[list[str], list[str]]:
    protect = _protection(risk)
    before = _rule("entry", "Buy when this holds.", params.entry)
    if params.exit is not None:
        before += _rule("exit", "Sell when this holds.", params.exit)
    before += protect
    indicators = [
        f'"{name}": IndicatorSpec(type="{i.type}", period={i.period}, source="{i.source}"'
        + (f", width={_dec(i.width)}" if i.type.startswith("BOLLINGER") else "")
        + "),"
        for name, i in params.indicators.items()
    ]
    held = ["orders += protect(instrument_id, position)"] if protect else ["pass  # held until the end: there is no stop"]  # fmt: skip
    first = risk.first_target
    if first is not None:
        held = [
            "quantity = Decimal(0)",
            f"if instrument_id not in self.parted and view.close >= position.average_cost * {_more(first.rise_pct)}:",
            f"    # closed {format_decimal(first.rise_pct)}% above the average cost: {format_decimal(first.sell_pct)}% of what is held, in whole lots",
            "    limits = context.rules[instrument_id]",
            f"    quantity = quantize_to_step(position.quantity * {_dec(fraction(first.sell_pct))}, limits.lot_size, Rounding.DOWN)",
            "    left = position.quantity - quantity",
            "    resting = protect(instrument_id, position, left)"
            if protect
            else "    resting = []",
            "    floor = limits.min_notional if limits.min_notional is not None else Decimal(0)",
            "    prices = [view.close] + [order.price for order in resting]",
            "    # no part is sold when it, or what is left under its stop, is too small an order here",
            "    if quantity < limits.min_quantity or quantity * view.close < floor:",
            "        quantity = Decimal(0)",
            "    if left < limits.min_quantity or any(left * price < floor for price in prices):",
            "        quantity = Decimal(0)",
            "if quantity > 0:  # sold once; the stop and take profit are replaced by ones for what is left",
            f"    cancel += {_TAGS}",
            "    orders.append(OrderRequest(",
            '        instrument_id, "SELL", quantity=quantity, tag=f"part:{instrument_id}", reason="first target",',
            "    ))",
            "    orders += resting",
            "else:",
            *_indent(held, 4),
        ]
    protect_or_part = bool(protect) or first is not None
    if params.exit is not None:
        leave = [
            "if exit(view):",
            f"    cancel += {_TAGS}" if protect else "",
            '    orders.append(OrderRequest(instrument_id, "SELL", sell_all=True, reason="exit rule"))',
            *(["else:", *_indent(held, 4)] if protect_or_part else []),
        ]
        held = [line for line in leave if line]
    amount = ["amount = context.equity * self.share"]
    if params.sizing is not None:
        amount = [
            f"# Less, the more it moves: one bar's usual move is to change the account by about {format_decimal(params.sizing.move_pct)}%.",
            f'usual_move = view.indicator("{params.sizing.indicator}")',
            "if usual_move is None or usual_move <= 0 or view.close <= 0:",
            "    continue  # it cannot be sized yet, so nothing is bought",
            f"sized = CONTEXT.divide({_dec(fraction(params.sizing.move_pct))} * view.close, usual_move)",
            "if sized > self.share:",
            "    sized = self.share  # never more than its equal part",
            "amount = context.equity * sized",
        ]
    return before, [
        "# Worked out for every instrument, from closed bars only.",
        "indicators = {" + ("" if indicators else "}"),
        *_indent(indicators, 4),
        *(["}"] if indicators else []),
        "",
        "def __init__(self, instrument_ids):",
        f"    # {format_decimal(params.allocation_pct)}% of the account, in equal parts",
        f"    self.share = CONTEXT.divide({_dec(fraction(params.allocation_pct))}, Decimal(len(instrument_ids)))",
        *(
            [
                "    self.parted = []  # instruments whose first target was sold from the position held now"
            ]
            if first is not None
            else []
        ),
        "",
        *(
            [
                "def on_fill(self, fill):",
                '    if fill.tag == f"part:{fill.instrument_id}":',
                "        if fill.instrument_id not in self.parted:",
                "            self.parted.append(fill.instrument_id)  # once for a position",
                "",
            ]
            if first is not None
            else []
        ),
        "def on_bar(self, context):",
        "    orders, cancel = [], []",
        "    for instrument_id, view in context.views.items():",
        "        position = context.positions.get(instrument_id)",
        *(
            [
                "        if position is None and instrument_id in self.parted:",
                "            self.parted.remove(instrument_id)  # the next position has its own first target",
            ]
            if first is not None
            else []
        ),
        "        if position is not None:",
        *_indent(held, 12),
        "        elif entry(view):",
        *_indent(amount, 12),
        '            orders.append(OrderRequest(instrument_id, "BUY", quote_amount=amount, reason="entry rule"))',
        "    return Decision(orders, cancel)",
    ]


# -- the other kinds -------------------------------------------------------------------


def _grid(params: GridParams, risk: Risk) -> list[str]:
    stop: list[str] = []
    if risk.stop_loss_pct is not None:
        stop = [
            f"    if view.close < {_dec(params.lower)} * {_less(risk.stop_loss_pct)}:  # {format_decimal(risk.stop_loss_pct)}% below the lowest level",
            "        self.stopped = True",
            "        orders = []",
            "        if self.instrument_id in context.positions:",
            '            orders.append(OrderRequest(self.instrument_id, "SELL", sell_all=True, reason="grid stop"))',
            "        return Decision(orders, sorted(resting))",
        ]
    return [
        "indicators = {}",
        "",
        "def __init__(self, instrument_ids):",
        "    [self.instrument_id] = instrument_ids  # a grid trades exactly one",
        f"    step = CONTEXT.divide({_dec(params.upper)} - {_dec(params.lower)}, Decimal({params.levels - 1}))",
        f"    self.prices = [{_dec(params.lower)} + step * k for k in range({params.levels})]",
        f"    self.held = [Decimal(0)] * {params.levels}  # what was bought at each level",
        *(["    self.stopped = False"] if stop else []),
        "",
        "def on_fill(self, fill):",
        '    kind, _, level = fill.tag.rpartition(":")',
        '    if kind == "grid:buy":',
        "        self.held[int(level)] += fill.quantity",
        '    elif kind == "grid:sell":',
        "        self.held[int(level)] -= fill.quantity",
        "",
        "def on_bar(self, context):",
        "    view = context.views.get(self.instrument_id)",
        "    if view is None" + (" or self.stopped:" if stop else ":"),
        "        return Decision()",
        "    resting = {order.tag for order in context.open_orders}",
        *stop,
        "    lot_size = context.rules[self.instrument_id].lot_size",
        "    orders, cancel = [], []",
        "    selling = [k for k, held in enumerate(self.held[:-1]) if held > 0]",
        "    for level, price in enumerate(self.prices[:-1]):",
        '        buy = f"grid:buy:{level}"',
        "        if self.held[level] > 0:  # sell it one level up",
        "            if buy in resting:",
        "                cancel.append(buy)",
        "            orders.append(OrderRequest(",
        '                self.instrument_id, "SELL", "LIMIT", quantity=self.held[level],',
        '                price=self.prices[level + 1], tag=f"grid:sell:{level}", reason=f"grid level {level + 1}",',
        "            ))",
        "        elif selling and level > selling[0]:  # never buy at a price it is selling at",
        "            if buy in resting:",
        "                cancel.append(buy)",
        "        elif price < view.close and buy not in resting:",
        "            quantity = quantize_to_step(",
        f"                CONTEXT.divide({_dec(params.order_amount)}, price), lot_size, Rounding.DOWN",
        "            )",
        "            if quantity > 0:",
        "                orders.append(OrderRequest(",
        '                    self.instrument_id, "BUY", "LIMIT", quantity=quantity,',
        '                    price=price, tag=buy, reason=f"grid level {level}",',
        "                ))",
        "    return Decision(orders, cancel)",
    ]


def _dca(params: DcaParams, risk: Risk) -> tuple[list[str], list[str]]:
    protect = _protection(risk)
    limited = params.max_buys is not None
    target: list[str] = []
    if params.take_profit_pct is not None:
        target = [
            f"# {format_decimal(params.take_profit_pct)}% above the average cost: sell everything and start again",
            f"if position is not None and view.close >= position.average_cost * {_more(params.take_profit_pct)}:",
            f"    cancel += {_TAGS}",
            '    orders.append(OrderRequest(instrument_id, "SELL", sell_all=True, reason="take profit"))',
            *(["    self.buys[instrument_id] = 0"] if limited else []),
            "    continue",
        ]
    guard = [
        "if position is not None:",
        "    orders += protect(instrument_id, position)",
    ]
    buy = f'OrderRequest(instrument_id, "BUY", quote_amount={_dec(params.amount)}, reason="scheduled buy")'
    indicators = ["indicators = {}"]
    place = [f"orders.append({buy})"]
    if params.dip is not None:
        dip = params.dip
        larger = f'OrderRequest(instrument_id, "BUY", quote_amount={_dec(params.amount * dip.multiple)}, reason="larger buy in a dip")'
        indicators = [
            "# Worked out for every instrument, from closed bars only.",
            f'indicators = {{"average": IndicatorSpec(type="SMA", period={dip.average_bars}, source="close")}}',
        ]
        place = [
            'average = view.indicator("average")',
            f"# {format_decimal(dip.below_pct)}% or more below the average: {format_decimal(dip.multiple)} times the usual amount",
            f"if average is not None and view.close <= average * {_less(dip.below_pct)}:",
            f"    orders.append({larger})",
            "else:",
            f"    orders.append({buy})",
        ]
    return protect, [
        *indicators,
        "",
        "def __init__(self, instrument_ids):",
        "    self.buys = {}  # how many were made, by instrument" if limited else "    pass",
        "",
        "def on_bar(self, context):",
        "    orders, cancel = [], []",
        f"    due = context.step % {params.every_bars} == 0",
        "    for instrument_id, view in context.views.items():",
        *(["        position = context.positions.get(instrument_id)"] if target or protect else []),
        *_indent(target, 8),
        *(_indent(guard, 8) if protect else []),
        *(
            [
                "        bought = self.buys.get(instrument_id, 0)",
                f"        if due and bought < {params.max_buys}:",
                "            self.buys[instrument_id] = bought + 1",
            ]
            if limited
            else ["        if due:"]
        ),
        *_indent(place, 12),
        "    return Decision(orders, cancel)",
    ]


def _rebalance(params: RebalanceParams) -> list[str]:
    scheduled = "context.step == 0"
    if params.every_bars is not None:
        scheduled += f" or context.step % {params.every_bars} == 0"
    return [
        "indicators = {}",
        "weights = {  # percent of the account",
        *(f'    "{name}": {_dec(weight)},' for name, weight in params.weights.items()),
        "}",
        "",
        "def __init__(self, instrument_ids):",
        "    pass",
        "",
        "def on_bar(self, context):",
        "    if any(name not in context.views for name in self.weights) or context.equity <= 0:",
        "        return Decision()  # a price is missing: do nothing rather than guess",
        "    gaps = {}",
        "    for instrument_id, target in self.weights.items():",
        "        position = context.positions.get(instrument_id)",
        "        value = position.quantity * context.views[instrument_id].close if position else 0",
        "        gaps[instrument_id] = target - CONTEXT.divide(value * Decimal(100), context.equity)",
        f"    scheduled = {scheduled}",
        f"    drifted = max(abs(gap) for gap in gaps.values()) >= {_dec(params.threshold_pct)}",
        "    if not (scheduled or drifted):",
        "        return Decision()",
        "    sells, buys = [], []",
        "    for instrument_id, gap in gaps.items():",
        "        amount = abs(gap) * context.equity / Decimal(100)",
        "        if gap < 0:",
        "            quantity = quantize_to_step(",
        "                CONTEXT.divide(amount, context.views[instrument_id].close),",
        "                context.rules[instrument_id].lot_size, Rounding.DOWN,",
        "            )",
        "            if quantity > 0:",
        '                sells.append(OrderRequest(instrument_id, "SELL", quantity=quantity, reason="rebalance"))',
        "        elif gap > 0:",
        '            buys.append(OrderRequest(instrument_id, "BUY", quote_amount=amount, reason="rebalance"))',
        "    return Decision([*sells, *buys])  # the sells pay for the buys",
    ]


def _gaps(params: GapParams, risk: Risk) -> list[str]:
    stop = risk.stop_loss_pct
    return [
        "# Decided on the quotes of the exchanges and not on candles, so nothing is asked for here.",
        "# What the bot does at each look, for every two listings of the same thing:",
        f"#   1. put {format_decimal(params.stock_pct)}% of the money into holdings, once, equally over the listings",
        "#   2. gap = bid where it is dearer - ask where it is cheaper",
        "#   3. net = gap - fees and taxes of both orders - an allowance for a moving price",
        f"#   4. if net is at least {format_decimal(params.min_net_pct)}% of the purchase, plus what earlier trades fell short,",
        "#      in two looks in a row: buy at the ask, then sell what was bought at the bid",
        f"#   5. a purchase uses at most {format_decimal(params.trade_pct)}% of the money, and no more than is on offer",
        *(
            [f"#   6. sell everything and stop once the whole has lost {format_decimal(stop)}%"]
            if stop is not None
            else []
        ),
        "indicators = {}",
        "",
        "def __init__(self, instrument_ids):",
        "    pass",
        "",
        "def on_bar(self, context):",
        "    return Decision()",
    ]


# -- the whole text --------------------------------------------------------------------

_IMPORTS = (
    ("aadhi_sdk.money", ("Rounding", "quantize_to_step")),
    ("aadhi_research.strategy.indicators", ("CONTEXT",)),
    ("aadhi_research.strategy.rules", tuple(sorted(_CALL.values()))),
    ("aadhi_research.strategy.sdk", ("Decision", "OrderRequest")),
    ("aadhi_research.strategy.spec", ("IndicatorSpec",)),
)


def as_code(spec: StrategySpec) -> str:
    """The strategy as Python on the platform's own strategy interface."""
    params, before = spec.params, list[str]()
    if isinstance(params, RulesParams):
        before, body = _rules(params, spec.risk)
    elif isinstance(params, GridParams):
        body = _grid(params, spec.risk)
    elif isinstance(params, DcaParams):
        before, body = _dca(params, spec.risk)
    elif isinstance(params, GapParams):
        body = _gaps(params, spec.risk)
    else:
        assert isinstance(params, RebalanceParams)
        body = _rebalance(params)
    name = "".join(word.title() for word in spec.kind.value.split("_"))
    text = "\n".join([*before, f"class {name}:", *_indent(body, 4)])
    head = [
        f"# {spec.kind.value} on {spec.interval.value} candles. Specification {spec_hash(spec)}.",
        "# For reading only. The platform runs its own built-in strategy with these numbers and",
        "# never runs this text. Long only. Every order still passes the risk checks, and fills",
        "# are simulated.",
        *(
            [
                f"# What it buys is not the instrument but a contract on it ({spec.contracts.kind}), at least",
                f"# {spec.contracts.min_days} days before its end, replaced {spec.contracts.close_days} days before it.",
            ]
            if spec.contracts is not None
            else []
        ),
        *(["# A walk-forward test may put other values in the place of:"] if spec.tunable else []),
        *(
            f"#   {path}: {', '.join(map(str, spec.tunable[path]))}"
            for path in sorted(spec.tunable)
        ),
        "",
        "from decimal import Decimal",
        "",
    ]
    for module, names in _IMPORTS:
        if used := [n for n in names if f"{n}(" in text or f"{n}." in text]:
            head.append(f"from {module} import {', '.join(used)}")
    return "\n".join([*head, "", "", text, ""])
