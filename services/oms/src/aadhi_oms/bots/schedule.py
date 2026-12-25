"""When a bot may act.

A schedule says when the runtime looks at the market for a bot. Whether it then decides
anything depends on a new closed candle being there. Every time here is UTC; the schedule's
time zone is used only to read wall-clock rules (market hours, cron fields).
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["POLL", "ScheduleError", "check", "first_run", "is_open", "next_run"]

POLL: Final = timedelta(seconds=15)
"""How often a bot that is always on looks for a new candle."""
MIN_INTERVAL: Final = 5
SESSION: Final = (time(9, 15), time(15, 30))
"""The regular cash session of NSE and BSE, Monday to Friday. Exchange holidays are not
known here; on a holiday there is no new candle, so the bot decides nothing."""
_CRON_RANGES: Final = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))
_SEARCH_LIMIT: Final = 366 * 24 * 60


class ScheduleError(ValueError):
    """The schedule cannot be used. The message is for the person who wrote it."""


def _zone(schedule: dict[str, Any]) -> ZoneInfo:
    name = schedule.get("timezone") or "Asia/Kolkata"
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleError(f"Unknown time zone: {name}.") from exc


def _field(text: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        body, _, step_text = part.partition("/")
        try:
            step = int(step_text) if step_text else 1
            if body == "*":
                first, last = low, high
            elif "-" in body:
                a, b = body.split("-", 1)
                first, last = int(a), int(b)
            else:
                first = last = int(body)
        except ValueError as exc:
            raise ScheduleError(f"'{part}' is not a cron value.") from exc
        if step < 1 or first < low or last > high or first > last:
            raise ScheduleError(f"'{part}' is outside {low} to {high}.")
        values.update(range(first, last + 1, step))
    return frozenset(values)


def _cron(text: str) -> list[frozenset[int]]:
    fields = text.split()
    if len(fields) != 5:
        raise ScheduleError("A cron schedule has five fields: minute hour day month weekday.")
    return [_field(f, low, high) for f, (low, high) in zip(fields, _CRON_RANGES, strict=True)]


def _cron_matches(fields: list[frozenset[int]], local: datetime) -> bool:
    weekday = (local.weekday() + 1) % 7  # cron counts from Sunday = 0
    return (
        local.minute in fields[0]
        and local.hour in fields[1]
        and local.day in fields[2]
        and local.month in fields[3]
        and weekday in fields[4]
    )


def check(schedule: dict[str, Any]) -> None:
    """Refuse a schedule that cannot be followed."""
    _zone(schedule)
    kind = schedule.get("kind")
    if kind == "INTERVAL":
        seconds = schedule.get("interval_seconds")
        if not isinstance(seconds, int) or seconds < MIN_INTERVAL:
            raise ScheduleError(f"An interval schedule needs interval_seconds of at least {MIN_INTERVAL}.")  # fmt: skip
    elif kind == "CRON":
        if not schedule.get("cron"):
            raise ScheduleError("A cron schedule needs the cron field.")
        _cron(str(schedule["cron"]))
        next_run(schedule, datetime(2026, 1, 1, tzinfo=UTC))  # refuses a date that never comes
    elif kind not in ("CONTINUOUS", "MARKET_HOURS"):
        raise ScheduleError("Unknown schedule kind.")


def is_open(schedule: dict[str, Any], now: datetime) -> bool:
    """Whether the bot may act at ``now``."""
    if schedule.get("kind") != "MARKET_HOURS":
        return True
    local = now.astimezone(_zone(schedule))
    return local.weekday() < 5 and SESSION[0] <= local.time() < SESSION[1]


def first_run(schedule: dict[str, Any], now: datetime) -> datetime:
    """When a bot that a person has just switched on is first looked at. One that runs at
    set times waits for the next of them; being switched on is not one of its times."""
    return next_run(schedule, now) if schedule.get("kind") == "CRON" else now


def next_run(schedule: dict[str, Any], now: datetime) -> datetime:
    """The next moment after ``now`` at which the runtime looks at the bot."""
    kind = schedule.get("kind")
    if kind == "INTERVAL":
        return now + timedelta(seconds=int(schedule["interval_seconds"]))
    if kind == "MARKET_HOURS":
        if is_open(schedule, now + POLL):
            return now + POLL
        zone = _zone(schedule)
        local = now.astimezone(zone)
        for days in range(8):
            day = (local + timedelta(days=days)).date()
            opening = datetime.combine(day, SESSION[0], tzinfo=zone)
            if day.weekday() < 5 and opening > local:
                return opening.astimezone(UTC)
        raise ScheduleError("No market session was found.")  # pragma: no cover
    if kind == "CRON":
        fields, zone = _cron(str(schedule["cron"])), _zone(schedule)
        moment = now.astimezone(UTC).replace(second=0, microsecond=0)
        for _ in range(_SEARCH_LIMIT):
            moment += timedelta(minutes=1)
            if _cron_matches(fields, moment.astimezone(zone)):
                return moment
        raise ScheduleError("The cron schedule never comes up within a year.")
    return now + POLL
