"""How a price gap bot looks, decides and settles (ADR 0094).

Every look reads the quotes of all its instruments at once and compares every way round
between the listings of the same thing. It acts on a gap only when enough is left after the
costs of a real market, and only when the look before showed it too. A purchase and its sale
are one plan. The sale goes out after the purchase has filled, for as much as was bought.
What the sale leaves over is sold at the next look, where the price is best.

Nothing is borrowed. The bot first buys holdings on every exchange, and sells from those.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_contracts.base import format_decimal
from aadhi_research.strategy import gaps
from aadhi_research.strategy.gaps import Look
from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.sdk import OrderRequest
from aadhi_research.strategy.spec import GapParams, StrategySpec
from aadhi_sdk.money import Rounding, quantize_to_step

from aadhi_oms.bots.book import Book

__all__ = [
    "LOOK", "NO_PARTNER", "Decided", "Leg", "attach", "decide", "report", "unpaired", "wanted_legs",
]  # fmt: skip

LOOK: Final = timedelta(seconds=15)
"""How old a plan may grow is counted in these: a price gap does not wait."""
_AGAIN_WITHIN: Final = timedelta(minutes=3)
"""Two looks further apart than this are not two in a row."""
_LEARNS_FOR: Final = timedelta(days=1)
"""How long a trade that fell short raises the bar. One bad trade could otherwise raise it so
far that no trade ever follows to lower it again."""
_LONGEST_PAUSE: Final = timedelta(minutes=10)
"""A left-over nobody buys is offered again after a pause twice as long each time, up to this.
Every offer is an order with its own signed record."""
_STOCK_TRIES: Final = 5
_STOCK_LOOKS: Final = 60
_ZERO: Final = Decimal(0)
_HUNDRED: Final = Decimal(100)
_PCT: Final = Decimal("0.0001")

NO_PARTNER: Final = (
    "{symbol} on {venue} has no second listing here to compare it with. A price gap bot needs "
    "the same share or coin on two exchanges, for example BTCINR on SIM and on SIM2. Futures and "
    "options are not supported yet, and a simulated price is never compared with a real one."
)
STOPPED: Final = (
    "Everything together had lost {pct}% of the money the bot was given, so it sold what it held "
    "and stopped."
)
UNCHECKED: Final = (
    "The stop cannot be checked now, because {symbols} has no usable price on any exchange here. "
    "Until it has one, the bot buys nothing new."
)
WAITING: Final = (
    "The bot is stopping. It still has to sell {symbols}, which has no usable price now, and "
    "tries again at every look."
)
STATEMENT: Final = (
    "The gaps on the simulated exchanges are made by us, so a gain here says nothing about a real "
    "market. There most gaps are smaller than the costs, and faster traders close the others."
)


@dataclass(frozen=True, slots=True)
class Leg:
    """What became of one order the bot sent."""

    instrument_id: str
    side: str
    units: Decimal
    value: Decimal


@dataclass(slots=True)
class Decided:
    """What one look came to."""

    requests: list[OrderRequest]
    pairs: list[tuple[str, str]]
    """The instruments of each purchase and of the sale that waits for it."""
    notes: list[str]
    stopped: str | None = None


def unpaired(instruments: Sequence[models.Instrument]) -> models.Instrument | None:
    """The first instrument without a second listing of the same thing, or None."""
    paired = {i.instrument_id for group in gaps.groups(instruments) for i in group}
    return next((i for i in instruments if i.instrument_id not in paired), None)


def wanted_legs(state: dict[str, Any]) -> list[str]:
    """The client order IDs whose fills the next look has to know."""
    ids = [i for trade in state.get("trades", {}).values() for i in trade["orders"]]
    return [*ids, *state.get("stock", {}).get("orders", {}).values()]


def _d(value: Any) -> Decimal:
    return Decimal(str(value))


def _s(value: Decimal) -> str:
    return format(value, "f")


def _count(state: dict[str, Any], name: str, more: int = 1) -> None:
    state[name] = int(state.get(name, 0)) + more


def _units(quantity: Decimal, instrument: models.Instrument) -> Decimal:
    return quantize_to_step(max(quantity, _ZERO), instrument.lot_size, Rounding.DOWN)


def _least(instrument: models.Instrument) -> Decimal:
    return instrument.min_quantity if instrument.min_quantity is not None else instrument.lot_size


def _large_enough(quantity: Decimal, price: Decimal, instrument: models.Instrument) -> bool:
    least = instrument.min_notional.amount if instrument.min_notional is not None else _ZERO
    return quantity > 0 and quantity >= _least(instrument) and quantity * price >= least


class _Look:
    """One look: the state it changes and what it wants ordered."""

    def __init__(
        self, state: dict[str, Any], book: Book, spec: StrategySpec, capital: Decimal,
        instruments: Sequence[models.Instrument], quotes: dict[str, models.Quote],
        legs: dict[str, Leg], now: datetime,
    ) -> None:  # fmt: skip
        assert isinstance(spec.params, GapParams)
        self.state, self.book, self.spec, self.params = state, book, spec, spec.params
        self.capital, self.now = capital, now
        self.quotes, self.legs = quotes, legs
        self.groups = gaps.groups(instruments)
        self.by_id = {i.instrument_id: i for i in instruments}
        self.wants = Decided([], [], [])

    # -- what the last orders came to ----------------------------------------------------

    def _bid(self, instrument_id: str) -> Decimal | None:
        quote = self.quotes.get(instrument_id)
        return quote.bid if quote is not None and gaps.usable(quote) else None

    def settle(self) -> None:
        """Close the trades whose purchase has been sold again, and sell what is left of the
        others."""
        trades: dict[str, Any] = self.state.setdefault("trades", {})
        for name, trade in list(trades.items()):
            legs = [self.legs[i] for i in trade["orders"] if i in self.legs]
            bought = sum((leg.units for leg in legs if leg.side == "BUY"), _ZERO)
            if bought <= 0:
                _count(self.state, "gone")
                del trades[name]
                continue
            if not trade.get("counted"):
                trade["counted"] = True
                _count(self.state, "bought")
            sold = sum((leg.units for leg in legs if leg.side == "SELL"), _ZERO)
            left = bought - sold
            if left > 0 and not trade.get("short"):
                trade["short"] = True
                _count(self.state, "failed")
                self._rest(name)
            self._pause(trade, sold)
            if left > 0 and self._sell_rest(trade, left, sold):
                continue
            self._close(name, trade, legs, bought, left)

    def _rest(self, name: str) -> None:
        resting = self.state.setdefault("resting", {})
        failures = int(resting.get(name, {}).get("failures", 0)) + 1
        until = self.now + gaps.rest_after(failures)
        resting[name] = {"failures": failures, "until": until.isoformat()}

    def _pause(self, trade: dict[str, Any], sold: Decimal) -> None:
        """Wait longer with the next offer of a left-over when the last one sold nothing."""
        before = trade.pop("sold_before", None)
        if before is None:
            return
        misses = int(trade.get("misses", 0)) + 1 if sold <= _d(before) else 0
        trade["misses"] = misses
        pause = min(LOOK * 2 ** min(misses, 10), _LONGEST_PAUSE) if misses else timedelta(0)
        trade["again_at"] = (self.now + pause).isoformat()

    def _sell_rest(self, trade: dict[str, Any], left: Decimal, sold: Decimal) -> bool:
        """Ask for the sale of what a trade left over, wherever the bid is best. False when it
        is too little to be sold: it then stays with the holdings."""
        group = next((g for g in self.groups if trade["buy"] in {i.instrument_id for i in g}), [])
        possible = False
        best: tuple[Decimal, models.Instrument, Decimal] | None = None
        for instrument in group:
            quantity = _units(min(left, self.book.sellable(instrument.instrument_id)), instrument)
            bid = self._bid(instrument.instrument_id)
            if not _large_enough(quantity, bid if bid is not None else _d(trade["ask"]), instrument):  # fmt: skip
                continue
            possible = True
            if bid is not None and (best is None or bid > best[0]):
                best = (bid, instrument, quantity)
        again_at = trade.get("again_at")
        if best is not None and (again_at is None or self.now >= datetime.fromisoformat(again_at)):
            bid, instrument, quantity = best
            trade["sold_before"] = _s(sold)
            trade["asked"] = instrument.instrument_id
            self.wants.requests.append(
                OrderRequest(instrument.instrument_id, "SELL", "LIMIT", quantity=quantity, price=gaps.limit(instrument, "SELL", bid), reason="Sell what an earlier trade left over")
            )  # fmt: skip
        return possible

    def _close(self, name: str, trade: dict[str, Any], legs: list[Leg], bought: Decimal, left: Decimal) -> None:  # fmt: skip
        paid = sum((leg.value for leg in legs if leg.side == "BUY"), _ZERO)
        received = sum((leg.value for leg in legs if leg.side == "SELL"), _ZERO)
        fees = sum(
            (gaps.real_fees(self.by_id[leg.instrument_id], leg.side, leg.value) for leg in legs if leg.value > 0),
            _ZERO,
        )  # fmt: skip
        # What is too little to be sold is still held: it counts for what it cost.
        result = received + CONTEXT.divide(paid * left, bought) - paid - fees
        achieved = (CONTEXT.divide(result * _HUNDRED, paid)).quantize(_PCT)
        short = {"at": self.now.isoformat(), "pct": _s(_d(trade["expected"]) - achieved)}
        shortfalls = [*self.state.get("shortfalls", []), short]
        self.state["shortfalls"] = shortfalls[-gaps.LEARN_FROM :]
        self.state["result"] = _s(_d(self.state.get("result", "0")) + result)
        if not trade.get("short"):
            self.state.get("resting", {}).pop(name, None)
        del self.state["trades"][name]

    # -- the stop ------------------------------------------------------------------------

    def _worth(self, instrument_id: str) -> Decimal | None:
        """What one unit would bring now. When its own exchange has no usable bid, the lowest
        usable bid for the same thing elsewhere says it. An old price is never used."""
        own = self._bid(instrument_id)
        if own is not None:
            return own
        group = next((g for g in self.groups if instrument_id in {i.instrument_id for i in g}), [])
        bids = [bid for i in group if (bid := self._bid(i.instrument_id)) is not None]
        return min(bids, default=None)

    def _tell_stop(self, text: str, instrument_ids: list[str]) -> None:
        """Show why the stop cannot do its work now, and record it once when that begins."""
        symbols = ", ".join(sorted({self.by_id[i].symbol for i in instrument_ids}))
        note = text.format(symbols=symbols)
        if self.state.get("stop_note") != note:
            self.wants.notes.append(note)
        self.state["stop_note"] = note

    def stop(self) -> bool:
        """Whether the bot is on its way out. It then only sells."""
        limit = self.spec.risk.stop_loss_pct
        if limit is None:
            return False
        if not self.state.get("stopping"):
            worth = {i: self._worth(i) for i in self.book.holdings}
            unknown = [i for i, price in worth.items() if price is None]
            if unknown:
                self._tell_stop(UNCHECKED, unknown)
                return False
            self.state["stop_note"] = None
            known = {i: price for i, price in worth.items() if price is not None}
            if self.book.equity(known) > self.capital * (_HUNDRED - limit) / _HUNDRED:
                return False
            self.state["stopping"] = True
        self.wants.requests = []
        self.state["trades"] = {}
        waiting: list[str] = []
        for instrument_id in sorted(self.book.holdings):
            instrument = self.by_id[instrument_id]
            bid = self._bid(instrument_id)
            quantity = _units(self.book.sellable(instrument_id), instrument)
            price = bid if bid is not None else self.book.holdings[instrument_id].average_cost
            if not _large_enough(quantity, price, instrument):
                continue
            if bid is None:
                waiting.append(instrument_id)  # an order without a price would only be refused
                continue
            self.wants.requests.append(OrderRequest(instrument_id, "SELL", quantity=quantity, reason="Stop: everything together lost too much"))  # fmt: skip
        if waiting:
            self._tell_stop(WAITING, waiting)
        else:
            self.state["stop_note"] = None
        if not self.wants.requests and not waiting:
            self.wants.stopped = STOPPED.format(pct=format_decimal(limit))
        return True

    # -- the holdings it sells from ------------------------------------------------------

    def stock(self) -> bool:
        """Buy the first holdings, in parts no larger than what is on offer. True until that
        is done."""
        stock: dict[str, Any] = self.state.setdefault("stock", {})
        if stock.get("done"):
            return False
        members = [i for group in self.groups for i in group]
        if "left" not in stock:
            share = CONTEXT.divide(self.capital * self.params.stock_pct, _HUNDRED * len(members))
            stock["left"] = {i.instrument_id: _s(share.quantize(Decimal("0.01"), "ROUND_DOWN")) for i in members}  # fmt: skip
        for instrument_id, order_id in stock.pop("orders", {}).items():
            leg = self.legs.get(order_id)
            if leg is not None and leg.units > 0:
                stock["left"][instrument_id] = _s(_d(stock["left"][instrument_id]) - leg.value)
            else:
                tries = stock.setdefault("tries", {})
                tries[instrument_id] = tries.get(instrument_id, 0) + 1
        _count(stock, "looks")
        open_still = False
        for instrument in members:
            name = instrument.instrument_id
            left, quote = _d(stock["left"][name]), self.quotes.get(name)
            if stock.get("tries", {}).get(name, 0) >= _STOCK_TRIES:
                continue
            if quote is None or not gaps.usable(quote) or quote.ask_size is None:
                open_still = True
                continue
            assert quote.ask is not None
            whole = _units(
                CONTEXT.divide(left, gaps.limit(instrument, "BUY", quote.ask)), instrument
            )
            if not _large_enough(whole, quote.ask, instrument):
                continue
            open_still = True
            quantity = _units(min(whole, quote.ask_size), instrument)
            if _large_enough(quantity, quote.ask, instrument):
                self.wants.requests.append(OrderRequest(name, "BUY", "LIMIT", quantity=quantity, price=gaps.limit(instrument, "BUY", quote.ask), reason="Holdings to sell from on this exchange"))  # fmt: skip
        if not open_still or stock["looks"] >= _STOCK_LOOKS:
            stock["done"] = True
            self.wants.requests = [r for r in self.wants.requests if r.side == "SELL"]
            return False
        return True

    # -- the gaps ------------------------------------------------------------------------

    def asked_pct(self) -> Decimal:
        routes = sum(len(g) * (len(g) - 1) for g in self.groups)
        learned = gaps.extra_pct([
            _d(short["pct"]) for short in self.state.get("shortfalls", [])
            if self.now - datetime.fromisoformat(short["at"]) <= _LEARNS_FOR
        ])  # fmt: skip
        return self.params.min_net_pct + gaps.crowd_pct(routes) + learned

    def compare(self) -> list[tuple[str, Look]]:
        """Every way round between every two listings, the one that leaves the most first."""
        most = self.capital * self.params.trade_pct / _HUNDRED
        wanted = self.asked_pct()
        cash = self.book.available_cash()
        found = [
            (
                group[0].instrument_id,
                gaps.look_at(
                    buy, sell, self.quotes, cash=cash, most=most, wanted_pct=wanted,
                    sellable=self.book.sellable(sell.instrument_id),
                ),
            )
            for group in self.groups
            for buy, sell in gaps.every_way(group)
        ]  # fmt: skip
        none = Decimal("-Infinity")
        return sorted(found, key=lambda f: f[1].net_pct if f[1].net_pct is not None else none, reverse=True)  # fmt: skip

    def trade(self, found: list[tuple[str, Look]], *, busy: str | None) -> list[Look]:
        """Choose the gaps to act on, count what is seen, and say why the others are left."""
        before = self.state.get("paying") or {}
        in_a_row = before.get("at") is not None and self.now - datetime.fromisoformat(before["at"]) <= _AGAIN_WITHIN  # fmt: skip
        known: list[str] = before.get("ways", []) if in_a_row else []
        paying = [f"{look.buy}>{look.sell}" for _, look in found if look.pays]
        _count(self.state, "seen", len([w for w in paying if w not in known]))
        _count(self.state, "gone", len([w for w in before.get("ways", []) if w not in paying]))
        taken: list[str] = []
        cash = self.book.available_cash()
        most = self.capital * self.params.trade_pct / _HUNDRED
        trades = self.state["trades"]
        told: list[Look] = []
        for name, look in found:
            way = f"{look.buy}>{look.sell}"
            why = look.why
            if look.pays:
                rest = self.state.get("resting", {}).get(name)
                if busy is not None:
                    why = busy
                elif not look.act:
                    pass
                elif rest is not None and self.now < datetime.fromisoformat(rest["until"]):
                    why = "Left alone for a while, because the last sale did not fill in full."
                elif name in trades:
                    why = "An earlier trade in it is not finished."
                elif way not in known:
                    why = "Seen for the first time. It has to be there at the next look too."
                else:
                    again = gaps.look_at(
                        self.by_id[look.buy], self.by_id[look.sell], self.quotes, cash=cash,
                        sellable=self.book.sellable(look.sell), most=most, wanted_pct=self.asked_pct(),
                    )  # fmt: skip
                    if again.act:
                        look = again
                        why = "Bought on the cheaper exchange and sold on the dearer one."
                        cash -= self._send(name, look)
                        taken.append(way)
                    else:
                        why = again.why
                if way not in known and way not in taken and busy is None and not look.act:
                    self.wants.notes.append(f"A gap that would pay was left. {why}")
            told.append(Look(look.buy, look.sell, look.ask, look.bid, look.quantity, look.gap_pct, look.costs_pct, look.net, look.net_pct, look.pays, look.act, why))  # fmt: skip
        ways = [w for w in paying if w not in taken]
        self.state["paying"] = {"at": self.now.isoformat(), "ways": ways}
        return told

    def _send(self, name: str, look: Look) -> Decimal:
        assert look.ask is not None and look.bid is not None and look.net_pct is not None
        said = f"{format_decimal(look.net_pct)}% expected after every cost"
        self.wants.requests += [
            OrderRequest(look.buy, "BUY", "LIMIT", quantity=look.quantity, price=gaps.limit(self.by_id[look.buy], "BUY", look.ask), reason=f"Price gap, cheaper here: {said}"),
            OrderRequest(look.sell, "SELL", "LIMIT", quantity=look.quantity, price=gaps.limit(self.by_id[look.sell], "SELL", look.bid), reason=f"Price gap, dearer here: {said}"),
        ]  # fmt: skip
        self.wants.pairs.append((look.buy, look.sell))
        self.state["trades"][name] = {
            "buy": look.buy, "sell": look.sell, "orders": [], "ask": _s(look.ask),
            "expected": _s(look.net_pct),
        }  # fmt: skip
        return look.quantity * look.ask * Decimal("1.01")

    def remember(self, told: list[Look]) -> None:
        self.state["asked"] = _s(self.asked_pct())
        self.state["at"] = self.now.isoformat()
        self.state["routes"] = [
            {
                "buy_instrument_id": look.buy, "sell_instrument_id": look.sell,
                **{n: None if v is None else _s(v) for n, v in (("gap_pct", look.gap_pct), ("costs_pct", look.costs_pct), ("net_pct", look.net_pct))},
                "pays": look.pays, "reason": look.why,
            }
            for look in told
        ]  # fmt: skip


def decide(
    state: dict[str, Any], book: Book, spec: StrategySpec, capital: Decimal,
    instruments: Sequence[models.Instrument], quotes: dict[str, models.Quote],
    legs: dict[str, Leg], now: datetime, *, may_buy: bool,
) -> Decided:  # fmt: skip
    """One look. Changes ``state``, sends nothing."""
    look = _Look(state, book, spec, capital, instruments, quotes, legs, now)
    _count(state, "looks")
    look.settle()
    if look.stop():
        look.remember([way for _, way in look.compare()])
        return look.wants
    busy = None if may_buy else "The bot may not buy now."
    if state.get("stop_note"):
        busy = "The stop cannot be checked now, so the bot buys nothing new."
    elif may_buy and look.stock():
        busy = "The bot is still buying its first holdings."
    look.remember(look.trade(look.compare(), busy=busy))
    return look.wants


def attach(state: dict[str, Any], plan: dict[str, Any], decided: Decided) -> None:
    """Tie the planned orders to what they are for: every order only trades at once, a sale
    waits for its purchase, and the state knows whose fills to look up next time."""
    orders: list[dict[str, Any]] = plan["orders"]
    by_leg = {(o["instrument_id"], o["side"]): o for o in orders}
    for planned in orders:
        planned["time_in_force"] = "IOC"
    trades: dict[str, Any] = state.get("trades", {})
    used: set[str] = set()
    for buy, sell in decided.pairs:
        first, second = by_leg.get((buy, "BUY")), by_leg.get((sell, "SELL"))
        name = next(n for n, t in trades.items() if t["buy"] == buy and not t["orders"])
        if first is None or second is None:
            # One of the two could not be sized, so neither goes.
            plan["orders"] = [o for o in plan["orders"] if o is not first and o is not second]
            del trades[name]
            continue
        second["after"] = first["client_order_id"]
        trades[name]["orders"] = [first["client_order_id"], second["client_order_id"]]
        used |= {first["client_order_id"], second["client_order_id"]}
    for trade in trades.values():
        rest = by_leg.get((trade.pop("asked", None), "SELL"))
        if rest is not None and rest["client_order_id"] not in used:
            trade["orders"].append(rest["client_order_id"])
    stock = state.get("stock", {})
    if not stock.get("done") and not state.get("stopping"):
        stock["orders"] = {
            o["instrument_id"]: o["client_order_id"]
            for o in plan["orders"]
            if o["side"] == "BUY" and o["client_order_id"] not in used
        }


def report(state: dict[str, Any], currency: str) -> dict[str, Any]:
    """The figures for the person."""
    return {
        "looks": state.get("looks", 0),
        "gaps_seen": state.get("seen", 0),
        "gaps_gone": state.get("gone", 0),
        "trades": state.get("bought", 0),
        "failed_sales": state.get("failed", 0),
        "result_after_real_costs": {
            "amount": _d(state.get("result", "0")).quantize(Decimal("0.01")),
            "currency": currency,
        },
        "asked_pct": state.get("asked", "0"),
        "routes": [{**way, "simulated": True} for way in state.get("routes", [])],
        "as_of": state.get("at"),
        "stop_note": state.get("stop_note"),
        "statement": STATEMENT,
        "simulated": True,
    }
