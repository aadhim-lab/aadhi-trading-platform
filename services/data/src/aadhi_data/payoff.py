"""What one bought lot of a future or option comes to at its end (V3-29.03).

This is arithmetic on the terms of the contract and the price asked now, nothing more: it
holds whatever moves the price until then, needs no formula for the value of an option, and
says nothing about how likely any end price is. Only a purchase is worked out. The most it
can lose is what was paid; a sale has no such figure of its own.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk import contract_prices as pricing

__all__ = ["payoff"]

_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_STEPS: Final = tuple(Decimal(x) for x in ("-1", "-0.5", "-0.25", "0", "0.25", "0.5", "1"))
_YEARLY_REACH: Final = Decimal("0.4")
"""How far from the price now the outermost end prices lie with a year left. ASSUMED: it only
makes the table fit the time left, and says nothing about where the market will go."""
_LEAST_REACH: Final = Decimal("0.02")
_KINDS: Final = (models.AssetClass.FUTURE, models.AssetClass.OPTION)


def _worth(contract: models.Instrument, end: Decimal) -> Decimal:
    """What one unit pays at expiry: the same rule the final settlement price comes from.
    With no time left the volatility plays no part; the formula only wants one above zero."""
    return pricing.value(contract, end, _ONE, _ZERO)


def _reach(left: Decimal) -> Decimal:
    """The outermost end prices as a share of the price now, in whole percent."""
    share = (_YEARLY_REACH * left.sqrt()).quantize(Decimal("0.01"), ROUND_CEILING)
    return max(share, _LEAST_REACH)


def payoff(
    contract: models.Instrument, quote: models.Quote, underlying: models.Quote | None, now: datetime
) -> models.ContractPayoff:
    """The purchase of one lot at the price asked in ``quote``. Without a current price
    of it and of what it is written on, or for anything that is not an open cash-settled contract, no figure is given."""
    currency = contract.quote_currency
    answer = models.ContractPayoff(
        instrument_id=contract.instrument_id, currency=currency, points=[],
        data_source=contract.data_source,
        simulated=contract.data_source is models.DataSource.SYNTHETIC,
    )  # fmt: skip
    strike = contract.strike
    if (
        contract.asset_class not in _KINDS
        or contract.settlement_type is not models.SettlementType.CASH
        or contract.status.value != "ACTIVE"
        or contract.expiry is None
        or contract.expiry <= now
        or quote.ask is None
        or quote.stale
        or underlying is None
        or underlying.last is None
        or underlying.stale
        or (contract.asset_class is models.AssetClass.OPTION and None in (strike, contract.option_type))
    ):  # fmt: skip
        return answer
    price = quote.ask
    units = contract.lot_size * (contract.contract_multiplier or 1)
    if strike is None:
        even = price
    elif contract.option_type is models.OptionType.CALL:
        even = strike + price
    else:
        even = strike - price

    def money(amount: Decimal) -> models.Money:
        return models.Money(amount=amount, currency=currency)

    tick = contract.tick_size

    def written(end: Decimal) -> Decimal:
        """The same price with the places of the tick, so that all of them read alike."""
        in_ticks = end.quantize(tick)
        return in_ticks if in_ticks == end else end

    even, spot = written(even), written(underlying.last)
    reach = _reach(pricing.years((contract.expiry - now).total_seconds()))
    ends = {
        (spot * (1 + reach * x) / tick).to_integral_value(ROUND_HALF_EVEN) * tick for x in _STEPS
    }
    ends = {written(end) for end in ends | {spot, even, strike or spot} if end > 0}
    return answer.model_copy(
        update={
            "units": units,
            "price": price,
            "price_as_of": quote.as_of,
            "underlying_price": spot,
            "largest_loss": money(price * units),
            "break_even": even if even > 0 else None,
            "points": [
                models.PayoffPoint(
                    underlying_price=end,
                    change_pct=((end - spot) / spot * 100).quantize(
                        Decimal("0.1"), ROUND_HALF_EVEN
                    ),
                    worth=money(_worth(contract, end) * units),
                    result=money((_worth(contract, end) - price) * units),
                )
                for end in sorted(ends)
            ],
        }
    )
