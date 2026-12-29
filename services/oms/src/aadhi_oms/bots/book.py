"""A bot's own book: the cash it was given, what it holds, its resting orders and what its
strategy remembers.

The account may hold other positions and other bots. A bot sees and sizes on its own book
only, so it can never sell what it did not buy or spend more than it was given. The book is
updated from fills the order manager recorded, each fill once. All arithmetic is exact.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.sdk import OpenOrder, Position

__all__ = ["Book", "Holding", "Working"]

_ZERO = Decimal(0)


def _d(value: Any) -> Decimal:
    return Decimal(str(value))


def _s(value: Decimal) -> str:
    return format(value, "f")


def piece_tag(tag: str, number: int) -> str:
    """The tag of a further piece of a resting order that was too large for one (ADR 0090)."""
    return f"{base_tag(tag)}#{number}" if tag else ""


def base_tag(tag: str) -> str:
    """The tag the strategy gave, whichever piece of its order this is."""
    return tag.partition("#")[0]


@dataclass
class Holding:
    quantity: Decimal
    cost: Decimal
    """What the units held cost in total, costs of buying included."""
    highest_close: Decimal

    @property
    def average_cost(self) -> Decimal:
        return CONTEXT.divide(self.cost, self.quantity)


@dataclass
class Working:
    """An order of the bot that is not known to have ended."""

    order_id: str
    tag: str
    instrument_id: str
    side: str
    order_type: str
    price: Decimal | None
    quantity: Decimal
    reserve: Decimal
    """Cash set aside per unit for a buy that has not filled yet."""
    filled: Decimal = _ZERO
    fills_seen: int = 0
    reason: str = ""

    @property
    def remaining(self) -> Decimal:
        return self.quantity - self.filled


@dataclass
class Book:
    cash: Decimal
    realised: Decimal = _ZERO
    fees: Decimal = _ZERO
    step: int = 0
    holdings: dict[str, Holding] = field(default_factory=dict)
    working: dict[str, Working] = field(default_factory=dict)
    strategy_state: dict[str, Any] = field(default_factory=dict)
    # Per instrument, the corporate actions its price history was last restated for. What
    # the book holds and what the strategy remembers are in the shares of that moment.
    basis: dict[str, str] = field(default_factory=dict)
    # True from the moment the bot was halted with its orders to be taken out of the market,
    # until a person switches it on again. While it is set, a cancel that failed is repeated.
    withdrawn: bool = False
    rejections: int = 0
    """Orders risk refused in a row."""
    leaving: dict[str, str] = field(default_factory=dict)
    """Instruments whose rules said to sell everything, with the reason, until that is done.
    A rule can say so on one candle only, so a sale that could not go then is asked for again."""
    contracts: dict[str, dict[str, str]] = field(default_factory=dict)
    """The futures and options the bot has, or has an order in: the time each ends
    (``expiry``), its ``asset_class`` and its ``symbol``."""

    # -- what the strategy sees ----------------------------------------------------------

    def available_cash(self, *, without_tag: str | None = None) -> Decimal:
        held_back = sum(
            (w.remaining * w.reserve for w in self.working.values()
             if w.side == "BUY" and (without_tag is None or base_tag(w.tag) != without_tag)),
            _ZERO,
        )  # fmt: skip
        return max(self.cash - held_back, _ZERO)

    def sellable(
        self, instrument_id: str, *, without_tag: str | None = None, without: Collection[str] = ()
    ) -> Decimal:
        """Units held that no resting sell order already speaks for. ``without`` are orders
        that will have left the market before anything is sold."""
        holding = self.holdings.get(instrument_id)
        if holding is None:
            return _ZERO
        promised = sum(
            (w.remaining for w in self.working.values()
             if w.side == "SELL" and w.instrument_id == instrument_id
             and w.order_id not in without
             and (without_tag is None or base_tag(w.tag) != without_tag)),
            _ZERO,
        )  # fmt: skip
        return max(holding.quantity - promised, _ZERO)

    def exposed(self, instrument_id: str) -> bool:
        """True while the book holds the instrument or has an order in it that has not ended."""
        held = self.holdings.get(instrument_id)
        return (held is not None and held.quantity != 0) or any(
            w.instrument_id == instrument_id for w in self.working.values()
        )

    def equity(self, closes: dict[str, Decimal]) -> Decimal:
        return self.cash + sum(
            (h.quantity * closes.get(i, h.average_cost) for i, h in self.holdings.items()), _ZERO
        )

    def positions(self) -> dict[str, Position]:
        return {
            i: Position(h.quantity, h.average_cost, h.highest_close)
            for i, h in self.holdings.items()
        }

    def open_orders(self) -> list[OpenOrder]:
        """What rests, as the strategy asked for it: an order sent in pieces is one order."""
        asked: dict[str, list[Working]] = {}
        for w in self.working.values():
            if w.tag:
                asked.setdefault(base_tag(w.tag), []).append(w)
        return [
            OpenOrder(tag, one.instrument_id, one.side, one.order_type, one.price or _ZERO,  # type: ignore[arg-type]
                      sum((w.remaining for w in pieces), _ZERO))
            for tag, pieces in asked.items() for one in pieces[:1]
        ]  # fmt: skip

    def by_tag(self, tag: str) -> list[Working]:
        """The orders that rest for one tag: one, or the pieces it was sent in."""
        return [w for w in self.working.values() if w.tag and base_tag(w.tag) == tag]

    def mark(self, closes: dict[str, Decimal]) -> None:
        for instrument_id, holding in self.holdings.items():
            close = closes.get(instrument_id)
            if close is not None and close > holding.highest_close:
                holding.highest_close = close

    # -- fills ---------------------------------------------------------------------------

    def apply_fill(self, order: Working, quantity: Decimal, price: Decimal, fees: Decimal) -> Decimal | None:  # fmt: skip
        """Book one fill. Returns the net result of the units sold, or None for a buy."""
        order.filled += quantity
        order.fills_seen += 1
        self.fees += fees
        holding = self.holdings.get(order.instrument_id)
        if order.side == "BUY":
            paid = quantity * price + fees
            self.cash -= paid
            if holding is None:
                self.holdings[order.instrument_id] = Holding(quantity, paid, price)
            else:
                holding.quantity += quantity
                holding.cost += paid
            return None
        proceeds = quantity * price - fees
        self.cash += proceeds
        if holding is None:  # never expected: a bot sells only what it holds
            self.realised += proceeds
            return proceeds
        sold = min(quantity, holding.quantity)
        cost = holding.cost if sold == holding.quantity else holding.average_cost * sold
        result = proceeds - cost
        self.realised += result
        holding.quantity -= sold
        holding.cost -= cost
        if holding.quantity <= 0:
            del self.holdings[order.instrument_id]
        return result

    def settle(self, instrument_id: str, value: Decimal, tax: Decimal) -> tuple[Decimal, Decimal]:
        """End a held contract in cash, all of it for ``value``. Returns the units and the net
        result."""
        holding = self.holdings.pop(instrument_id)
        self.fees += tax
        proceeds = value - tax
        self.cash += proceeds
        result = proceeds - holding.cost
        self.realised += result
        self.leaving.pop(instrument_id, None)
        return holding.quantity, result

    def forget_contracts(self) -> None:
        """Drop the terms of contracts the bot no longer has anything to do with."""
        self.contracts = {i: terms for i, terms in self.contracts.items() if self.exposed(i)}

    # -- storage -------------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        return {
            "cash": _s(self.cash),
            "realised": _s(self.realised),
            "fees": _s(self.fees),
            "step": self.step,
            "rejections": self.rejections,
            "holdings": {
                i: {"quantity": _s(h.quantity), "cost": _s(h.cost), "highest_close": _s(h.highest_close)}
                for i, h in self.holdings.items()
            },
            "working": {
                w.order_id: {
                    "tag": w.tag, "instrument_id": w.instrument_id, "side": w.side,
                    "order_type": w.order_type, "price": _s(w.price) if w.price is not None else None,
                    "quantity": _s(w.quantity), "reserve": _s(w.reserve), "filled": _s(w.filled),
                    "fills_seen": w.fills_seen, "reason": w.reason,
                }
                for w in self.working.values()
            },
            "strategy_state": self.strategy_state,
            "basis": self.basis,
            "withdrawn": self.withdrawn,
            "leaving": self.leaving,
            "contracts": self.contracts,
        }  # fmt: skip

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Book:
        return cls(
            cash=_d(data["cash"]),
            realised=_d(data.get("realised", "0")),
            fees=_d(data.get("fees", "0")),
            step=int(data.get("step", 0)),
            rejections=int(data.get("rejections", 0)),
            holdings={
                i: Holding(_d(h["quantity"]), _d(h["cost"]), _d(h["highest_close"]))
                for i, h in data.get("holdings", {}).items()
            },
            working={
                order_id: Working(
                    order_id, w["tag"], w["instrument_id"], w["side"], w["order_type"],
                    _d(w["price"]) if w["price"] is not None else None, _d(w["quantity"]),
                    _d(w["reserve"]), _d(w["filled"]), int(w["fills_seen"]), w.get("reason", ""),
                )
                for order_id, w in data.get("working", {}).items()
            },
            strategy_state=dict(data.get("strategy_state", {})),
            basis=dict(data.get("basis", {})),
            withdrawn=bool(data.get("withdrawn", False)),
            leaving=dict(data.get("leaving", {})),
            contracts=dict(data.get("contracts", {})),
        )  # fmt: skip
