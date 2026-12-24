"""When a trade settles: the trade date plus the cycle of its market, in trading days.

Every cycle below carries its basis. SOURCED means a published rule of the market; ASSUMED
means the platform had to choose. No broker has confirmed any of them, and no exchange
holiday list is loaded yet: until one is, only weekends are skipped and every result says
``holidays_considered = False``.

Settlement is dated, not timed. A trade counts as settled from the start of its settlement
date in the market's time zone; the time of day of the real pay-in and pay-out is not
modelled.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

__all__ = ["CYCLES", "MARKETS", "Cycle", "Market", "Settles", "settles"]

_DAY: Final = timedelta(days=1)
_WEEKDAYS: Final = frozenset(range(5))
_EVERY_DAY: Final = frozenset(range(7))


@dataclass(frozen=True, slots=True)
class Cycle:
    days: int
    """Trading days after the trade date. 0 settles with the trade itself."""
    basis: str  # SOURCED or ASSUMED

    @property
    def label(self) -> str:
        return f"T+{self.days}"


@dataclass(frozen=True, slots=True)
class Market:
    """What settlement needs to know of a trading calendar."""

    timezone: str
    weekdays: frozenset[int]
    holidays: frozenset[date] | None = None
    """None while no holiday list is loaded, which is not the same as no holidays."""

    @property
    def continuous(self) -> bool:
        return self.weekdays == _EVERY_DAY

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() in self.weekdays and day not in (self.holidays or ())


# The calendars the instrument list uses. XSIM is the simulated exchange, which has no
# holidays by definition; the Indian exchanges' holiday lists come with licensed reference
# data and are not loaded.
MARKETS: Final[Mapping[str, Market]] = {
    "24x7": Market("UTC", _EVERY_DAY, frozenset()),
    "XSIM": Market("Asia/Kolkata", _WEEKDAYS, frozenset()),
    "XNSE": Market("Asia/Kolkata", _WEEKDAYS),
    "XBOM": Market("Asia/Kolkata", _WEEKDAYS),
}
_UNKNOWN_MARKET: Final = Market("UTC", _WEEKDAYS)

# SOURCED: SEBI moved the Indian equity cash market to T+1 for all scrips in January 2023.
# The optional same-day (T+0) cycle that exists for some scrips is not modelled.
# ASSUMED: everything else, until the owner's broker confirms how it settles each product.
CYCLES: Final[Mapping[str, Cycle]] = {
    "EQUITY": Cycle(1, "SOURCED"),
    "ETF": Cycle(1, "SOURCED"),
    "FUTURE": Cycle(1, "ASSUMED"),
    "OPTION": Cycle(1, "ASSUMED"),
    "COMMODITY": Cycle(1, "ASSUMED"),
    "BOND": Cycle(1, "ASSUMED"),
    "FUND": Cycle(1, "ASSUMED"),
    "FOREX": Cycle(2, "ASSUMED"),
    "CRYPTO_SPOT": Cycle(0, "ASSUMED"),
    "CRYPTO_DERIVATIVE": Cycle(0, "ASSUMED"),
}
_UNKNOWN_CYCLE: Final = Cycle(1, "ASSUMED")


@dataclass(frozen=True, slots=True)
class Settles:
    trade_date: date
    settlement_date: date
    settles_at: datetime
    cycle: str
    basis: str
    holidays_considered: bool


def settles(
    executed_at: datetime,
    asset_class: str,
    calendar: str | None,
    *,
    markets: Mapping[str, Market] = MARKETS,
) -> Settles:
    """When a trade executed at ``executed_at`` settles."""
    if executed_at.tzinfo is None:
        raise ValueError("a trade needs a time with a time zone")
    known = markets.get(calendar or "")
    market = known or _UNKNOWN_MARKET
    cycle = CYCLES.get(asset_class, _UNKNOWN_CYCLE)
    basis = cycle.basis if known is not None else "ASSUMED"
    zone = ZoneInfo(market.timezone)
    trade_date = executed_at.astimezone(zone).date()
    if cycle.days == 0:
        return Settles(
            trade_date, trade_date, executed_at.astimezone(UTC), cycle.label, basis,
            market.holidays is not None,
        )  # fmt: skip
    day, left = trade_date, cycle.days
    while left:
        day += _DAY
        if market.is_trading_day(day):
            left -= 1
    return Settles(
        trade_date, day, datetime.combine(day, time.min, zone).astimezone(UTC), cycle.label,
        basis, market.holidays is not None,
    )  # fmt: skip
