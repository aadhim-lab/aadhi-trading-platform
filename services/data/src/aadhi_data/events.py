"""Where the data service's events go.

The service produces ``market.quote/v1`` and ``market.quality/v1``. It builds every envelope
with ``aadhi_sdk.events.new_event`` and hands it to an ``EventSink``. The in-memory sink
below keeps the most recent events for tests and for a single-process deployment; the
message-bus sink is installed by the platform work package when the bus is provisioned.
"""

from __future__ import annotations

import itertools
import threading
from collections import deque
from typing import Protocol

from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

__all__ = ["EventSink", "MarketEvents", "MemoryEventSink"]

PRODUCER = "data"


class EventSink(Protocol):
    def publish(self, envelope: models.EventEnvelope) -> None:
        """Queue one event. Must not block and must not raise into the caller."""


class MemoryEventSink:
    def __init__(self, capacity: int = 10_000) -> None:
        self._events: deque[models.EventEnvelope] = deque(maxlen=capacity)

    def publish(self, envelope: models.EventEnvelope) -> None:
        self._events.append(envelope)

    def events(self, event_type: str | None = None) -> list[models.EventEnvelope]:
        return [e for e in self._events if event_type is None or e.event_type == event_type]


class MarketEvents:
    """Builds and publishes this service's two event types."""

    def __init__(self, sink: EventSink) -> None:
        self._sink = sink
        self._sequence = itertools.count(1)
        self._lock = threading.Lock()

    def _publish(self, topic: topics.Topic, payload: ContractModel) -> None:
        with self._lock:
            sequence = next(self._sequence)
        self._sink.publish(
            new_event(
                topic,
                payload,
                producer=PRODUCER,
                correlation_id=new_id("event"),
                sequence=sequence,
                event_time=getattr(payload, "as_of", None) or getattr(payload, "detected_at", None),
            )
        )

    def quote(self, quote: models.Quote) -> None:
        self._publish(topics.MARKET_QUOTE_V1, quote)

    def quality(self, issue: models.DataQualityIssue) -> None:
        self._publish(topics.MARKET_QUALITY_V1, issue)
