"""Price gaps between two listings of the same thing (ADR 0094).

Pure rules on quotes: which listings are the same thing, what a gap is worth after every
cost, and what earlier trades teach. The bot runtime of the order manager asks them and
places the orders. Nothing here reads a service, a clock or a file.

Every cost is that of the real market: the published charges of an Indian broker for shares
and of an Indian exchange for coins, tax deducted at source included. The simulated venue
charges less. A bot that decided on the venue's own charges would trade gaps that lose money
anywhere else.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from itertools import permutations
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.money import Rounding, quantize_to_step

from aadhi_research.backtest.costs import COST_MODELS, CostModel
from aadhi_research.strategy.indicators import CONTEXT

__all__ = [
    "IMPLAUSIBLE_PCT", "QUOTES_APART", "Look", "cost_model_for", "crowd_pct", "every_way",
    "extra_pct", "groups", "limit", "look_at", "real_fees", "rest_after", "usable",
]  # fmt: skip

A = models.AssetClass
_ZERO: Final = Decimal(0)
_HUNDRED: Final = Decimal(100)
_PCT: Final = Decimal("0.0001")

TRADED: Final = frozenset({A.EQUITY, A.ETF, A.CRYPTO_SPOT})
QUOTES_APART: Final = timedelta(seconds=5)
"""Two quotes further apart in time than this do not show a gap: the price may have moved."""
IMPLAUSIBLE_PCT: Final = Decimal(10)
"""A gap wider than this is taken for wrong data, such as a split one source does not show."""
LEARN_FROM: Final = 20
CROWD_STEP: Final = Decimal("0.05")
_REST_FIRST: Final = timedelta(minutes=10)
_REST_LONGEST: Final = timedelta(days=1)


def _thing(instrument: models.Instrument) -> tuple[object, ...] | None:
    """What an instrument is, apart from where it is listed. None when that is not known."""
    if instrument.asset_class not in TRADED or instrument.status.value != "ACTIVE":
        return None
    simulated = instrument.data_source is models.DataSource.SYNTHETIC
    if instrument.asset_class is A.CRYPTO_SPOT:
        name = instrument.base_currency
    elif simulated:
        name = instrument.symbol  # made-up shares have no ISIN; their symbol is given once
    else:
        name = instrument.isin  # a symbol can be reused, an ISIN cannot
    if not name:
        return None
    # A generated price and a real one never make a gap: one of them is made up.
    return (
        name, instrument.asset_class, instrument.quote_currency, simulated,
        instrument.contract_multiplier or Decimal(1),
    )  # fmt: skip


def groups(instruments: Sequence[models.Instrument]) -> list[list[models.Instrument]]:
    """The listings that are the same thing on different exchanges, two or more each."""
    found: dict[tuple[object, ...], dict[str, models.Instrument]] = {}
    for instrument in instruments:
        thing = _thing(instrument)
        if thing is not None:
            found.setdefault(thing, {}).setdefault(instrument.venue, instrument)
    return [list(venues.values()) for venues in found.values() if len(venues) > 1]


def cost_model_for(instrument: models.Instrument) -> CostModel | None:
    """The charges of the real market the instrument stands for. Only where there is no such
    list, and only for a generated price, the general cautious one."""
    models_for = [
        m for m in COST_MODELS.values() if m.accepts(instrument.asset_class, instrument.quote_currency)
    ]  # fmt: skip
    own = [m for m in models_for if m.currency == instrument.quote_currency]
    if own:
        return own[0]
    if instrument.data_source is models.DataSource.SYNTHETIC and models_for:
        return models_for[0]
    return None


def real_fees(instrument: models.Instrument, side: str, value: Decimal) -> Decimal:
    """Fees and taxes of one order of this value in the real market, spread left out."""
    model = cost_model_for(instrument)
    if model is None:
        raise ValueError(f"no charges are known for {instrument.symbol} on {instrument.venue}")
    return sum(model.explicit(side, value, instrument.quote_currency).values(), _ZERO)


def limit(instrument: models.Instrument, side: str, price: Decimal) -> Decimal:
    """The worst price an order may trade at: the quote and the allowance for a moving price,
    which is counted as a cost already. Prices move between the look and the order."""
    model = cost_model_for(instrument)
    allowance = price * model.slippage_pct / _HUNDRED if model is not None else _ZERO
    return price + allowance if side == "BUY" else price - allowance


def usable(quote: models.Quote | None) -> bool:
    """Whether both sides of a quote may be acted on."""
    return (
        quote is not None and not quote.stale and not quote.disputed
        and quote.bid is not None and quote.ask is not None and 0 < quote.bid < quote.ask
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Look:
    """One way round between two listings, at one moment."""

    buy: str
    sell: str
    ask: Decimal | None = None
    bid: Decimal | None = None
    quantity: Decimal = _ZERO
    gap_pct: Decimal | None = None
    """Bid where it is dearer less ask where it is cheaper. Below zero most of the time."""
    costs_pct: Decimal | None = None
    net: Decimal | None = None
    net_pct: Decimal | None = None
    pays: bool = False
    """More than the least wanted is left after every cost."""
    act: bool = False
    """It pays, and the bot has the cash and the holdings for it."""
    why: str = ""


def _pct(part: Decimal, whole: Decimal) -> Decimal:
    return CONTEXT.divide(part * _HUNDRED, whole).quantize(_PCT)


def _smallest(instrument: models.Instrument, price: Decimal) -> Decimal:
    least = instrument.min_quantity if instrument.min_quantity is not None else instrument.lot_size
    if instrument.min_notional is not None:
        needed = CONTEXT.divide(instrument.min_notional.amount, price)
        least = max(least, needed)
    return least


def look_at(
    buy: models.Instrument,
    sell: models.Instrument,
    quotes: Mapping[str, models.Quote],
    *,
    cash: Decimal,
    sellable: Decimal,
    most: Decimal,
    wanted_pct: Decimal,
) -> Look:
    """What buying ``buy`` and selling as much ``sell`` would leave now.

    ``most`` is the money one purchase may use and ``wanted_pct`` what has to be left of it.
    """
    empty = Look(buy.instrument_id, sell.instrument_id)

    def no(why: str) -> Look:
        return Look(empty.buy, empty.sell, why=why)

    first, second = quotes.get(buy.instrument_id), quotes.get(sell.instrument_id)
    if first is None or second is None or not usable(first) or not usable(second):
        return no("One of the exchanges gives no current price.")
    if abs(first.as_of - second.as_of) > QUOTES_APART:
        return no("The two prices are not of the same moment.")
    ask, bid = first.ask, second.bid
    assert ask is not None and bid is not None
    here, there = cost_model_for(buy), cost_model_for(sell)
    if here is None or there is None:
        return no("The charges of one of the exchanges are not known.")
    gap = _pct(bid - ask, ask)
    if gap > IMPLAUSIBLE_PCT:
        return Look(empty.buy, empty.sell, ask, bid, gap_pct=gap, why="The gap is too wide to be real, so one of the prices is taken for wrong.")  # fmt: skip
    if first.ask_size is None or second.bid_size is None:
        return Look(empty.buy, empty.sell, ask, bid, gap_pct=gap, why="How much is on offer is not known.")  # fmt: skip
    step, other = max(buy.lot_size, sell.lot_size), min(buy.lot_size, sell.lot_size)
    if step % other:
        return no("The two exchanges trade in sizes that do not fit each other.")
    least = max(_smallest(buy, ask), _smallest(sell, bid))

    def units(limit: Decimal) -> Decimal:
        return quantize_to_step(max(limit, _ZERO), step, Rounding.DOWN)

    offered = units(
        min(first.ask_size, second.bid_size, CONTEXT.divide(most, limit(buy, "BUY", ask)))
    )
    if offered < least or offered <= 0:
        return Look(empty.buy, empty.sell, ask, bid, gap_pct=gap, why="Too little is on offer for one order.")  # fmt: skip

    def worth(quantity: Decimal) -> tuple[Decimal, Decimal, Decimal]:
        paid, received = quantity * ask, quantity * bid
        costs = real_fees(buy, "BUY", paid) + real_fees(sell, "SELL", received)
        costs += (paid * here.slippage_pct + received * there.slippage_pct) / _HUNDRED
        net = received - paid - costs
        return costs, net, _pct(net, paid)

    def told(quantity: Decimal, why: str, *, pays: bool = False, act: bool = False) -> Look:
        costs, net, net_pct = worth(quantity)
        return Look(
            empty.buy, empty.sell, ask, bid, quantity, gap, _pct(costs, quantity * ask), net,
            net_pct, pays, act, why,
        )  # fmt: skip

    if worth(offered)[2] < wanted_pct or worth(offered)[1] <= 0:
        if gap > 0 and worth(offered)[1] > 0:
            return told(offered, "Less would be left than the bot asks for.")
        return told(offered, "The costs take the gap." if gap > 0 else "There is no gap this way.")
    # A little more than the price is kept back for the charges of the purchase.
    affordable = CONTEXT.divide(cash, ask * Decimal("1.01"))
    fitting = units(min(offered, sellable, affordable))
    if fitting < least or fitting <= 0:
        short = "Nothing is left to sell on the dearer exchange." if sellable < least else "Too little cash is left."  # fmt: skip
        return told(offered, short, pays=True)
    if worth(fitting)[2] < wanted_pct or worth(fitting)[1] <= 0:
        # A flat charge weighs more on a small order.
        return told(fitting, "For the size the bot can trade, the costs take the gap.")
    return told(fitting, "Enough is left after every cost.", pays=True, act=True)


def every_way(group: Sequence[models.Instrument]) -> list[tuple[models.Instrument, models.Instrument]]:  # fmt: skip
    return list(permutations(group, 2))


def extra_pct(shortfalls: Sequence[Decimal]) -> Decimal:
    """What to ask for on top, because earlier trades brought less than was expected of them.
    It only ever asks for more: a run of good trades never lowers the bar."""
    recent = list(shortfalls)[-LEARN_FROM:]
    if not recent:
        return _ZERO
    mean = CONTEXT.divide(sum(recent, _ZERO), Decimal(len(recent)))
    return max(_ZERO, mean.quantize(_PCT))


def crowd_pct(routes: int) -> Decimal:
    """What to ask for on top, because many routes are compared and the best is taken. The
    widest of many gaps is also the one most likely to rest on a price that is wrong or
    already gone. A fixed, cautious step for each doubling of the routes, not a measurement."""
    if routes <= 2:  # one pair, both ways round
        return _ZERO
    return CROWD_STEP * ((routes - 1).bit_length() - 1)


def rest_after(failures: int) -> timedelta:
    """How long to leave a thing alone after its sale fell short: twice as long each time."""
    if failures < 1:
        return timedelta(0)
    return min(_REST_FIRST * 2 ** min(failures - 1, 10), _REST_LONGEST)
