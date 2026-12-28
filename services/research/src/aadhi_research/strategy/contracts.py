"""A rule strategy that trades futures or options on the instrument its rules read.

The rules see the candles of the underlying, as always. What is bought and sold is a contract
on it, chosen by fixed rules:

- the nearest end that is still at least ``min_days`` away;
- for an option, the strike nearest to the underlying's price, and none at all when the price
  has left the strikes that were listed;
- ``close_days`` before its end a contract is sold. Only when that sale is filled is the next
  one bought, and only while the exit rule does not hold.

Contracts are only ever bought and then sold, so no more can be lost than was paid for an
option or than a future is worth. Stops and targets are worked out from the price of the
contract, not from that of the underlying. Moving to the next contract is no decision, so it
renews none of them: what the earlier contracts of a position made or lost counts on.

A backtest and a bot use this same class, so what was tested is what runs.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models

from aadhi_research.strategy.builtin import RuleStrategy, evaluate, fraction
from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.sdk import (
    Context,
    Decision,
    Fill,
    InstrumentRules,
    OrderRequest,
    Position,
)
from aadhi_research.strategy.spec import ContractUse, IndicatorSpec, Risk, RulesParams

__all__ = ["FORCED", "ROLL", "SETTLEMENT", "Choice", "ContractStrategy", "choose", "rules_of"]

ROLL: Final = "roll"
"""Tag of the two orders that move a position to the next contract."""
SETTLEMENT: Final = "settlement"
"""Tag of the fill that ends a contract."""
FORCED: Final = frozenset({ROLL, SETTLEMENT})
"""Fills that come from the calendar and not from a decision of the rules."""


def rules_of(instrument: models.Instrument) -> InstrumentRules:
    """The trading rules of an instrument that sizing and fills must respect."""
    least = instrument.min_quantity
    return InstrumentRules(
        instrument_id=instrument.instrument_id,
        tick_size=instrument.tick_size,
        lot_size=instrument.lot_size,
        min_quantity=least if least is not None else instrument.lot_size,
        min_notional=instrument.min_notional.amount if instrument.min_notional is not None else None,
        asset_class=instrument.asset_class,
        currency=instrument.quote_currency,
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Choice:
    contract: models.Instrument | None
    reason: str
    """Why this contract, or why none, in words a person can read."""


def _fits(contract: models.Instrument, use: ContractUse) -> bool:
    if contract.contract_multiplier not in (None, 1):
        return False  # sizes and values here count units of the underlying
    if use.kind == "FUTURE":
        return contract.asset_class is models.AssetClass.FUTURE
    return (
        contract.asset_class is models.AssetClass.OPTION
        and contract.strike is not None
        and contract.option_type is not None
        and contract.option_type.value == use.kind
    )


def choose(
    listed: Sequence[models.Instrument], use: ContractUse, spot: Any, at: datetime
) -> Choice:
    """The contract to buy at ``at`` with the underlying at ``spot``. Only contracts that were
    listed by then are looked at."""
    soonest = at + timedelta(days=use.min_days)
    open_now = [
        (c.expiry, c)
        for c in listed
        if _fits(c, use) and c.expiry is not None and c.listed_at is not None
        and c.listed_at <= at and c.expiry >= soonest
    ]  # fmt: skip
    if not open_now:
        return Choice(None, f"no contract is listed that ends in {use.min_days} days or later")
    end = min(expiry for expiry, _ in open_now)
    ends = [c for expiry, c in open_now if expiry == end]
    day = end.date().isoformat()
    if use.kind == "FUTURE":
        found = min(ends, key=lambda c: c.instrument_id)
        return Choice(found, f"{found.symbol}, the future that ends next, on {day}")
    strikes = [c.strike for c in ends if c.strike is not None]
    if not min(strikes) <= spot <= max(strikes):
        return Choice(None, "the price has left the strikes that are listed")
    # At the same distance the lower strike is taken, so the choice never depends on order.
    found = min(ends, key=lambda c: (abs((c.strike or 0) - spot), c.strike))
    return Choice(found, f"{found.symbol}, the strike nearest to the price, ending on {day}")


@dataclass(slots=True)
class _Chain:
    """One position over all the contracts it was held in, in money."""

    stake: Decimal
    """What its first contract cost."""
    carried: Decimal = Decimal(0)
    """Made or lost so far by what was sold, after costs."""
    peak: Decimal = Decimal(0)
    """The most it was worth at a close."""

    @property
    def cash(self) -> Decimal:
        """What the stake has become where nothing is held."""
        return self.stake + self.carried


class ContractStrategy:
    """Runs the rules on the underlying and hands their orders on in a contract."""

    def __init__(
        self,
        inner: RuleStrategy,
        params: RulesParams,
        risk: Risk,
        use: ContractUse,
        underlying_id: str,
        listed: Sequence[models.Instrument],
        closes: Callable[[datetime], datetime],
    ) -> None:
        self._inner = inner
        self._exit = params.exit
        self._risk = risk
        self._use = use
        self._underlying_id = underlying_id
        self._listed = {c.instrument_id: c for c in listed}
        self._closes = closes
        self._rolling = False
        self._chain: _Chain | None = None
        self._sold = False
        self.last_choice: Choice | None = None
        """The newest choice, for the record of a decision."""

    @property
    def indicators(self) -> Mapping[str, IndicatorSpec]:
        return self._inner.indicators

    def on_fill(self, fill: Fill) -> None:
        # A contract that ran to its end was held on purpose: the rules had not left it.
        if fill.tag == SETTLEMENT:
            self._rolling = True
        if fill.side == "SELL" and fill.realised is not None:
            if self._chain is None:  # bought and ended within one candle
                self._chain = _Chain(fill.quantity * fill.price - fill.costs - fill.realised)
            self._chain.carried += fill.realised
            self._sold = True

    def snapshot(self) -> dict[str, Any]:
        chain = self._chain
        return {
            "rolling": self._rolling,
            "rules": self._inner.snapshot(),
            "sold": self._sold,
            "chain": None if chain is None else {
                "stake": format(chain.stake, "f"),
                "carried": format(chain.carried, "f"),
                "peak": format(chain.peak, "f"),
            },
        }  # fmt: skip

    def restore(self, state: Mapping[str, Any]) -> None:
        self._rolling = bool(state.get("rolling", False))
        self._inner.restore(dict(state.get("rules", {})))
        self._sold = bool(state.get("sold", False))
        chain = state.get("chain")
        self._chain = _Chain(**{k: Decimal(v) for k, v in chain.items()}) if chain else None

    def _follow(self, position: Position) -> Decimal:
        """Bring the record of the position up to date. Returns what to add to a price of the
        contract held now to get the worth of the whole position, for each unit held."""
        cost = position.average_cost * position.quantity
        if self._chain is None:
            self._chain = _Chain(cost)
        chain = self._chain
        if not self._sold:  # still the first purchase, which may be filled in parts
            chain.stake = cost
        shift = (
            CONTEXT.divide(chain.cash, position.quantity) - position.average_cost
            if self._sold else Decimal(0)
        )  # fmt: skip
        chain.peak = max(chain.peak, (position.highest_close + shift) * position.quantity)
        return shift

    def _over(self) -> bool:
        """Whether the position already reached its stop or its target between two contracts."""
        chain, risk = self._chain, self._risk
        if chain is None:
            return False
        return (
            (risk.stop_loss_pct is not None
             and chain.cash <= chain.stake * (1 - fraction(risk.stop_loss_pct)))
            or (risk.trailing_stop_pct is not None
                and chain.cash <= chain.peak * (1 - fraction(risk.trailing_stop_pct)))
            or (risk.take_profit_pct is not None
                and chain.cash >= chain.stake * (1 + fraction(risk.take_profit_pct)))
        )  # fmt: skip

    def _held(self, context: Context, contract_id: str, position: Position) -> Decision:
        """The rules' orders for what is held, with stops and targets for the whole position."""
        shift = self._follow(position)
        chain = self._chain
        assert chain is not None
        whole = position
        if self._sold:
            whole = Position(
                position.quantity,
                CONTEXT.divide(chain.stake, position.quantity),
                CONTEXT.divide(chain.peak, position.quantity),
            )
        wanted = self._ask(context, whole)
        orders, cancel = [], list(wanted.cancel)
        for order in wanted.orders:
            if order.side != "SELL":
                continue
            order = dataclasses.replace(order, instrument_id=contract_id)
            if order.price is not None:
                price = order.price - shift
                if price > 0:
                    order = dataclasses.replace(order, price=price)
                elif order.order_type == "STOP":
                    cancel.append(order.tag)  # not even a worthless contract reaches it
                    continue
                else:  # the target is reached at any price
                    order = OrderRequest(contract_id, "SELL", sell_all=True, reason=order.reason)
            orders.append(order)
        return Decision(orders, cancel)

    def _ask(self, context: Context, held: Position | None) -> Decision:
        """What the rules want, as if they traded the underlying."""
        mine = self._underlying_id
        return self._inner.on_bar(
            dataclasses.replace(
                context,
                positions={mine: held} if held is not None else {},
                open_orders=tuple(
                    dataclasses.replace(o, instrument_id=mine) for o in context.open_orders
                ),
            )
        )

    def on_bar(self, context: Context) -> Decision:
        view = context.views.get(self._underlying_id)
        if view is None:
            return Decision()
        self.last_choice = None
        leave = self._exit is not None and evaluate(self._exit, view)
        at = self._closes(context.now)
        held = next(((i, p) for i, p in context.positions.items() if i in self._listed), None)
        if held is not None:
            contract_id, position = held
            end = self._listed[contract_id].expiry
            assert end is not None
            wanted = self._held(context, contract_id, position)
            if not leave and end - at <= timedelta(days=self._use.close_days):
                self._rolling = True
                sale = OrderRequest(
                    contract_id, "SELL", sell_all=True, tag=ROLL, reason="the contract ends soon"
                )
                return Decision([sale], sorted({o.tag for o in context.open_orders}))
            self._rolling = False
            return wanted
        rolling, self._rolling = self._rolling and not leave and not self._over(), False
        if not rolling:
            self._chain, self._sold = None, False
        wanted = self._ask(context, None)
        buys = [o for o in wanted.orders if o.side == "BUY"]
        if rolling and not buys:
            buys = [self._inner.purchase(context, self._underlying_id)]
        if not buys:
            return Decision((), wanted.cancel)
        self.last_choice = found = choose(list(self._listed.values()), self._use, view.close, at)
        if found.contract is None:
            return Decision((), wanted.cancel)
        contract_id = found.contract.instrument_id
        return Decision(
            [
                dataclasses.replace(
                    o, instrument_id=contract_id, tag=ROLL if rolling else o.tag,
                    reason=f"{'next contract' if rolling else o.reason}: {found.reason}",
                )
                for o in buys
            ],
            wanted.cancel,
        )  # fmt: skip
