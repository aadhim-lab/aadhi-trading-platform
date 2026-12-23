"""Exact money, price and quantity arithmetic.

Rules (ADR 0003):
- Amounts are ``decimal.Decimal``. A float is refused everywhere, including in arithmetic.
- An amount always has a currency. Amounts in different currencies never mix silently.
- Rounding is always explicit: the caller names the step and the rounding mode.
- On the wire an amount is a plain decimal string, never a JSON number.

The behaviour is pinned by ``packages/sdk/testdata/money_vectors.json``, which the
TypeScript and Dart implementations must also pass.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from aadhi_contracts.base import format_decimal, parse_decimal

__all__ = [
    "CURRENCY_EXPONENTS",
    "CurrencyMismatchError",
    "Money",
    "Rounding",
    "allocate",
    "currency_exponent",
    "divide",
    "notional",
    "quantize_to_step",
    "to_decimal",
    "to_wire",
]

# Wide enough that no realistic price x quantity product is ever rounded by the context.
_CONTEXT = decimal.Context(prec=60, rounding=decimal.ROUND_HALF_EVEN, traps=[
    decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow, decimal.FloatOperation,
])  # fmt: skip

# Minor-unit exponents. Crypto assets use the precision the platform records, not a venue's.
CURRENCY_EXPONENTS: dict[str, int] = {
    "INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "SGD": 2, "AED": 2, "JPY": 0,
    "USDT": 6, "USDC": 6, "BTC": 8, "ETH": 8, "SOL": 8, "XRP": 6, "BNB": 8,
    "MATIC": 8, "DOGE": 8, "ADA": 6,
}  # fmt: skip
_DEFAULT_CRYPTO_EXPONENT = 8


class Rounding(StrEnum):
    """Rounding modes shared by Python, TypeScript and Dart."""

    HALF_EVEN = "HALF_EVEN"
    HALF_UP = "HALF_UP"
    DOWN = "DOWN"  # towards zero
    UP = "UP"  # away from zero
    FLOOR = "FLOOR"  # towards negative infinity
    CEILING = "CEILING"  # towards positive infinity


_ROUNDING = {
    Rounding.HALF_EVEN: decimal.ROUND_HALF_EVEN,
    Rounding.HALF_UP: decimal.ROUND_HALF_UP,
    Rounding.DOWN: decimal.ROUND_DOWN,
    Rounding.UP: decimal.ROUND_UP,
    Rounding.FLOOR: decimal.ROUND_FLOOR,
    Rounding.CEILING: decimal.ROUND_CEILING,
}


class CurrencyMismatchError(ValueError):
    """Two amounts in different currencies were combined without a conversion."""


def to_decimal(value: Any) -> Decimal:
    """Read an exact decimal from a Decimal, int or plain decimal string. Floats are refused."""
    return parse_decimal(value)


def to_wire(value: Decimal) -> str:
    """Plain decimal string for JSON."""
    return format_decimal(value)


def currency_exponent(currency: str) -> int:
    """Number of decimal places of the currency's smallest unit."""
    return CURRENCY_EXPONENTS.get(currency, _DEFAULT_CRYPTO_EXPONENT)


def quantize_to_step(value: Any, step: Any, rounding: Rounding) -> Decimal:
    """Round ``value`` to a multiple of ``step`` (a tick size or lot size)."""
    amount, increment = to_decimal(value), to_decimal(step)
    if increment <= 0:
        raise ValueError("step must be positive")
    units = _CONTEXT.divide(amount, increment).quantize(
        Decimal(1), rounding=_ROUNDING[rounding], context=_CONTEXT
    )
    result = _CONTEXT.multiply(units, increment)
    exponent = increment.as_tuple().exponent
    if not isinstance(exponent, int):  # pragma: no cover - finite by construction
        raise ValueError("step must be finite")
    if exponent < 0:
        result = result.quantize(Decimal(1).scaleb(exponent), context=_CONTEXT)
    return abs(result) if result.is_zero() else result


def divide(numerator: Any, denominator: Any, places: int, rounding: Rounding) -> Decimal:
    """Exact division rounded to ``places`` decimal places with a named rounding mode."""
    if places < 0:
        raise ValueError("places must not be negative")
    quotient = _CONTEXT.divide(to_decimal(numerator), to_decimal(denominator))
    result = quotient.quantize(
        Decimal(1).scaleb(-places), rounding=_ROUNDING[rounding], context=_CONTEXT
    )
    return abs(result) if result.is_zero() else result


@dataclass(frozen=True, slots=True, order=False)
class Money:
    """An exact amount in one currency."""

    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "amount", to_decimal(self.amount))
        if not (
            isinstance(self.currency, str)
            and 3 <= len(self.currency) <= 10
            and self.currency.isascii()
            and self.currency.isalnum()
            and self.currency.isupper()
        ):
            raise ValueError(f"invalid currency code: {self.currency!r}")

    # construction -----------------------------------------------------------------
    @classmethod
    def of(cls, amount: Any, currency: str) -> Money:
        return cls(to_decimal(amount), currency)

    @classmethod
    def zero(cls, currency: str) -> Money:
        return cls(Decimal(0), currency)

    @classmethod
    def from_wire(cls, data: Any) -> Money:
        """Build from a contract ``Money`` model or its wire dict."""
        if isinstance(data, dict):
            return cls.of(data["amount"], data["currency"])
        return cls.of(data.amount, data.currency)

    def to_wire(self) -> dict[str, str]:
        return {"amount": to_wire(self.amount), "currency": self.currency}

    # arithmetic -------------------------------------------------------------------
    def _same(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise TypeError("Money can only be combined with Money")
        if other.currency != self.currency:
            raise CurrencyMismatchError(f"{self.currency} and {other.currency} cannot be combined")

    def __add__(self, other: Money) -> Money:
        self._same(other)
        return Money(_CONTEXT.add(self.amount, other.amount), self.currency)

    def __sub__(self, other: Money) -> Money:
        self._same(other)
        return Money(_CONTEXT.subtract(self.amount, other.amount), self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount if not self.amount.is_zero() else self.amount, self.currency)

    def __abs__(self) -> Money:
        return Money(abs(self.amount), self.currency)

    def times(self, factor: Any) -> Money:
        """Multiply by an exact factor (a quantity or a rate). Not rounded."""
        return Money(_CONTEXT.multiply(self.amount, to_decimal(factor)), self.currency)

    def round(self, rounding: Rounding, places: int | None = None) -> Money:
        """Round to the currency's smallest unit, or to ``places`` decimal places."""
        digits = currency_exponent(self.currency) if places is None else places
        step = Decimal(1).scaleb(-digits)
        return Money(quantize_to_step(self.amount, step, rounding), self.currency)

    # comparison -------------------------------------------------------------------
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return self.currency == other.currency and self.amount == other.amount

    def __hash__(self) -> int:
        return hash((self.amount.normalize(), self.currency))

    def __lt__(self, other: Money) -> bool:
        self._same(other)
        return self.amount < other.amount

    def __le__(self, other: Money) -> bool:
        self._same(other)
        return self.amount <= other.amount

    def __gt__(self, other: Money) -> bool:
        self._same(other)
        return self.amount > other.amount

    def __ge__(self, other: Money) -> bool:
        self._same(other)
        return self.amount >= other.amount

    @property
    def is_zero(self) -> bool:
        return self.amount.is_zero()

    @property
    def is_negative(self) -> bool:
        return self.amount < 0

    def __str__(self) -> str:
        return f"{to_wire(self.amount)} {self.currency}"


def notional(price: Money, quantity: Any, multiplier: Any = 1) -> Money:
    """Price x quantity x contract multiplier, exact and unrounded."""
    return price.times(quantity).times(multiplier)


def total(amounts: Iterable[Money], currency: str) -> Money:
    """Sum of amounts that must all be in ``currency``."""
    result = Money.zero(currency)
    for amount in amounts:
        result = result + amount
    return result


def allocate(amount: Money, weights: Sequence[Any], places: int | None = None) -> list[Money]:
    """Split ``amount`` in proportion to ``weights`` without losing or creating a unit.

    Each share is rounded down to the smallest unit; the remainder is handed out one unit
    at a time to the largest fractional remainders (ties go to the earlier share), so the
    shares always add up to exactly the original amount.
    """
    parts = [to_decimal(w) for w in weights]
    if not parts or any(p < 0 for p in parts) or sum(parts) == 0:
        raise ValueError("weights must be non-negative and not all zero")
    digits = currency_exponent(amount.currency) if places is None else places
    unit = Decimal(1).scaleb(-digits)
    whole_units = _CONTEXT.divide(amount.amount, unit)
    if whole_units != whole_units.to_integral_value():
        raise ValueError("amount has more decimal places than the allocation unit")
    sign = -1 if whole_units < 0 else 1
    units = abs(int(whole_units))
    weight_sum = sum(parts, Decimal(0))
    raw = [_CONTEXT.divide(_CONTEXT.multiply(Decimal(units), p), weight_sum) for p in parts]
    floors = [int(r.to_integral_value(rounding=decimal.ROUND_FLOOR)) for r in raw]
    leftover = units - sum(floors)
    order = sorted(range(len(parts)), key=lambda i: (-(raw[i] - floors[i]), i))
    for index in order[:leftover]:
        floors[index] += 1
    return [Money(_CONTEXT.multiply(Decimal(sign * f), unit), amount.currency) for f in floors]
