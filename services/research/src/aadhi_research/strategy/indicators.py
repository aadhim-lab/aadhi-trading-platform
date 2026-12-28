"""Indicators, in exact decimal arithmetic.

Each function takes the full series and returns a series of the same length in which the
value at position ``i`` depends only on positions ``0..i``. That property is what makes a
backtest free of look-ahead, and ``tests/test_no_lookahead.py`` checks it for every
indicator by changing the future and comparing the past.
"""

from __future__ import annotations

import decimal
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from decimal import Decimal

__all__ = ["CONTEXT", "compute", "exact"]

# One fixed context so that a result never depends on the thread or machine that ran it.
CONTEXT = decimal.Context(
    prec=34,
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow, decimal.FloatOperation],
)  # fmt: skip
_PLACES = Decimal("0.0000000001")
_ROOM = 2 * 1024 * 1024

Series = list[Decimal | None]


def exact() -> AbstractContextManager[decimal.Context]:
    """``with exact():`` calculates in the fixed context.

    With no memory left, Python's decimal module crashes the process where it should raise
    ``MemoryError`` (seen in CPython 3.12, when it makes the context). A test that used up its
    memory in the sandbox then ended with the wrong reason. So the room is asked for first.
    """
    bytearray(_ROOM)
    return decimal.localcontext(CONTEXT)


def _q(value: Decimal) -> Decimal:
    """Indicators are kept to ten decimal places, enough for any tick size."""
    return value.quantize(_PLACES, context=CONTEXT)


def sma(values: Sequence[Decimal], period: int) -> Series:
    out: Series = []
    total = Decimal(0)
    for i, value in enumerate(values):
        total = CONTEXT.add(total, value)
        if i >= period:
            total = CONTEXT.subtract(total, values[i - period])
        out.append(_q(CONTEXT.divide(total, Decimal(period))) if i >= period - 1 else None)
    return out


def ema(values: Sequence[Decimal], period: int) -> Series:
    out: Series = []
    alpha = CONTEXT.divide(Decimal(2), Decimal(period + 1))
    current: Decimal | None = None
    total = Decimal(0)
    for i, value in enumerate(values):
        if i < period:
            total = CONTEXT.add(total, value)
            current = CONTEXT.divide(total, Decimal(period)) if i == period - 1 else None
        else:
            assert current is not None
            current = CONTEXT.add(
                current, CONTEXT.multiply(alpha, CONTEXT.subtract(value, current))
            )
        out.append(_q(current) if current is not None else None)
    return out


def rsi(values: Sequence[Decimal], period: int) -> Series:
    """Wilder's relative strength index, 0 to 100."""
    out: Series = [None] * min(len(values), 1)
    gain = loss = Decimal(0)
    n = Decimal(period)
    for i in range(1, len(values)):
        change = CONTEXT.subtract(values[i], values[i - 1])
        up, down = max(change, Decimal(0)), max(-change, Decimal(0))
        if i <= period:
            gain, loss = CONTEXT.add(gain, up), CONTEXT.add(loss, down)
            if i == period:
                gain, loss = CONTEXT.divide(gain, n), CONTEXT.divide(loss, n)
        else:
            gain = CONTEXT.divide(CONTEXT.add(CONTEXT.multiply(gain, n - 1), up), n)
            loss = CONTEXT.divide(CONTEXT.add(CONTEXT.multiply(loss, n - 1), down), n)
        if i < period:
            out.append(None)
        elif loss == 0:
            out.append(Decimal(100) if gain > 0 else Decimal(50))
        else:
            ratio = CONTEXT.divide(gain, loss)
            out.append(_q(Decimal(100) - CONTEXT.divide(Decimal(100), Decimal(1) + ratio)))
    return out


def roc(values: Sequence[Decimal], period: int) -> Series:
    """Rate of change in percent over ``period`` bars."""
    out: Series = []
    for i, value in enumerate(values):
        if i < period or values[i - period] == 0:
            out.append(None)
        else:
            before = values[i - period]
            out.append(_q(CONTEXT.multiply(CONTEXT.divide(value - before, before), Decimal(100))))
    return out


def _rolling(
    values: Sequence[Decimal], period: int, better: Callable[[Decimal, Decimal], bool]
) -> Series:
    out: Series = []
    window: deque[int] = deque()
    for i, value in enumerate(values):
        while window and not better(values[window[-1]], value):
            window.pop()
        window.append(i)
        if window[0] <= i - period:
            window.popleft()
        out.append(values[window[0]] if i >= period - 1 else None)
    return out


def highest(values: Sequence[Decimal], period: int) -> Series:
    return _rolling(values, period, lambda kept, new: kept > new)


def lowest(values: Sequence[Decimal], period: int) -> Series:
    return _rolling(values, period, lambda kept, new: kept < new)


def atr(
    high: Sequence[Decimal], low: Sequence[Decimal], close: Sequence[Decimal], period: int
) -> Series:
    """Wilder's average true range."""
    out: Series = []
    current: Decimal | None = None
    total = Decimal(0)
    n = Decimal(period)
    for i in range(len(close)):
        span = high[i] - low[i]
        if i > 0:
            span = max(span, abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        if i < period:
            total = CONTEXT.add(total, span)
            current = CONTEXT.divide(total, n) if i == period - 1 else None
        else:
            assert current is not None
            current = CONTEXT.divide(CONTEXT.add(CONTEXT.multiply(current, n - 1), span), n)
        out.append(_q(current) if current is not None else None)
    return out


def bollinger(values: Sequence[Decimal], period: int, width: Decimal, sign: int) -> Series:
    out: Series = []
    n = Decimal(period)
    for i in range(len(values)):
        if i < period - 1:
            out.append(None)
            continue
        window = values[i - period + 1 : i + 1]
        mean = CONTEXT.divide(sum(window, Decimal(0)), n)
        variance = CONTEXT.divide(sum(((v - mean) * (v - mean) for v in window), Decimal(0)), n)
        deviation = variance.sqrt(CONTEXT)
        out.append(_q(mean + sign * width * deviation))
    return out


def compute(
    kind: str,
    period: int,
    *,
    source: Sequence[Decimal],
    high: Sequence[Decimal],
    low: Sequence[Decimal],
    close: Sequence[Decimal],
    width: Decimal = Decimal(2),
) -> Series:
    """One indicator over a whole series, by the type name used in a specification."""
    if kind == "SMA":
        return sma(source, period)
    if kind == "EMA":
        return ema(source, period)
    if kind == "RSI":
        return rsi(source, period)
    if kind == "ROC":
        return roc(source, period)
    if kind == "HIGHEST":
        return highest(source, period)
    if kind == "LOWEST":
        return lowest(source, period)
    if kind == "ATR":
        return atr(high, low, close, period)
    if kind == "BOLLINGER_UPPER":
        return bollinger(source, period, width, 1)
    if kind == "BOLLINGER_LOWER":
        return bollinger(source, period, width, -1)
    raise ValueError(f"unknown indicator {kind!r}")
