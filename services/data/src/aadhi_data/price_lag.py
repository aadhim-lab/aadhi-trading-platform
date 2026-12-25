"""How old prices are: when they leave this service, and when they stand on a screen (V3-17.08).

Numbers for the monitoring, per source and nothing else. They do not say who asked, for which
instrument, or what the price was. Only markets that are open count: a price from before the
close is old for a good reason.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from aadhi_contracts import models
from prometheus_client import CollectorRegistry, Counter, Histogram

__all__ = ["PriceLag"]

# 1.0 is the target of V3-17.08, so the share within it is counted and not estimated.
_SECONDS = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 7.5, 10.0, 15.0, 30.0, 60.0)


class PriceLag:
    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        registry = registry or CollectorRegistry()
        self._answers = Counter(
            "aadhi_price_answers", "Prices given out, current or stale", ["source", "state"],
            registry=registry,
        )  # fmt: skip
        self._leaving = Histogram(
            "aadhi_price_age_seconds", "Age of a current price when it left the data service",
            ["source"], buckets=_SECONDS, registry=registry,
        )  # fmt: skip
        self._on_screen = Histogram(
            "aadhi_screen_price_lag_seconds", "From the event at the exchange to the screen",
            ["source"], buckets=_SECONDS, registry=registry,
        )  # fmt: skip

    def answered(
        self, quotes: Iterable[models.Quote], *, now: datetime, screen_lag_ms: int | None
    ) -> None:
        """Count one answer: ``quotes`` are the ones whose market is open. ``screen_lag_ms``
        is what the screen measured for its previous answer; it is believed only for sources
        of a real market that it asks for now."""
        real = set()
        for quote in quotes:
            source = quote.data_source
            self._answers.labels(source.value, "stale" if quote.stale else "current").inc()
            if not quote.stale:
                self._leaving.labels(source.value).observe(max((now - quote.as_of).total_seconds(), 0))  # fmt: skip
            if source is not models.DataSource.SYNTHETIC:
                real.add(source)
        if screen_lag_ms is not None:
            for source in real:
                self._on_screen.labels(source.value).observe(screen_lag_ms / 1000)
