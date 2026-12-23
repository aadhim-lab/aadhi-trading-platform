"""Data quality: every quote is checked before it can be served (Version 3.0 section 7.1).

The monitor sits between the feeds and everything else. A quote that fails a check is
quarantined: it is not stored, not served and not published, and a ``DataQualityIssue`` is
raised. What the service serves is always the last quote that passed, marked ``stale`` once
it is older than the freshness limit of its source. A stale quote is still returned, so the
caller can see how old the price is, and it blocks new orders downstream.

Checks, in order:

- ``OUT_OF_ORDER``  the quote is older than one already accepted. Dropped.
  (The very same quote again is a harmless repeat: dropped without an issue.)
- ``OUTLIER``       a price or size that is not positive, a timestamp ahead of the clock, or
                    a jump from the last price larger than the limit. A jump that repeats on
                    the following quotes is accepted as a real move.
- ``CROSSED_BOOK``  bid at or above ask. Dropped.
- ``GAP``           the feed went quiet for longer than the limit while the market was open.
                    The quote is accepted; the hole in history is reported.
- ``STALE``         raised when a served quote passes the freshness limit while its market
                    is open, once per episode.
- ``RECONNECT``     the feed reported a reconnect. Quotes held from before it are served as
                    stale until a new one arrives.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from aadhi_contracts import models

__all__ = ["QualityLimits", "QualityMonitor"]

IssueHandler = Callable[[models.DataQualityIssue], None]
QuoteHandler = Callable[[models.Quote], None]


@dataclass(frozen=True, slots=True)
class QualityLimits:
    freshness: timedelta = timedelta(seconds=5)
    gap: timedelta = timedelta(seconds=30)
    clock_skew: timedelta = timedelta(seconds=2)
    outlier_ratio: Decimal = Decimal("0.20")
    outlier_confirmations: int = 3


DEFAULT_LIMITS: dict[models.DataSource, QualityLimits] = {
    models.DataSource.SYNTHETIC: QualityLimits(),
    models.DataSource.EXCHANGE_PUBLIC_INTERNAL: QualityLimits(
        freshness=timedelta(seconds=15), gap=timedelta(seconds=60)
    ),
}
_FALLBACK = QualityLimits()


@dataclass(slots=True)
class _State:
    quote: models.Quote | None = None
    stale_reported: bool = False
    awaiting_resync: bool = False
    pending_outlier: Decimal | None = None
    outlier_count: int = 0


@dataclass(slots=True)
class QualityMonitor:
    """Holds the last good quote per instrument. Thread-safe."""

    limits: dict[models.DataSource, QualityLimits] = field(
        default_factory=lambda: dict(DEFAULT_LIMITS)
    )
    on_issue: IssueHandler | None = None
    on_quote: QuoteHandler | None = None
    _states: dict[str, _State] = field(default_factory=dict)
    _recent: deque[models.DataQualityIssue] = field(default_factory=lambda: deque(maxlen=1000))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _limits(self, source: models.DataSource) -> QualityLimits:
        return self.limits.get(source, _FALLBACK)

    def _raise(self, instrument_id: str, kind: str, now: datetime, detail: str) -> None:
        issue = models.DataQualityIssue.model_validate(
            {"instrument_id": instrument_id, "kind": kind, "detected_at": now, "detail": detail}
        )
        self._recent.append(issue)
        if self.on_issue is not None:
            self.on_issue(issue)

    def recent_issues(self) -> list[models.DataQualityIssue]:
        return list(self._recent)

    def observe(
        self, quote: models.Quote, *, now: datetime, open_since: datetime | None = None
    ) -> bool:
        """Check one incoming quote. True when it was accepted.

        ``open_since`` is when the instrument's market last opened; silence before that is
        an overnight close, not a gap.
        """
        with self._lock:
            accepted = self._observe(quote, now, open_since)
        if accepted and self.on_quote is not None:
            self.on_quote(quote)
        return accepted

    def _observe(self, quote: models.Quote, now: datetime, open_since: datetime | None) -> bool:
        limits = self._limits(quote.data_source)
        state = self._states.setdefault(quote.instrument_id, _State())
        previous = state.quote
        iid = quote.instrument_id

        if previous is not None:
            if quote.sequence == previous.sequence and quote.as_of == previous.as_of:
                return False
            if quote.sequence <= previous.sequence or quote.as_of < previous.as_of:
                self._raise(
                    iid, "OUT_OF_ORDER", now,
                    f"sequence {quote.sequence} at {quote.as_of.isoformat()} arrived after "
                    f"sequence {previous.sequence}",
                )  # fmt: skip
                return False
        if quote.as_of > now + limits.clock_skew:
            self._raise(
                iid, "OUTLIER", now, f"timestamp {quote.as_of.isoformat()} is ahead of the clock"
            )
            return False
        prices = [p for p in (quote.bid, quote.ask, quote.last) if p is not None]
        sizes = [s for s in (quote.bid_size, quote.ask_size, quote.volume) if s is not None]
        if not prices or any(p <= 0 for p in prices) or any(s < 0 for s in sizes):
            self._raise(iid, "OUTLIER", now, "a price or size is missing, zero or negative")
            return False
        if quote.bid is not None and quote.ask is not None and quote.bid >= quote.ask:
            self._raise(iid, "CROSSED_BOOK", now, f"bid {quote.bid} is not below ask {quote.ask}")
            return False

        reference = _mid(previous) if previous is not None else None
        current = _mid(quote)
        if reference is not None and current is not None:
            if abs(current - reference) > reference * limits.outlier_ratio:
                confirmed = (
                    state.pending_outlier is not None
                    and abs(current - state.pending_outlier)
                    <= state.pending_outlier * limits.outlier_ratio
                )
                state.outlier_count = state.outlier_count + 1 if confirmed else 1
                state.pending_outlier = current
                if state.outlier_count < limits.outlier_confirmations:
                    self._raise(iid, "OUTLIER", now, f"price {current} is too far from {reference}")
                    return False
            state.pending_outlier, state.outlier_count = None, 0

        if (
            previous is not None
            and not state.awaiting_resync
            and quote.as_of - previous.as_of > limits.gap
            and (open_since is None or previous.as_of >= open_since)
        ):
            self._raise(
                iid, "GAP", now,
                f"no quote between {previous.as_of.isoformat()} and {quote.as_of.isoformat()}",
            )  # fmt: skip
        state.quote = quote
        state.stale_reported = False
        state.awaiting_resync = False
        return True

    def reconnected(self, instrument_ids: list[str], *, now: datetime, detail: str = "") -> None:
        """The feed lost and regained its connection: what we hold may have missed updates."""
        with self._lock:
            for instrument_id in instrument_ids:
                self._states.setdefault(instrument_id, _State()).awaiting_resync = True
                self._raise(instrument_id, "RECONNECT", now, detail or "feed reconnected")

    def latest(
        self, instrument_id: str, *, now: datetime, market_open: bool = True
    ) -> models.Quote | None:
        """The last accepted quote with its ``stale`` flag as of ``now``."""
        with self._lock:
            state = self._states.get(instrument_id)
            if state is None or state.quote is None:
                return None
            quote = state.quote
            limits = self._limits(quote.data_source)
            stale = state.awaiting_resync or now - quote.as_of > limits.freshness
            if stale and market_open and not state.stale_reported:
                state.stale_reported = True
                self._raise(
                    instrument_id, "STALE", now,
                    f"last good quote is from {quote.as_of.isoformat()}",
                )  # fmt: skip
            return quote.model_copy(update={"stale": stale})


def _mid(quote: models.Quote) -> Decimal | None:
    if quote.last is not None:
        return quote.last
    if quote.bid is not None and quote.ask is not None:
        return (quote.bid + quote.ask) / 2
    return quote.bid if quote.bid is not None else quote.ask
