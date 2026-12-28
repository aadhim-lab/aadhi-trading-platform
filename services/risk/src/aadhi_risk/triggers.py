"""Two reasons to stop adding exposure that are not an amount of money: losses in a row, and
an instrument that moves far more than it usually does (V3-11.07, ADR 0052).

Both are pure rules over facts the caller has already read. Both end by themselves, so no
person is needed to let an account go on, and neither ever refuses an order that only
reduces a position.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Final

from aadhi_sdk.money import Rounding, divide

__all__ = [
    "MIN_DAYS",
    "NO_STREAK",
    "PAUSE",
    "USUAL_DAYS",
    "Day",
    "Streak",
    "movement_ratio",
    "streak_of",
]

PAUSE: Final = timedelta(hours=24)
"""How long an account adds no exposure after the last loss of a run that reached its limit."""
USUAL_DAYS: Final = 20
"""How many days say what is usual for an instrument."""
MIN_DAYS: Final = 10
"""With fewer days than this nothing is known to be usual, and nothing is judged."""
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class Streak:
    """The run of losing trades an account is in now."""

    losses: int = 0
    last_at: datetime | None = None

    def paused_until(self, limit: int) -> datetime | None:
        """When the account may add exposure again, or None if the run is below the limit."""
        if self.losses < limit or self.last_at is None:
            return None
        return self.last_at + PAUSE

    def pauses(self, limit: int, now: datetime) -> bool:
        until = self.paused_until(limit)
        return until is not None and now < until


NO_STREAK: Final = Streak()


def streak_of(trades: Sequence[tuple[Decimal, datetime]]) -> Streak:
    """The run at the end of ``trades`` (what each realised, and when), newest first. A trade
    that did not lose ends the run."""
    losses = 0
    for realized, _ in trades:
        if realized >= 0:
            break
        losses += 1
    return Streak(losses, trades[0][1]) if losses else NO_STREAK


@dataclass(frozen=True, slots=True)
class Day:
    """One finished trading day of an instrument."""

    high: Decimal
    low: Decimal
    close: Decimal
    on: date | None = field(default=None, compare=False)
    """The day it was, where the source says. Needed only to compare two instruments."""


def movement_ratio(days: Sequence[Day], mark: Decimal) -> Decimal | None:
    """How many times its usual daily movement the instrument is moving now. ``days`` are the
    finished days, oldest first, in today's shares.

    A day's movement is the distance between its extremes, the close before it included, in
    percent of that close. The usual one is the median of up to twenty days, which one wild
    day does not shift. Now is the larger of the last finished day and the way from its close
    to ``mark``. None when there are too few days or the instrument does not usually move."""
    if mark <= 0 or any(d.low <= 0 or d.high < d.low or d.close <= 0 for d in days):
        return None
    moved = [
        divide((max(day.high, before.close) - min(day.low, before.close)) * _HUNDRED, before.close, 6, Rounding.UP)
        for before, day in pairwise(days)
    ]  # fmt: skip
    if len(moved) < MIN_DAYS + 1:
        return None
    before_last = sorted(moved[-USUAL_DAYS - 1 : -1])
    half = len(before_last) // 2
    usual = (
        before_last[half]
        if len(before_last) % 2
        else (before_last[half - 1] + before_last[half]) / 2
    )
    if usual <= _ZERO:
        return None
    today = divide(abs(mark - days[-1].close) * _HUNDRED, days[-1].close, 6, Rounding.UP)
    return divide(max(moved[-1], today), usual, 4, Rounding.UP)
