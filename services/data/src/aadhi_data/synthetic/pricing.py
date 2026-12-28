"""What a simulated future or option is worth, given the price of what it is written on.

The simulated exchange has no separate order book for its futures and options. Their prices
are worked out from the generated price of the underlying, so the same request gives the
same answer on any machine, as for every other generated price.

- A future is the underlying plus the interest to expiry: ``S * exp(r * t)``.
- An option is valued by the Black-Scholes formula for an option exercised only at expiry.
  A put follows from the call (put-call parity), so the two never disagree.
- At expiry a future is worth the underlying and an option what exercising it would pay.
- The Greeks of an option are the derivatives of that same formula, so they describe the
  prices served here exactly and say nothing more than the formula does.

What is assumed, and so what cannot be learned here:

- The interest rate is one fixed number, ``RATE``. It is a placeholder, not a market rate.
- The volatility in the formula is one number per underlying: the long-run volatility the
  generator itself uses. It is the same for every strike and every month and never moves,
  so a strategy that trades changes in volatility cannot be tested on these prices.
- The underlying pays no dividend. A contract on an underlying with a recorded dividend,
  split or bonus issue is not priced at all.

All arithmetic is ``Decimal`` under one fixed context. The normal distribution is the
five-term formula 26.2.17 of Abramowitz and Stegun, whose error is below 7.5e-8, far inside
one tick of any contract.

These prices are made up. They say nothing about any real market.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import Final

from aadhi_contracts import models

__all__ = [
    "PRICING_VERSION",
    "RATE",
    "Greeks",
    "annual_volatility",
    "call_value",
    "future_value",
    "greeks",
    "put_value",
    "value",
    "years",
]

PRICING_VERSION: Final = 1
"""Raise it whenever a change would alter a derived price."""

RATE: Final = Decimal("0.065")
"""Yearly interest, continuously compounded. ASSUMED: a placeholder for the simulation."""

_CTX: Final = Context(prec=28, rounding=ROUND_HALF_EVEN)
_YEAR_SECONDS: Final = Decimal(365 * 86400)
_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_INV_SQRT_2PI: Final = Decimal("0.3989422804014326779399460599")
_P: Final = Decimal("0.2316419")
_B: Final = (
    Decimal("0.319381530"),
    Decimal("-0.356563782"),
    Decimal("1.781477937"),
    Decimal("-1.821255978"),
    Decimal("1.330274429"),
)
_FAR: Final = Decimal(12)  # beyond this the distribution is 0 or 1 to every digit kept

# The generator scales an instrument's daily volatility by the week's regime. Over the
# regime wheel the mean of the squared scale is 1.305, and the simulated exchange trades on
# 261 weekdays a year, so a year's variance is 261 * 1.305 daily variances.
_VARIANCE_DAYS: Final = Decimal("340.605")


def years(seconds: float | Decimal) -> Decimal:
    """Time to expiry in years of 365 days. Never negative."""
    return max(_ZERO, _CTX.divide(Decimal(int(seconds)), _YEAR_SECONDS))


def annual_volatility(daily_volatility: Decimal) -> Decimal:
    """The long-run yearly volatility of an underlying the generator moves by
    ``daily_volatility`` a day."""
    return _CTX.multiply(daily_volatility, _CTX.sqrt(_VARIANCE_DAYS))


def _exp(x: Decimal) -> Decimal:
    return _CTX.exp(x)


def _normal(x: Decimal) -> Decimal:
    """The standard normal distribution function."""
    if x >= _FAR:
        return _ONE
    if x <= -_FAR:
        return _ZERO
    a = abs(x)
    k = _CTX.divide(_ONE, _ONE + _P * a)
    series = _ZERO
    for coefficient in reversed(_B):
        series = _CTX.multiply(series + coefficient, k)
    density = _CTX.multiply(_INV_SQRT_2PI, _exp(-a * a / 2))
    upper = _CTX.multiply(density, series)  # the tail above |x|
    return _ONE - upper if x >= 0 else upper


def future_value(spot: Decimal, t: Decimal) -> Decimal:
    """Fair value of a future on ``spot`` with ``t`` years to expiry."""
    if spot <= 0:
        raise ValueError("the underlying needs a positive price")
    return _CTX.multiply(spot, _exp(RATE * t)) if t > 0 else spot


def call_value(spot: Decimal, strike: Decimal, volatility: Decimal, t: Decimal) -> Decimal:
    """Value of a call exercised only at expiry. Never below what parity guarantees."""
    if spot <= 0 or strike <= 0 or volatility <= 0:
        raise ValueError("price, strike and volatility must be positive")
    if t <= 0:
        return max(spot - strike, _ZERO)
    discounted = _CTX.multiply(strike, _exp(-RATE * t))
    deviation = _CTX.multiply(volatility, _CTX.sqrt(t))
    d1 = _CTX.divide(
        _CTX.ln(_CTX.divide(spot, strike)) + (RATE + volatility * volatility / 2) * t, deviation
    )
    d2 = d1 - deviation
    raw = _CTX.multiply(spot, _normal(d1)) - _CTX.multiply(discounted, _normal(d2))
    return min(spot, max(raw, spot - discounted, _ZERO))


def put_value(spot: Decimal, strike: Decimal, volatility: Decimal, t: Decimal) -> Decimal:
    """Value of a put exercised only at expiry, from the call by put-call parity."""
    if t <= 0:
        if spot <= 0 or strike <= 0:
            raise ValueError("price and strike must be positive")
        return max(strike - spot, _ZERO)
    discounted = _CTX.multiply(strike, _exp(-RATE * t))
    return max(call_value(spot, strike, volatility, t) - spot + discounted, _ZERO)


def value(instrument: models.Instrument, spot: Decimal, volatility: Decimal, t: Decimal) -> Decimal:
    """Unrounded value of one unit of a simulated future or option."""
    if instrument.asset_class is models.AssetClass.FUTURE:
        return future_value(spot, t)
    if instrument.asset_class is models.AssetClass.OPTION and instrument.strike is not None:
        if instrument.option_type is models.OptionType.CALL:
            return call_value(spot, instrument.strike, volatility, t)
        if instrument.option_type is models.OptionType.PUT:
            return put_value(spot, instrument.strike, volatility, t)
    raise ValueError(f"{instrument.venue}:{instrument.symbol} is not a future or an option")


def rises_with_underlying(instrument: models.Instrument) -> bool:
    """False for a put, whose value falls as the underlying rises."""
    return instrument.option_type is not models.OptionType.PUT


@dataclass(frozen=True, slots=True)
class Greeks:
    """How the value of one unit of an option changes, by the formula its price comes from."""

    delta: Decimal
    """Change in value for a rise of 1 in the underlying's price."""
    gamma: Decimal
    """Change in delta for a rise of 1 in the underlying's price."""
    theta: Decimal
    """Change in value over one calendar day with everything else unchanged. Usually negative."""
    vega: Decimal
    """Change in value for a rise of one percentage point in volatility."""


_GREEK_PLACES: Final = Decimal("0.000001")
_DAYS: Final = Decimal(365)


def greeks(
    instrument: models.Instrument, spot: Decimal, volatility: Decimal, t: Decimal
) -> Greeks | None:
    """The Greeks of a simulated option, to six places. None for anything that is not an
    option and at expiry, where the value has a kink and the derivatives say nothing."""
    if instrument.asset_class is not models.AssetClass.OPTION or instrument.strike is None:
        return None
    if instrument.option_type is None or t <= 0:
        return None
    strike = instrument.strike
    if spot <= 0 or strike <= 0 or volatility <= 0:
        raise ValueError("price, strike and volatility must be positive")
    root = _CTX.sqrt(t)
    deviation = _CTX.multiply(volatility, root)
    d1 = _CTX.divide(
        _CTX.ln(_CTX.divide(spot, strike)) + (RATE + volatility * volatility / 2) * t, deviation
    )
    d2 = d1 - deviation
    density = _CTX.multiply(_INV_SQRT_2PI, _exp(-d1 * d1 / 2))
    discounted = _CTX.multiply(strike, _exp(-RATE * t))
    call = instrument.option_type is models.OptionType.CALL
    delta = _normal(d1) if call else _normal(d1) - _ONE
    gamma = _CTX.divide(density, _CTX.multiply(spot, deviation))
    decay = -_CTX.divide(_CTX.multiply(_CTX.multiply(spot, density), volatility), 2 * root)
    carry = _CTX.multiply(RATE, discounted)
    yearly = decay - carry * _normal(d2) if call else decay + carry * _normal(-d2)
    vega = _CTX.multiply(_CTX.multiply(spot, density), root) / 100

    def six(x: Decimal) -> Decimal:
        return x.quantize(_GREEK_PLACES, rounding=ROUND_HALF_EVEN)

    return Greeks(six(delta), six(gamma), six(_CTX.divide(yearly, _DAYS)), six(vega))
