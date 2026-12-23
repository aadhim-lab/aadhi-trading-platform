"""What a strategy sees and what it may ask for.

A strategy is called once per bar with a ``Context``. Everything in the context ends at the
bar being decided on: a ``View`` refuses to look forward, so a strategy cannot use a price
it could not have known. A strategy answers with a ``Decision``: orders it would like and
resting orders it wants cancelled. Whether and at what price they fill is not its business;
in a backtest the engine decides, and on a bot every order still goes through the
independent risk service.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from aadhi_contracts import models

from aadhi_research.strategy.spec import IndicatorSpec

__all__ = [
    "Bar",
    "Context",
    "Decision",
    "Fill",
    "InstrumentRules",
    "OpenOrder",
    "OrderRequest",
    "Position",
    "Strategy",
    "View",
]

OrderType = Literal["MARKET", "LIMIT", "STOP"]
Side = Literal["BUY", "SELL"]


@dataclass(frozen=True, slots=True)
class Bar:
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(frozen=True, slots=True)
class InstrumentRules:
    """The trading rules of one instrument that sizing and fills must respect."""

    instrument_id: str
    tick_size: Decimal
    lot_size: Decimal
    min_quantity: Decimal
    min_notional: Decimal | None
    asset_class: models.AssetClass
    currency: str


@dataclass(frozen=True, slots=True)
class Position:
    quantity: Decimal
    average_cost: Decimal
    """Cost per unit including what was paid in costs to buy it."""
    highest_close: Decimal
    """Highest close since the position was opened, for trailing stops."""


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """An order a strategy would like. Exactly one way of sizing is given."""

    instrument_id: str
    side: Side
    order_type: OrderType = "MARKET"
    quantity: Decimal | None = None
    quote_amount: Decimal | None = None
    """For a buy: spend up to this much, costs included."""
    sell_all: bool = False
    price: Decimal | None = None
    """Limit price, or the trigger of a stop."""
    tag: str = ""
    """Names a resting order. A new order with the same tag replaces the old one."""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OpenOrder:
    tag: str
    instrument_id: str
    side: Side
    order_type: OrderType
    price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class Fill:
    at: datetime
    instrument_id: str
    side: Side
    quantity: Decimal
    price: Decimal
    reference_price: Decimal
    costs: Decimal
    order_type: OrderType
    reason: str
    tag: str
    partial: bool
    realised: Decimal | None
    """Net result of the units sold, after all costs. None for a buy."""


@dataclass(frozen=True, slots=True)
class Decision:
    orders: Sequence[OrderRequest] = ()
    cancel: Sequence[str] = ()


class View:
    """The history of one instrument up to and including the bar being decided on."""

    __slots__ = ("_bars", "_end", "_indicators")

    def __init__(
        self, bars: Sequence[Bar], indicators: Mapping[str, Sequence[Decimal | None]], end: int
    ) -> None:
        self._bars = bars
        self._indicators = indicators
        self._end = end

    def __len__(self) -> int:
        return self._end + 1

    def _index(self, offset: int) -> int | None:
        if offset < 0:
            raise ValueError("a strategy cannot read bars from the future")
        index = self._end - offset
        return index if index >= 0 else None

    def bar(self, offset: int = 0) -> Bar | None:
        index = self._index(offset)
        return self._bars[index] if index is not None else None

    def price(self, field: str, offset: int = 0) -> Decimal | None:
        bar = self.bar(offset)
        return getattr(bar, field) if bar is not None else None

    def indicator(self, name: str, offset: int = 0) -> Decimal | None:
        index = self._index(offset)
        return self._indicators[name][index] if index is not None else None

    @property
    def close(self) -> Decimal:
        return self._bars[self._end].close


@dataclass(frozen=True, slots=True)
class Context:
    now: datetime
    """Start time of the bar that has just closed."""
    step: int
    """Bars since the strategy was started."""
    views: Mapping[str, View]
    """Instruments that have a bar at ``now``."""
    cash: Decimal
    equity: Decimal
    positions: Mapping[str, Position]
    open_orders: Sequence[OpenOrder]
    rules: Mapping[str, InstrumentRules]


class Strategy(Protocol):
    """One run of one strategy. It may keep state between bars."""

    @property
    def indicators(self) -> Mapping[str, IndicatorSpec]:
        """Indicators the runtime computes for every instrument before the first bar."""
        ...

    def on_bar(self, context: Context) -> Decision: ...

    def on_fill(self, fill: Fill) -> None: ...

    def snapshot(self) -> dict[str, Any]:
        """What the strategy remembers between bars, as plain JSON data. A bot stores it
        after every bar so that a restart continues where the run stopped."""
        ...

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back what ``snapshot`` returned."""
        ...
