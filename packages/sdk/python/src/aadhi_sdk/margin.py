"""Margin and largest possible loss for simulated futures and options.

One table, versioned like the charges in ``aadhi_sdk.fees``. The risk service works these
figures out before an order is released, and a person is shown them before placing it. The
simulated exchange is fictional and has no margin rules of its own, so the rate is an
assumed placeholder. It is not the margin of any real exchange, broker or account.

Everything is an exact decimal. A requirement is rounded up to the currency's smallest
unit, so rounding never asks for less than the rule does.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

__all__ = [
    "MARGIN_TABLES",
    "SIM_MARGIN",
    "MarginTable",
    "Requirement",
]

D = Decimal
_ZERO: Final = D(0)


@dataclass(frozen=True, slots=True)
class Requirement:
    """What one position must have behind it, and the most it can lose."""

    margin: Decimal
    """Cash that must stay free while the position is open. Zero for a bought option, which
    is paid for in full."""
    largest_loss: Decimal
    """The most the position can lose, charges aside. Never less than ``margin``."""
    version: str
    basis: str


@dataclass(frozen=True, slots=True)
class MarginTable:
    """Margin rules of one exchange. ``value`` is always quantity x price x contract
    multiplier, in the table's currency."""

    version: str
    basis: str
    description: str
    currency: str
    future_rate: Decimal
    """Fraction of a bought future's contract value that must stay free as cash."""

    def _up(self, amount: Decimal) -> Decimal:
        step = D(1).scaleb(-currency_exponent(self.currency))
        return quantize_to_step(amount, step, Rounding.CEILING)

    def _made(self, margin: Decimal, largest_loss: Decimal) -> Requirement:
        return Requirement(self._up(margin), self._up(largest_loss), self.version, self.basis)

    def bought_future(self, value: Decimal) -> Requirement:
        """A bought future. Margin is a fraction of the contract value. The largest loss is
        the whole contract value: the price falling to zero."""
        if value < 0:
            raise ValueError("a contract value is never negative")
        return self._made(value * self.future_rate, value)

    def bought_option(self, premium: Decimal) -> Requirement:
        """A bought option. It is paid for in full, so it needs no margin, and the premium
        is all it can lose."""
        if premium < 0:
            raise ValueError("a premium is never negative")
        return self._made(_ZERO, premium)

    def options_of_one_expiry(
        self, option_type: str, units_by_strike: Mapping[Decimal, Decimal]
    ) -> Requirement:
        """Options of one kind, underlying and expiry held together: units (quantity x
        contract multiplier) per strike, bought above zero and sold below.

        The figure is the most the group can owe at expiry at any price of the underlying,
        less what its bought options pay at that same price. Premiums paid or received are
        left out: a premium paid was a cost of its own, and one received is not taken off,
        so the figure errs on the high side. The whole of it is held as margin.

        More units sold than bought is refused here: a call sold without cover has no
        largest loss."""
        if option_type not in ("CALL", "PUT"):
            raise ValueError("an option is a CALL or a PUT")
        if any(strike <= 0 for strike in units_by_strike):
            raise ValueError("strikes must be positive")
        if sum(units_by_strike.values(), _ZERO) < 0:
            raise ValueError("more options sold than bought: the loss has no limit")

        def owed(price: Decimal) -> Decimal:
            total = _ZERO
            for strike, units in units_by_strike.items():
                pays = price - strike if option_type == "CALL" else strike - price
                total -= max(pays, _ZERO) * units
            return total

        # What is owed changes direction only at a strike. Above the highest strike a call
        # group no longer owes more, because no more is sold than bought. A put group is at
        # its other end when the underlying is worth nothing.
        loss = max((owed(price) for price in (_ZERO, *units_by_strike)), default=_ZERO)
        loss = max(loss, _ZERO)
        return self._made(loss, loss)


SIM_MARGIN: Final = MarginTable(
    version="sim-margin@2026-12-28",
    basis="ASSUMED",
    description=(
        "Margin on the simulated exchange's futures and options. The simulated exchange is "
        "fictional and has no margin rules of its own. The rate for a future is an assumed "
        "placeholder of the size exchanges commonly ask for an index future. It is not the "
        "margin of any real exchange, broker or account. An option may be sold only against "
        "a bought option that limits its loss, and that largest loss is held in full."
    ),
    currency="INR",
    future_rate=D("0.12"),
)

MARGIN_TABLES: Final = {SIM_MARGIN.version: SIM_MARGIN}
"""Every margin table version ever used. A version is never changed or removed."""
