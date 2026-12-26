"""The comparisons a rule is made of. Built-in strategies and their code view use the same ones.

A value that is not known yet, such as an average with too few bars, is ``None``. Nothing
compares with it: every comparison is then false.
"""

from __future__ import annotations

from decimal import Decimal

__all__ = ["above", "at_or_above", "at_or_below", "below", "crosses_above", "crosses_below"]

Value = Decimal | None


def above(left: Value, right: Value) -> bool:
    return left is not None and right is not None and left > right


def at_or_above(left: Value, right: Value) -> bool:
    return left is not None and right is not None and left >= right


def below(left: Value, right: Value) -> bool:
    return above(right, left)


def at_or_below(left: Value, right: Value) -> bool:
    return at_or_above(right, left)


def crosses_above(left: Value, right: Value, *, before: tuple[Value, Value]) -> bool:
    """Above now, and not above one bar earlier. ``before`` holds both values of that bar."""
    return above(left, right) and at_or_below(*before)


def crosses_below(left: Value, right: Value, *, before: tuple[Value, Value]) -> bool:
    return below(left, right) and at_or_above(*before)
