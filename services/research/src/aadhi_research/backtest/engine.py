"""The simulation loop.

One pass over the bars in time order. At the close of a bar the strategy decides, seeing
that bar and nothing after it. What it asks for can fill at the earliest on the next bar:

- a market order fills at the next open, moved against the order by half the spread and by
  slippage, and by no more than a share of that bar's volume;
- a stop triggers when the bar trades at or below it and fills at the worse of the stop and
  the open, again moved by spread and slippage;
- a limit order fills at its price only when the bar trades through it.

Buys are cut down to the cash available after costs; there is no borrowing and no short
selling. At the end every position is sold at the last close with costs, so that the
result is money that could have been taken out, not a paper valuation.

All arithmetic is exact decimal in one fixed context, so equal inputs give equal results
on every machine.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from aadhi_sdk.money import Rounding, quantize_to_step

from aadhi_research.backtest.costs import CostModel
from aadhi_research.strategy import indicators
from aadhi_research.strategy.sdk import (
    Bar,
    Context,
    Fill,
    InstrumentRules,
    OpenOrder,
    OrderRequest,
    Position,
    Strategy,
    View,
)
from aadhi_research.strategy.spec import IndicatorSpec

__all__ = ["BUCKETS", "RunResult", "compute_indicators", "run"]

BUCKETS = ("BROKERAGE", "EXCHANGE_FEES", "TAXES", "STAMP_DUTY", "REGULATORY_FEES", "SPREAD", "SLIPPAGE")  # fmt: skip
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


@dataclass(slots=True)
class _Holding:
    quantity: Decimal = _ZERO
    cost: Decimal = _ZERO  # what the units held cost, buying costs included
    highest_close: Decimal = _ZERO


@dataclass(slots=True)
class RunResult:
    initial_cash: Decimal
    final_equity: Decimal
    equity: list[tuple[datetime, Decimal]] = field(default_factory=list)
    """Account value at the close of each bar from the first bar traded. The last point is
    after the closing sale."""
    fills: list[Fill] = field(default_factory=list)
    costs: dict[str, Decimal] = field(default_factory=dict)
    decisions: list[tuple[datetime, tuple[OrderRequest, ...], tuple[str, ...]]] = field(default_factory=list)  # fmt: skip
    bars: int = 0
    bars_exposed: int = 0
    peak_participation: Decimal = _ZERO
    """Largest share of one bar's volume that a single fill took, as a fraction."""
    too_small: int = 0
    """Purchases of a contract that the money did not pay one lot for."""

    @property
    def net_pnl(self) -> Decimal:
        return self.final_equity - self.initial_cash

    @property
    def total_costs(self) -> Decimal:
        return sum(self.costs.values(), _ZERO)

    @property
    def gross_pnl(self) -> Decimal:
        return self.net_pnl + self.total_costs


class _Book:
    """Cash, holdings and resting orders of one run."""

    def __init__(
        self,
        cash: Decimal,
        rules: Mapping[str, InstrumentRules],
        cost: CostModel,
        currency: str,
        strategy: Strategy,
        result: RunResult,
    ) -> None:
        self.cash = cash
        self.rules = rules
        self.cost = cost
        self.currency = currency
        self.strategy = strategy
        self.result = result
        self.holdings: dict[str, _Holding] = {}
        self.market: list[OrderRequest] = []
        self.resting: dict[str, OrderRequest] = {}
        self._drag = (cost.half_spread_pct + cost.slippage_pct) / _HUNDRED

    # -- sizing ------------------------------------------------------------------------

    def _lots(self, quantity: Decimal, instrument_id: str) -> Decimal:
        return quantize_to_step(quantity, self.rules[instrument_id].lot_size, Rounding.DOWN)

    def _fees(self, side: str, notional: Decimal) -> dict[str, Decimal]:
        return self.cost.explicit(side, notional, self.currency)

    def _affordable(self, instrument_id: str, quantity: Decimal, price: Decimal, budget: Decimal) -> Decimal:  # fmt: skip
        """Largest whole number of lots, at most ``quantity``, whose value and fees fit."""
        lot = self.rules[instrument_id].lot_size
        quantity = min(quantity, self._lots(budget / price, instrument_id))
        while quantity > 0:
            notional = quantity * price
            over = notional + sum(self._fees("BUY", notional).values(), _ZERO) - budget
            if over <= 0:
                return quantity
            quantity -= max(lot, self._lots(over / price, instrument_id))
        return _ZERO

    # -- one fill ----------------------------------------------------------------------

    def execute(
        self,
        order: OrderRequest,
        bar: Bar,
        reference: Decimal,
        *,
        at_reference: bool = False,
        capped: bool = True,
    ) -> Decimal:
        """Fill as much of ``order`` as the bar, the cash and the rules allow.

        Returns the quantity filled. ``at_reference`` is for limit orders, which trade at
        their own price.
        """
        rules = self.rules[order.instrument_id]
        holding = self.holdings.get(order.instrument_id)
        held = holding.quantity if holding else _ZERO
        buying = order.side == "BUY"
        if buying:
            wanted = order.quantity if order.quantity is not None else None
        else:
            wanted = held if order.sell_all or order.quantity is None else min(order.quantity, held)
            if wanted <= 0:
                return _ZERO
        available = bar.volume * self.cost.participation_cap_pct / _HUNDRED if capped else None

        # The price moves further against a larger order, so size and price are settled together.
        def price_for(quantity: Decimal) -> Decimal:
            if at_reference:
                return reference
            share = quantity / bar.volume if bar.volume > 0 else _ZERO
            drag = self._drag + self.cost.impact_pct / _HUNDRED * min(share, Decimal(1))
            if buying:
                return quantize_to_step(reference * (1 + drag), rules.tick_size, Rounding.CEILING)
            return max(
                quantize_to_step(reference * (1 - drag), rules.tick_size, Rounding.FLOOR),
                rules.tick_size,
            )

        if buying:
            budget = self.cash if order.quote_amount is None else min(order.quote_amount, self.cash)
            ceiling = wanted if wanted is not None else self._lots(budget / price_for(_ZERO), order.instrument_id)  # fmt: skip
            quantity = self._lots(ceiling, order.instrument_id)
        else:
            assert wanted is not None
            budget = _ZERO
            quantity = wanted
        partial = False
        if available is not None and quantity > available:
            quantity, partial = self._lots(available, order.instrument_id), True
        if quantity <= 0:
            return _ZERO
        price = price_for(quantity)
        if buying:
            affordable = self._affordable(order.instrument_id, quantity, price, budget)
            if affordable < quantity:
                partial = partial or order.quantity is not None
                quantity = affordable
                if quantity <= 0:
                    return _ZERO
                price = min(price, price_for(quantity)) if not at_reference else price
        notional = quantity * price
        selling_out = not buying and quantity == held
        if not selling_out and (
            quantity < rules.min_quantity
            or (rules.min_notional is not None and notional < rules.min_notional)
        ):
            return _ZERO  # below the instrument's minimum order: not sent

        fees = self._fees(order.side, notional)
        explicit = sum(fees.values(), _ZERO)
        implicit = abs(price - reference) * quantity
        spread = min(implicit, reference * quantity * self.cost.half_spread_pct / _HUNDRED)
        if at_reference:
            spread = implicit = _ZERO
        for bucket, amount in (*fees.items(), ("SPREAD", spread), ("SLIPPAGE", implicit - spread)):
            if amount:
                self.result.costs[bucket] = self.result.costs.get(bucket, _ZERO) + amount

        realised: Decimal | None = None
        if buying:
            if holding is None:
                holding = self.holdings[order.instrument_id] = _Holding(highest_close=bar.close)
            self.cash -= notional + explicit
            holding.quantity += quantity
            holding.cost += notional + explicit
        else:
            assert holding is not None
            released = holding.cost * quantity / holding.quantity
            realised = notional - explicit - released
            self.cash += notional - explicit
            holding.quantity -= quantity
            holding.cost -= released
            if holding.quantity <= 0:
                del self.holdings[order.instrument_id]
        fill = Fill(
            at=bar.start, instrument_id=order.instrument_id, side=order.side, quantity=quantity,
            price=price, reference_price=reference, costs=explicit + implicit,
            order_type=order.order_type, reason=order.reason, tag=order.tag, partial=partial,
            realised=realised,
        )  # fmt: skip
        self.result.fills.append(fill)
        if bar.volume > 0:
            self.result.peak_participation = max(self.result.peak_participation, quantity / bar.volume)  # fmt: skip
        self.strategy.on_fill(fill)
        return quantity

    # -- orders against one bar ----------------------------------------------------------

    def match(self, instrument_id: str, bar: Bar) -> None:
        queued, self.market = (
            [o for o in self.market if o.instrument_id == instrument_id],
            [o for o in self.market if o.instrument_id != instrument_id],
        )
        if bar.volume > 0:
            for order in queued:
                self.execute(order, bar, bar.open)
        mine = [(tag, o) for tag, o in self.resting.items() if o.instrument_id == instrument_id]
        # Stops first: when a bar could have hit both a stop and a target, assume the stop.
        for tag, order in sorted(mine, key=lambda item: item[1].order_type != "STOP"):
            if tag not in self.resting or bar.volume <= 0:
                continue
            assert order.price is not None
            if order.side == "SELL" and instrument_id not in self.holdings:
                del self.resting[tag]
                continue
            if order.order_type == "STOP":
                if bar.low <= order.price:
                    self.execute(order, bar, min(bar.open, order.price))
                    del self.resting[tag]
                continue
            through = bar.low < order.price if order.side == "BUY" else bar.high > order.price
            if not through:
                continue
            filled = self.execute(order, bar, order.price, at_reference=True)
            if order.sell_all or order.quantity is None or filled >= order.quantity:
                del self.resting[tag]
            elif filled > 0:
                self.resting[tag] = _with_quantity(order, order.quantity - filled)
        for tag in [t for t, o in self.resting.items() if o.side == "SELL" and o.instrument_id not in self.holdings]:  # fmt: skip
            del self.resting[tag]

    def accept(self, orders: Sequence[OrderRequest], cancel: Sequence[str]) -> None:
        for tag in cancel:
            self.resting.pop(tag, None)
        for order in orders:
            rules = self.rules[order.instrument_id]
            if order.order_type == "MARKET":
                self.market.append(order)
                continue
            if order.price is None or order.price <= 0 or not order.tag:
                raise ValueError("a resting order needs a price and a tag")
            if order.order_type == "STOP" and order.side != "SELL":
                raise ValueError("only protective sell stops are supported")
            # Round the price to the tick, away from a fill: never easier than asked.
            rounding = Rounding.CEILING if order.side == "SELL" and order.order_type == "LIMIT" else Rounding.FLOOR  # fmt: skip
            price = max(quantize_to_step(order.price, rules.tick_size, rounding), rules.tick_size)
            self.resting[order.tag] = _with_price(order, price)

    def equity(self, closes: Mapping[str, Decimal]) -> Decimal:
        return self.cash + sum((h.quantity * closes[i] for i, h in self.holdings.items()), _ZERO)


def _with_quantity(order: OrderRequest, quantity: Decimal) -> OrderRequest:
    return OrderRequest(order.instrument_id, order.side, order.order_type, quantity, None,
                        False, order.price, order.tag, order.reason)  # fmt: skip


def _with_price(order: OrderRequest, price: Decimal) -> OrderRequest:
    return OrderRequest(order.instrument_id, order.side, order.order_type, order.quantity,
                        order.quote_amount, order.sell_all, price, order.tag, order.reason)  # fmt: skip


def compute_indicators(
    series: Sequence[Bar], specs: Mapping[str, IndicatorSpec]
) -> dict[str, list[Decimal | None]]:
    columns = {
        name: [getattr(b, name) for b in series] for name in ("open", "high", "low", "close")
    }
    return {
        name: indicators.compute(
            spec.type, spec.period, source=columns[spec.source], high=columns["high"],
            low=columns["low"], close=columns["close"], width=spec.width,
        )
        for name, spec in specs.items()
    }  # fmt: skip


def run(
    strategy: Strategy,
    bars: Mapping[str, Sequence[Bar]],
    rules: Mapping[str, InstrumentRules],
    cost: CostModel,
    *,
    initial_cash: Decimal,
    currency: str,
    trade_from: datetime | None = None,
    end: datetime | None = None,
) -> RunResult:
    """Run ``strategy`` over ``bars``.

    Bars before ``trade_from`` are history only: indicators see them, nothing trades. Bars
    at or after ``end`` are not read at all.
    """
    with indicators.exact():
        return _run(strategy, bars, rules, cost, initial_cash, currency, trade_from, end)


def _run(
    strategy: Strategy,
    all_bars: Mapping[str, Sequence[Bar]],
    rules: Mapping[str, InstrumentRules],
    cost: CostModel,
    initial_cash: Decimal,
    currency: str,
    trade_from: datetime | None,
    end: datetime | None,
) -> RunResult:
    bars = {
        instrument_id: [b for b in series if end is None or b.start < end]
        for instrument_id, series in all_bars.items()
    }
    computed = {i: compute_indicators(series, strategy.indicators) for i, series in bars.items()}
    timeline = sorted({b.start for series in bars.values() for b in series})
    position_of = {i: {b.start: n for n, b in enumerate(series)} for i, series in bars.items()}
    result = RunResult(initial_cash=initial_cash, final_equity=initial_cash)
    book = _Book(initial_cash, rules, cost, currency, strategy, result)
    closes: dict[str, Decimal] = {}
    last_bar: dict[str, Bar] = {}
    step = 0
    for now in timeline:
        trading = trade_from is None or now >= trade_from
        present = {i: position_of[i][now] for i in bars if now in position_of[i]}
        for instrument_id, index in present.items():
            bar = bars[instrument_id][index]
            if trading:
                book.match(instrument_id, bar)
            closes[instrument_id] = bar.close
            last_bar[instrument_id] = bar
            holding = book.holdings.get(instrument_id)
            if holding is not None:
                holding.highest_close = max(holding.highest_close, bar.close)
        if not trading:
            continue
        equity = book.equity(closes)
        result.equity.append((now, equity))
        result.bars += 1
        result.bars_exposed += 1 if book.holdings else 0
        context = Context(
            now=now,
            step=step,
            views={i: View(bars[i], computed[i], index) for i, index in present.items()},
            cash=book.cash,
            equity=equity,
            positions={
                i: Position(h.quantity, h.cost / h.quantity, h.highest_close)
                for i, h in book.holdings.items()
            },
            open_orders=tuple(
                OpenOrder(
                    tag,
                    o.instrument_id,
                    o.side,
                    o.order_type,
                    o.price or _ZERO,
                    o.quantity or _ZERO,
                )
                for tag, o in book.resting.items()
            ),
            rules=rules,
        )
        decision = strategy.on_bar(context)
        step += 1
        result.decisions.append((now, tuple(decision.orders), tuple(decision.cancel)))
        book.accept(decision.orders, decision.cancel)

    # Close out: sell what is left at the last close, with costs, ignoring the volume cap.
    for instrument_id in list(book.holdings):
        bar = last_bar[instrument_id]
        book.execute(
            OrderRequest(instrument_id, "SELL", sell_all=True, reason="end of test"),
            bar, bar.close, capped=False,
        )  # fmt: skip
    result.final_equity = book.cash
    if result.equity:
        result.equity[-1] = (result.equity[-1][0], book.cash)
    return result
