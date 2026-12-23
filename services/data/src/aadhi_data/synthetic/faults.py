"""Fault injection for a price feed: the broken-feed cases of acceptance test AT-03.

``FaultyFeed`` wraps any feed and, driven by a script, makes its quotes late, repeated,
out of order, crossed or absurd, or makes the feed fail. It is deterministic: the script
says exactly which call misbehaves. Used by tests in this service and by the acceptance
suite; never installed in a running service.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from aadhi_contracts import models

__all__ = ["Fault", "FaultyFeed", "FeedDown"]


class FeedDown(ConnectionError):
    """The injected outage."""


class Fault(StrEnum):
    NONE = "NONE"
    DOWN = "DOWN"  # the call fails
    DROP = "DROP"  # the call returns nothing
    REPEAT = "REPEAT"  # the previous answer again (a frozen feed)
    REWIND = "REWIND"  # an older quote arrives after a newer one
    CROSSED = "CROSSED"  # bid above ask
    SPIKE = "SPIKE"  # a price ten times too high
    FUTURE = "FUTURE"  # a timestamp an hour ahead of the clock


class FaultyFeed:
    """Wraps a feed. Each ``get_quotes`` call consumes one fault from the script."""

    def __init__(self, inner: Any, script: Iterable[Fault] = ()) -> None:
        self._inner = inner
        self._script: deque[Fault] = deque(script)
        self._history: list[Sequence[models.Quote]] = []

    def then(self, *faults: Fault) -> FaultyFeed:
        self._script.extend(faults)
        return self

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def health(self) -> bool:
        return not (self._script and self._script[0] is Fault.DOWN)

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]:
        fault = self._script.popleft() if self._script else Fault.NONE
        if fault is Fault.DOWN:
            raise FeedDown("injected outage")
        if fault is Fault.DROP:
            return []
        if fault is Fault.REPEAT and self._history:
            return self._history[-1]
        if fault is Fault.REWIND and len(self._history) >= 2:
            return self._history[-2]
        quotes = list(await self._inner.get_quotes(instrument_ids))
        self._history.append(quotes)
        if fault is Fault.CROSSED:
            return [
                q.model_copy(update={"bid": q.ask, "ask": q.bid})
                if q.bid is not None and q.ask is not None
                else q
                for q in quotes
            ]
        if fault is Fault.SPIKE:
            return [
                q.model_copy(update={"last": q.last * Decimal(10)}) if q.last is not None else q
                for q in quotes
            ]
        if fault is Fault.FUTURE:
            return [
                q.model_copy(
                    update={
                        "as_of": q.as_of + timedelta(hours=1),
                        "sequence": q.sequence + 3600,
                    }
                )
                for q in quotes
            ]
        return quotes
