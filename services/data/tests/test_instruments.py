"""The instrument master. Evidence for V3-06.04 and V3-07.03 (canonical instruments with
venue, currency, tick, lot, expiry and calendar)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from aadhi_contracts import models
from aadhi_data.instruments import InstrumentMaster, SyntheticProfile, load_seed
from aadhi_sdk.calendars import CALENDARS, get_calendar
from aadhi_sdk.ids import is_valid_id, new_id

pytestmark = [pytest.mark.req("V3-06.04", "V3-07.03"), pytest.mark.at("AT-03")]


def make(**changes: object) -> models.Instrument:
    base: dict[str, object] = {
        "instrument_id": new_id("instrument"), "symbol": "TEST", "venue": "SIM",
        "asset_class": "EQUITY", "quote_currency": "INR", "tick_size": "0.05", "lot_size": "1",
        "min_quantity": "1", "contract_multiplier": "1", "calendar": "XSIM", "status": "ACTIVE",
        "data_source": "SYNTHETIC",
    }  # fmt: skip
    return models.Instrument.model_validate(base | changes)


def test_seed_loads_and_every_record_is_usable(master: InstrumentMaster) -> None:
    assert len(master) >= 60
    for instrument in master.all():
        assert is_valid_id(instrument.instrument_id, "instrument")
        assert instrument.tick_size > 0 and instrument.lot_size > 0
        assert instrument.calendar in CALENDARS
        has_profile = master.profile(instrument.instrument_id) is not None
        assert has_profile == (instrument.data_source is models.DataSource.SYNTHETIC)


def test_seed_identifiers_are_stable_between_loads(master: InstrumentMaster) -> None:
    again = load_seed()
    assert [i.instrument_id for i in again.all()] == [i.instrument_id for i in master.all()]


def test_only_the_simulated_venues_have_synthetic_prices(master: InstrumentMaster) -> None:
    """A real symbol never gets a made-up price."""
    for instrument in master.all():
        if instrument.venue in ("SIM", "SIM2"):
            assert instrument.data_source is models.DataSource.SYNTHETIC
            assert instrument.isin is None
        else:
            assert instrument.data_source is not models.DataSource.SYNTHETIC


def test_same_symbol_on_two_venues_is_two_instruments(master: InstrumentMaster) -> None:
    nse, bse = master.by_symbol("NSE", "RELIANCE"), master.by_symbol("BSE", "RELIANCE")
    assert nse is not None and bse is not None
    assert nse.instrument_id != bse.instrument_id and nse.isin == bse.isin == "INE002A01018"
    assert nse.calendar == "XNSE" and bse.calendar == "XBOM"


def test_search_by_symbol_prefix_name_isin_venue_and_class(master: InstrumentMaster) -> None:
    by_prefix, _ = master.search(q="simb")
    assert [(i.symbol, i.venue) for i in by_prefix] == [("SIMBANK", "SIM"), ("SIMBANK", "SIM2")]
    by_name, _ = master.search(q="infosys", venue="nse")
    assert [i.symbol for i in by_name] == ["INFY"]
    by_isin, _ = master.search(q="INE467B01029")
    assert {(i.venue, i.symbol) for i in by_isin} == {("NSE", "TCS"), ("BSE", "TCS")}
    crypto, _ = master.search(asset_class=models.AssetClass.CRYPTO_SPOT, limit=500)
    assert crypto and all(i.calendar == "24x7" and i.base_currency for i in crypto)


def test_search_pages_cover_everything_once_in_order(master: InstrumentMaster) -> None:
    seen: list[str] = []
    cursor = None
    while True:
        page, cursor = master.search(cursor=cursor, limit=7)
        seen += [i.instrument_id for i in page]
        if cursor is None:
            break
    assert seen == [i.instrument_id for i in master.all()]
    with pytest.raises(ValueError):
        master.search(cursor="not-a-cursor")


def test_search_shows_only_the_sources_the_caller_may_see(master: InstrumentMaster) -> None:
    page, _ = master.search(sources=frozenset({models.DataSource.SYNTHETIC}), limit=500)
    assert page and {i.venue for i in page} == {"SIM", "SIM2"}


@pytest.mark.parametrize(
    "changes",
    [
        {"tick_size": "0"},
        {"lot_size": "-1"},
        {"lot_size": "10", "min_quantity": "15"},
        {"contract_multiplier": "0"},
        {"calendar": "NOWHERE"},
        {"calendar": None},
        {"asset_class": "FUTURE"},  # no expiry
        {"instrument_id": new_id("order")},
    ],
)
def test_a_record_with_unusable_trading_rules_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        InstrumentMaster([make(**changes)])


def test_duplicates_and_misplaced_profiles_are_refused() -> None:
    first = make()
    with pytest.raises(ValueError, match="duplicate"):
        InstrumentMaster([first, make(symbol=first.symbol)])
    profile = SyntheticProfile.from_seed(
        {"base_price": "10", "daily_volatility": "0.01", "spread_bps": "5",
         "volume_per_minute": "100", "overnight_gap_ratio": "0"}
    )  # fmt: skip
    real = make(venue="NSE", data_source="USER_HISTORY", calendar="XNSE")
    with pytest.raises(ValueError, match="SYNTHETIC"):
        InstrumentMaster([real], {real.instrument_id: profile})
    with pytest.raises(ValueError):
        SyntheticProfile.from_seed(
            {"base_price": "0", "daily_volatility": "0.01", "spread_bps": "5",
             "volume_per_minute": "100", "overnight_gap_ratio": "0"}
        )  # fmt: skip


def test_a_future_keeps_its_expiry() -> None:
    expiry = datetime(2027, 1, 28, 10, 0, tzinfo=UTC)
    future = make(asset_class="FUTURE", expiry=expiry, lot_size="75", min_quantity="75")
    assert InstrumentMaster([future]).get(future.instrument_id).expiry == expiry


# -- calendars ------------------------------------------------------------------------


def test_indian_session_hours_are_given_in_utc() -> None:
    session = get_calendar("XNSE").session(date(2026, 12, 23))
    assert session is not None
    assert session.open == datetime(2026, 12, 23, 3, 45, tzinfo=UTC)
    assert session.close == datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    assert session.minutes == 375


def test_open_closed_weekend_and_last_close() -> None:
    calendar = get_calendar("XSIM")
    assert calendar.is_open(datetime(2026, 12, 23, 3, 45, tzinfo=UTC))
    assert not calendar.is_open(datetime(2026, 12, 23, 10, 0, tzinfo=UTC))  # close is exclusive
    assert not calendar.is_open(datetime(2026, 12, 26, 6, 0, tzinfo=UTC))  # Saturday
    monday_before_open = datetime(2026, 12, 28, 3, 0, tzinfo=UTC)
    last = calendar.last_session_closed_by(monday_before_open, not_before=date(2022, 1, 3))
    assert last is not None and last.trading_date == date(2026, 12, 25)  # Friday


def test_a_holiday_closes_the_venue() -> None:
    from dataclasses import replace

    calendar = replace(get_calendar("XNSE"), holidays=frozenset({date(2026, 12, 23)}))
    assert calendar.session(date(2026, 12, 23)) is None
    assert not calendar.is_open(datetime(2026, 12, 23, 6, 0, tzinfo=UTC))


def test_a_continuous_venue_never_closes() -> None:
    calendar = get_calendar("24x7")
    assert calendar.is_open(datetime(2026, 12, 26, 23, 59, 59, tzinfo=UTC))
    sessions = calendar.sessions_between(
        datetime(2026, 12, 25, 12, tzinfo=UTC), datetime(2026, 12, 27, 12, tzinfo=UTC)
    )
    assert [s.trading_date.day for s in sessions] == [25, 26, 27]
    assert Decimal(sessions[0].minutes) == 1440
