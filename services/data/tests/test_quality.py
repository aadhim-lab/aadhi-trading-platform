"""Data quality checks. Evidence for V3-07.04 (stale or broken feeds are caught and marked)
and AT-03 (gaps, out-of-order ticks, reconnect, stale market)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from aadhi_contracts import models
from aadhi_data.quality import QualityLimits, QualityMonitor
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.req("V3-07.04"), pytest.mark.at("AT-03")]

T0 = datetime(2026, 12, 23, 6, 0, 0, tzinfo=UTC)
INSTRUMENT = new_id("instrument")


def quote(seconds: int, price: str = "100.00", **changes: object) -> models.Quote:
    base = {
        "instrument_id": INSTRUMENT, "bid": Decimal(price) - Decimal("0.05"),
        "ask": Decimal(price) + Decimal("0.05"), "last": Decimal(price), "bid_size": Decimal(10),
        "ask_size": Decimal(10), "volume": Decimal(1000), "currency": "INR",
        "as_of": T0 + timedelta(seconds=seconds), "received_at": T0 + timedelta(seconds=seconds),
        "stale": False, "data_source": "SYNTHETIC", "sequence": seconds,
    }  # fmt: skip
    return models.Quote.model_validate(base | changes)


@pytest.fixture
def issues() -> list[models.DataQualityIssue]:
    return []


@pytest.fixture
def monitor(issues: list[models.DataQualityIssue]) -> QualityMonitor:
    return QualityMonitor(on_issue=issues.append)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def kinds(issues: list[models.DataQualityIssue]) -> list[str]:
    return [issue.kind.value for issue in issues]


def test_a_good_quote_is_accepted_and_served_fresh(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    served = monitor.latest(INSTRUMENT, now=at(2))
    assert served is not None and served.stale is False and served.last == Decimal("100.00")
    assert issues == []
    assert monitor.latest(new_id("instrument"), now=at(2)) is None


def test_an_older_quote_arriving_late_is_dropped(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(5, "101.00"), now=at(5))
    assert not monitor.observe(quote(3, "99.00"), now=at(6))
    served = monitor.latest(INSTRUMENT, now=at(6))
    assert served is not None and served.last == Decimal("101.00")
    assert kinds(issues) == ["OUT_OF_ORDER"]


def test_the_same_quote_again_is_ignored_without_an_issue(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(5), now=at(5))
    assert not monitor.observe(quote(5), now=at(6))
    assert issues == []


def test_a_crossed_book_is_quarantined(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    crossed = quote(2, bid=Decimal("100.10"), ask=Decimal("100.00"))
    locked = quote(3, bid=Decimal("100.00"), ask=Decimal("100.00"))
    assert not monitor.observe(crossed, now=at(2))
    assert not monitor.observe(locked, now=at(3))
    served = monitor.latest(INSTRUMENT, now=at(3))
    assert served is not None and served.sequence == 1
    assert kinds(issues) == ["CROSSED_BOOK", "CROSSED_BOOK"]


@pytest.mark.parametrize(
    "changes",
    [{"last": Decimal(0)}, {"bid": Decimal("-1")}, {"volume": Decimal("-5")},
     {"bid": None, "ask": None, "last": None}],
)  # fmt: skip
def test_impossible_values_are_quarantined(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue], changes: dict[str, object]
) -> None:
    assert not monitor.observe(quote(1, **changes), now=at(1))
    assert monitor.latest(INSTRUMENT, now=at(1)) is None
    assert kinds(issues) == ["OUTLIER"]


def test_a_timestamp_ahead_of_the_clock_is_quarantined(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))  # within the allowed clock difference
    assert not monitor.observe(quote(3600), now=at(2))
    assert kinds(issues) == ["OUTLIER"]
    # The bad quote did not move the high-water mark, so real quotes keep flowing.
    assert monitor.observe(quote(3), now=at(3))


def test_a_single_price_spike_is_quarantined_and_the_feed_recovers(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1, "100.00"), now=at(1))
    assert not monitor.observe(quote(2, "1000.00"), now=at(2))
    assert monitor.observe(quote(3, "100.10"), now=at(3))
    served = monitor.latest(INSTRUMENT, now=at(3))
    assert served is not None and served.last == Decimal("100.10")
    assert kinds(issues) == ["OUTLIER"]


def test_a_jump_that_persists_is_accepted_as_a_real_move(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1, "100.00"), now=at(1))
    assert not monitor.observe(quote(2, "130.00"), now=at(2))
    assert not monitor.observe(quote(3, "131.00"), now=at(3))
    assert monitor.observe(quote(4, "130.50"), now=at(4))  # third confirmation
    served = monitor.latest(INSTRUMENT, now=at(4))
    assert served is not None and served.last == Decimal("130.50")
    assert kinds(issues) == ["OUTLIER", "OUTLIER"]


def test_silence_while_the_market_is_open_is_reported_as_a_gap(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1), open_since=T0)
    assert monitor.observe(quote(120), now=at(120), open_since=T0)  # accepted, hole reported
    assert kinds(issues) == ["GAP"]
    assert "no quote between" in (issues[0].detail or "")


def test_silence_across_a_market_close_is_not_a_gap(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    reopened = at(60_000)
    assert monitor.observe(quote(60_001), now=at(60_001), open_since=reopened)
    assert issues == []


def test_a_quote_goes_stale_is_still_served_and_is_reported_once(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    assert monitor.latest(INSTRUMENT, now=at(6)).stale is False  # type: ignore[union-attr]
    for seconds in (7, 8, 30):
        served = monitor.latest(INSTRUMENT, now=at(seconds))
        assert served is not None and served.stale is True and served.last == Decimal("100.00")
    assert kinds(issues) == ["STALE"]
    assert monitor.observe(quote(31), now=at(31))
    assert monitor.latest(INSTRUMENT, now=at(31)).stale is False  # type: ignore[union-attr]
    assert monitor.latest(INSTRUMENT, now=at(60)).stale is True  # type: ignore[union-attr]
    assert kinds(issues) == ["STALE", "STALE"]  # a new episode is reported again


def test_an_old_quote_on_a_closed_market_is_stale_but_raises_no_alarm(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    served = monitor.latest(INSTRUMENT, now=at(50_000), market_open=False)
    assert served is not None and served.stale is True
    assert issues == []


def test_after_a_reconnect_held_quotes_are_stale_until_a_new_one_arrives(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    assert monitor.observe(quote(1), now=at(1))
    monitor.reconnected([INSTRUMENT], now=at(2))
    assert monitor.latest(INSTRUMENT, now=at(2)).stale is True  # type: ignore[union-attr]
    assert monitor.observe(quote(100), now=at(100), open_since=T0)
    assert monitor.latest(INSTRUMENT, now=at(100)).stale is False  # type: ignore[union-attr]
    # The hole is explained by the reconnect, so it is not reported a second time as a gap.
    assert kinds(issues) == ["RECONNECT", "STALE"]


def test_each_source_has_its_own_freshness_limit() -> None:
    monitor = QualityMonitor(
        limits={
            models.DataSource.EXCHANGE_PUBLIC_INTERNAL: QualityLimits(
                freshness=timedelta(seconds=15)
            )
        }
    )
    assert monitor.observe(quote(1, data_source="EXCHANGE_PUBLIC_INTERNAL"), now=at(1))
    assert monitor.latest(INSTRUMENT, now=at(10)).stale is False  # type: ignore[union-attr]
    assert monitor.latest(INSTRUMENT, now=at(20)).stale is True  # type: ignore[union-attr]
    assert [i.kind.value for i in monitor.recent_issues()] == ["STALE"]


def test_a_step_or_two_on_a_cheap_instrument_is_not_an_outlier(
    monitor: QualityMonitor, issues: list[models.DataQualityIssue]
) -> None:
    tick = Decimal("0.05")
    cheap = {"bid": None, "ask": None}
    assert monitor.observe(quote(1, "0.10", **cheap), now=at(1), tick=tick)
    # One step is half the price, two steps as much again: both are ordinary trading.
    assert monitor.observe(quote(2, "0.15", **cheap), now=at(2), tick=tick)
    assert monitor.observe(quote(3, "0.05", **cheap), now=at(3), tick=tick)
    assert issues == []
    # Three steps at once is still held back, and so is any such move with no step known.
    assert not monitor.observe(quote(4, "0.20", **cheap), now=at(4), tick=tick)
    assert not monitor.observe(quote(5, "0.10", **cheap), now=at(5))
    assert kinds(issues) == ["OUTLIER", "OUTLIER"]
