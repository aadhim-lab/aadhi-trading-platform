"""Trading calendars: when a venue is open, in its own time zone, answered in UTC.

A calendar is a time zone, one weekly session and a set of holidays. ``24x7`` never closes.
``XSIM`` is the simulated exchange: Indian cash-market hours on every weekday, with no
holidays by definition, so the synthetic history never changes when a holiday list does.
``XNSE`` and ``XBOM`` carry the same hours for reference instruments; their holiday lists
are loaded with the licensed reference data and are empty until then.

One place for every service that must agree on when a trading day begins and ends: the data
service (sessions, candles, settlement days) and the simulated venue (when a DAY order ends).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

__all__ = ["CALENDARS", "Session", "TradingCalendar", "get_calendar"]

_DAY = timedelta(days=1)
_LONGEST_CLOSURE_DAYS = 31


@dataclass(frozen=True, slots=True)
class Session:
    """One trading session. ``open`` is inclusive and ``close`` exclusive, both in UTC."""

    trading_date: date
    open: datetime
    close: datetime

    @property
    def minutes(self) -> int:
        return int((self.close - self.open).total_seconds()) // 60


@dataclass(frozen=True, slots=True)
class TradingCalendar:
    calendar_id: str
    timezone: str
    open_time: time | None = None  # None means the venue never closes
    close_time: time | None = None
    weekdays: frozenset[int] = frozenset(range(7))
    holidays: frozenset[date] = field(default_factory=frozenset)

    @property
    def continuous(self) -> bool:
        return self.open_time is None

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() in self.weekdays and day not in self.holidays

    def session(self, day: date) -> Session | None:
        """The session of local trading date ``day``, or None when the venue is closed."""
        if not self.is_trading_day(day):
            return None
        if self.open_time is None or self.close_time is None:
            start = datetime(day.year, day.month, day.day, tzinfo=UTC)
            return Session(day, start, start + _DAY)
        zone = ZoneInfo(self.timezone)
        opened = datetime.combine(day, self.open_time, tzinfo=zone).astimezone(UTC)
        closed = datetime.combine(day, self.close_time, tzinfo=zone).astimezone(UTC)
        return Session(day, opened, closed)

    def local_date(self, moment: datetime) -> date:
        if self.continuous:
            return moment.astimezone(UTC).date()
        return moment.astimezone(ZoneInfo(self.timezone)).date()

    def session_at(self, moment: datetime) -> Session | None:
        """The session that is open at ``moment``, if any."""
        session = self.session(self.local_date(moment))
        if session is not None and session.open <= moment < session.close:
            return session
        return None

    def is_open(self, moment: datetime) -> bool:
        return self.session_at(moment) is not None

    def day_ends(self, moment: datetime) -> datetime:
        """When an order for the day, placed at ``moment``, ends: at the close of the session
        that is open then, or of the next one when the venue is closed."""
        day = self.local_date(moment)
        for _ in range(_LONGEST_CLOSURE_DAYS):
            session = self.session(day)
            if session is not None and moment < session.close:
                return session.close
            day += _DAY
        raise ValueError(f"{self.calendar_id} has no session after {moment.isoformat()}")

    def last_session_closed_by(self, moment: datetime, *, not_before: date) -> Session | None:
        """The most recent session that had fully closed at ``moment``."""
        day = self.local_date(moment)
        while day >= not_before:
            session = self.session(day)
            if session is not None and session.close <= moment:
                return session
            day -= _DAY
        return None

    def sessions_between(self, start: datetime, end: datetime) -> list[Session]:
        """Sessions overlapping ``[start, end)``, oldest first."""
        if end <= start:
            return []
        found = []
        day = self.local_date(start) - _DAY
        last = self.local_date(end) + _DAY
        while day <= last:
            session = self.session(day)
            if session is not None and session.close > start and session.open < end:
                found.append(session)
            day += _DAY
        return found


_INDIA_CASH = {
    "timezone": "Asia/Kolkata",
    "open_time": time(9, 15),
    "close_time": time(15, 30),
    "weekdays": frozenset(range(5)),
}

CALENDARS: dict[str, TradingCalendar] = {
    "24x7": TradingCalendar("24x7", "UTC"),
    "XSIM": TradingCalendar("XSIM", **_INDIA_CASH),  # type: ignore[arg-type]
    "XNSE": TradingCalendar("XNSE", **_INDIA_CASH),  # type: ignore[arg-type]
    "XBOM": TradingCalendar("XBOM", **_INDIA_CASH),  # type: ignore[arg-type]
}


def get_calendar(calendar_id: str) -> TradingCalendar:
    try:
        return CALENDARS[calendar_id]
    except KeyError:
        raise ValueError(f"unknown trading calendar {calendar_id!r}") from None
