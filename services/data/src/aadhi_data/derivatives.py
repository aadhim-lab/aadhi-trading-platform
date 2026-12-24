"""Futures and options of the simulated exchange: which contracts exist, and when.

Contracts are not a reviewed file like the rest of the instrument master, because they come
and go with the calendar. They follow one rule per family, so every service and every
restart arrives at the same contracts with the same identifiers:

- One contract month expires on the last Thursday of each month, at the close of the
  session. Three months are open at any time.
- A month is listed at the open of the first session after the month three before it has
  expired. The very first three months are listed when simulated history begins.
- Each month has one future, and calls and puts at a ladder of strikes around the price of
  the underlying at the moment of listing. Strikes are not added afterwards.
- Every contract settles in cash against the closing price of the underlying on the expiry
  day. Options are exercised only at expiry (European), as index options are in India.
- A contract that has expired stays in the master as ``DELISTED``, so a past position or a
  backtest can still name it. It can no longer be traded.

A contract is created only once its listing time has passed. Its strikes come from a price
of that moment, so listing it earlier would give away the generator's future.

These are contracts on a fictional instrument of a fictional exchange. Their terms are the
platform's own and are not those of any real exchange.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.ids import derived_id

from aadhi_data.calendars import get_calendar
from aadhi_data.instruments import InstrumentMaster
from aadhi_data.synthetic.model import ANCHOR, SyntheticMarket

__all__ = ["FAMILIES", "MONTHS_OPEN", "Family", "Listing", "expiry_of"]

MONTHS_OPEN: Final = 3
_DAY: Final = timedelta(days=1)
_MONTHS: Final = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")  # fmt: skip
_MONTH_NAMES: Final = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip
_THURSDAY: Final = 3


@dataclass(frozen=True, slots=True)
class Family:
    """The contracts written on one underlying."""

    root: str
    """Start of every symbol of the family."""
    title: str
    venue: str
    underlying_symbol: str
    lot_size: Decimal
    """Units of the underlying in one lot. Orders are whole lots."""
    tick_size: Decimal
    strike_step: Decimal
    strikes_each_side: int


FAMILIES: Final = (
    Family(
        root="SIMINDEX",
        title="Simulated Broad Market",
        venue="SIM",
        underlying_symbol="SIMINDEXETF",
        lot_size=Decimal(500),
        tick_size=Decimal("0.05"),
        strike_step=Decimal(5),
        strikes_each_side=8,
    ),
)


def _month_after(year: int, month: int, by: int = 1) -> tuple[int, int]:
    index = year * 12 + (month - 1) + by
    return index // 12, index % 12 + 1


def expiry_of(calendar_id: str, year: int, month: int) -> datetime:
    """Close of the last Thursday session of the month, or of the session before it when
    the exchange is closed that Thursday."""
    calendar = get_calendar(calendar_id)
    next_year, next_month = _month_after(year, month)
    day = date(next_year, next_month, 1) - _DAY
    while day.weekday() != _THURSDAY:
        day -= _DAY
    while True:
        session = calendar.session(day)
        if session is not None:
            return session.close
        day -= _DAY


def _first_open_after(calendar_id: str, moment: datetime | None) -> datetime:
    """Open of the first session after ``moment``; of the first session ever when None."""
    calendar = get_calendar(calendar_id)
    day = ANCHOR if moment is None else calendar.local_date(moment) + _DAY
    while True:
        session = calendar.session(day)
        if session is not None:
            return session.open
        day += _DAY


def _plain(number: Decimal) -> str:
    return format(number.normalize(), "f")


class _Rolling:
    """One family as it moves through the calendar."""

    def __init__(
        self, family: Family, underlying: models.Instrument, first: tuple[int, int]
    ) -> None:
        if underlying.calendar is None:
            raise ValueError("the underlying of a contract needs a calendar")
        self.family = family
        self.underlying = underlying
        self.calendar_id = underlying.calendar
        self.next_month = first
        self.open: list[tuple[datetime, list[str]]] = []  # (expiry, instrument IDs), oldest first

    def listing_time(self, year: int, month: int) -> datetime:
        earlier = _month_after(year, month, -MONTHS_OPEN)
        first = (ANCHOR.year, ANCHOR.month)
        if earlier < first:
            return _first_open_after(self.calendar_id, None)
        return _first_open_after(self.calendar_id, expiry_of(self.calendar_id, *earlier))

    def contracts(
        self, year: int, month: int, listed_at: datetime, centre: Decimal
    ) -> list[models.Instrument]:
        family, under = self.family, self.underlying
        expiry = expiry_of(self.calendar_id, year, month)
        tag = f"{year % 100:02d}{_MONTHS[month - 1]}"
        when = f"{_MONTH_NAMES[month - 1]} {year}"
        shared = {
            "venue": family.venue,
            "base_currency": None,
            "quote_currency": under.quote_currency,
            "isin": None,
            "tick_size": family.tick_size,
            "lot_size": family.lot_size,
            "min_quantity": family.lot_size,
            "min_notional": None,
            "contract_multiplier": Decimal(1),
            "expiry": expiry,
            "underlying_instrument_id": under.instrument_id,
            "settlement_type": models.SettlementType.CASH,
            "listed_at": listed_at,
            "calendar": self.calendar_id,
            "status": "ACTIVE",
            "data_source": under.data_source,
        }

        def build(symbol: str, name: str, **terms: object) -> models.Instrument:
            return models.Instrument.model_validate(
                {
                    **shared,
                    "instrument_id": derived_id(
                        "instrument", listed_at, f"{family.venue}:{symbol}"
                    ),
                    "symbol": symbol,
                    "name": name,
                    **terms,
                }
            )

        made = [
            build(
                f"{family.root}{tag}FUT",
                f"{family.title} future, {when}",
                asset_class=models.AssetClass.FUTURE,
            )
        ]
        middle = (centre / family.strike_step).to_integral_value(ROUND_HALF_EVEN)
        for offset in range(-family.strikes_each_side, family.strikes_each_side + 1):
            strike = (middle + offset) * family.strike_step
            if strike <= 0:
                continue
            for kind, suffix, word in (
                (models.OptionType.CALL, "CE", "call"),
                (models.OptionType.PUT, "PE", "put"),
            ):
                made.append(
                    build(
                        f"{family.root}{tag}{_plain(strike)}{suffix}",
                        f"{family.title} {_plain(strike)} {word}, {when}",
                        asset_class=models.AssetClass.OPTION,
                        option_type=kind,
                        strike=strike,
                        exercise_style=models.ExerciseStyle.EUROPEAN,
                    )
                )
        return made


class Listing:
    """Lists new contract months and retires expired ones as time passes.

    ``roll(now)`` is cheap when nothing is due and must be called before the master is read.
    Time only moves forward here: a contract listed or retired stays so.
    """

    def __init__(
        self,
        master: InstrumentMaster,
        market: SyntheticMarket,
        families: tuple[Family, ...] = FAMILIES,
    ) -> None:
        self._master = master
        self._market = market
        self._rolling: list[_Rolling] = []
        for family in families:
            underlying = master.by_symbol(family.venue, family.underlying_symbol)
            if underlying is None or master.profile(underlying.instrument_id) is None:
                continue  # a master without the underlying has no contracts on it
            self._rolling.append(_Rolling(family, underlying, (ANCHOR.year, ANCHOR.month)))
        self._due: datetime | None = None

    @property
    def underlying_ids(self) -> frozenset[str]:
        return frozenset(r.underlying.instrument_id for r in self._rolling)

    def roll(self, now: datetime) -> None:
        if self._due is not None and now < self._due:
            return
        due: list[datetime] = []
        for rolling in self._rolling:
            due.append(self._roll_one(rolling, now))
        self._due = min(due) if due else datetime.max.replace(tzinfo=now.tzinfo)

    def _roll_one(self, rolling: _Rolling, now: datetime) -> datetime:
        """Bring one family up to ``now``. Returns when it next has something to do."""
        master = self._master
        profile = master.profile(rolling.underlying.instrument_id)
        assert profile is not None
        while True:
            year, month = rolling.next_month
            listed_at = rolling.listing_time(year, month)
            if listed_at > now:
                break
            quote = self._market.quote(rolling.underlying, profile, now=listed_at)
            if quote is None or quote.last is None:  # pragma: no cover - a session is open
                raise RuntimeError("the underlying has no price at the listing time")
            contracts = rolling.contracts(year, month, listed_at, quote.last)
            for contract in contracts:
                if master.find(contract.instrument_id) is None:  # another listing was first
                    master.add(contract)
            expiry = contracts[0].expiry
            assert expiry is not None
            rolling.open.append((expiry, [c.instrument_id for c in contracts]))
            rolling.next_month = _month_after(year, month)
        while rolling.open and rolling.open[0][0] <= now:
            _, expired = rolling.open.pop(0)
            for instrument_id in expired:
                retired = {**master.get(instrument_id).model_dump(), "status": "DELISTED"}
                master.replace(models.Instrument.model_validate(retired))
        upcoming = [listed_at]
        if rolling.open:
            upcoming.append(rolling.open[0][0])
        return min(upcoming)
