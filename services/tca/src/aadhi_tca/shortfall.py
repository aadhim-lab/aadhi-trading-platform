"""Implementation shortfall (Version 3.0 section 28.2), as exact arithmetic.

Sign convention: **a positive cost is adverse** relative to the benchmark, for buys and for
sells. With ``s`` = +1 for a buy and -1 for a sell, intended quantity ``Q``, executed
quantity ``q``, fill VWAP ``P``, reference price ``B``, the price ``H`` at the end of the
approved horizon for whatever was not filled, and contract multiplier ``m``::

    arrival slippage   = s * q * (P - B) * m          filled part only
    opportunity cost   = s * (Q - q) * (H - B) * m    unfilled part only
    shortfall          = arrival slippage + opportunity cost + explicit costs
    shortfall in bps   = shortfall / (Q * B * m) * 10,000

All in the quote currency. Nothing is filled in: without ``B`` there is no slippage and no
shortfall; without ``H`` an order that was not completely filled has no opportunity cost
and therefore no shortfall. Each missing figure is named with its reason. A favourable
outcome is a negative number and is reported as such. Spread is not a separate component
here: it is already inside ``P - B`` and adding it again would count it twice.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from aadhi_sdk.money import Rounding, divide

__all__ = ["BPS_PLACES", "Shortfall", "exact", "implementation_shortfall", "vwap"]

BPS_PLACES: Final = 4
VWAP_PLACES: Final = 12
_ZERO: Final = Decimal(0)
_TEN_THOUSAND: Final = Decimal(10000)


@contextmanager
def exact() -> Iterator[None]:
    """Arithmetic inside this block is exact or it fails. Rounding is only ever explicit."""
    with decimal.localcontext() as context:
        context.prec = 60
        context.traps[decimal.Inexact] = True
        context.traps[decimal.FloatOperation] = True
        yield


@dataclass(frozen=True, slots=True)
class Shortfall:
    coverage: str  # FULL_SHORTFALL, FILL_ONLY or INSUFFICIENT_DATA
    arrival_slippage: Decimal | None
    opportunity_cost: Decimal | None
    total: Decimal | None
    bps: Decimal | None
    absences: tuple[tuple[str, str], ...]
    """(field, reason) for every figure that could not be calculated."""


def vwap(fills: list[tuple[Decimal, Decimal]]) -> Decimal | None:
    """Volume-weighted average price of (quantity, price) fills; None when nothing filled.
    Rounded half-even to 12 places only if the division does not terminate sooner."""
    with exact():
        quantity = sum((q for q, _ in fills), _ZERO)
        if quantity == 0:
            return None
        value = sum((q * p for q, p in fills), _ZERO)
    return divide(value, quantity, VWAP_PLACES, Rounding.HALF_EVEN).normalize() + _ZERO


def implementation_shortfall(
    *,
    side: str,
    intended: Decimal | None,
    executed: Decimal,
    fill_value: Decimal,
    reference: Decimal | None,
    horizon: Decimal | None,
    multiplier: Decimal,
    explicit_costs: Decimal | None,
) -> Shortfall:
    """``fill_value`` is the sum of quantity times price over the fills (so ``q * P`` exactly,
    with no rounding of the average price in between)."""
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    if executed < 0 or (intended is not None and (intended <= 0 or executed > intended)):
        raise ValueError("executed quantity must be between zero and the intended quantity")
    s = 1 if side == "BUY" else -1
    absences: list[tuple[str, str]] = []
    if intended is None:
        # A record of fills with no order behind it: there is nothing to fall short of.
        absences += [
            ("arrival_slippage", "NOT_PROVIDED"), ("opportunity_cost", "NOT_PROVIDED"),
            ("implementation_shortfall", "NOT_PROVIDED"), ("reference_price", "NOT_PROVIDED"),
        ]  # fmt: skip
        return Shortfall("FILL_ONLY", None, None, None, None, tuple(absences))
    if reference is None or reference <= 0:
        absences += [
            ("reference_price", "NOT_YET_AVAILABLE"), ("arrival_slippage", "NOT_YET_AVAILABLE"),
            ("opportunity_cost", "NOT_YET_AVAILABLE"), ("implementation_shortfall", "NOT_YET_AVAILABLE"),
        ]  # fmt: skip
        return Shortfall("INSUFFICIENT_DATA", None, None, None, None, tuple(absences))
    with exact():
        slippage = s * (fill_value - executed * reference) * multiplier
        unfilled = intended - executed
        opportunity: Decimal | None
        if unfilled == 0:
            opportunity = _ZERO
        elif horizon is None or horizon <= 0:
            opportunity = None
        else:
            opportunity = s * unfilled * (horizon - reference) * multiplier
        if opportunity is None:
            absences += [
                ("horizon_price", "NOT_YET_AVAILABLE"), ("opportunity_cost", "NOT_YET_AVAILABLE"),
                ("implementation_shortfall", "NOT_YET_AVAILABLE"),
            ]  # fmt: skip
            return Shortfall("INSUFFICIENT_DATA", slippage, None, None, None, tuple(absences))
        if explicit_costs is None:
            absences.append(("implementation_shortfall", "NOT_YET_AVAILABLE"))
            return Shortfall(
                "INSUFFICIENT_DATA", slippage, opportunity, None, None, tuple(absences)
            )
        total = slippage + opportunity + explicit_costs
        paper_value = intended * reference * multiplier
    bps = divide(total * _TEN_THOUSAND, paper_value, BPS_PLACES, Rounding.HALF_EVEN)
    return Shortfall("FULL_SHORTFALL", slippage, opportunity, total, bps, ())
