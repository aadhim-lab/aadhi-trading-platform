"""Price history across a split or bonus issue. Evidence for V3-07.03 (corporate actions
adjust history) and AT-03.04: the default view is the price as traded and is not rewritten,
the adjusted view restates it by the exact factor on the record."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_data.adjustment import share_changes
from aadhi_data.corporate_actions import load_schedule
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.synthetic import SyntheticFeed, SyntheticMarket
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-07.03"), pytest.mark.at("AT-03")]

D = Decimal
URL = "/v1/markets/candles"
SPLIT, BONUS = date(2024, 7, 15), date(2025, 9, 15)


def action(instrument: models.Instrument, ex: date, new: int, old: int) -> models.CorporateAction:
    return models.CorporateAction.model_validate(
        {
            "corporate_action_id": new_id("corporate_action"), "instrument_id": instrument.instrument_id,
            "type": "SPLIT", "ex_date": ex, "ratio_new": new, "ratio_old": old,
            "factor_numerator": Fraction(new, old).numerator,
            "factor_denominator": Fraction(new, old).denominator,
            "currency": "INR", "origin": "SCHEDULED", "data_source": "SYNTHETIC", "simulated": True,
        }
    )  # fmt: skip


def candle(day: date, price: str = "300.00", volume: str = "1000") -> models.Candle:
    p = D(price)
    return models.Candle(
        start=datetime(day.year, day.month, day.day, 4, 0, tzinfo=UTC),
        open=p, high=p + 3, low=p - 3, close=p + 1, volume=D(volume),
    )  # fmt: skip


@pytest.fixture(scope="module")
def retail() -> models.Instrument:
    found = load_seed().by_symbol("SIM", "SIMRETAIL")
    assert found is not None
    return found


def test_history_before_each_ex_date_is_restated_by_the_factors_after_it(
    retail: models.Instrument,
) -> None:
    changes = share_changes(
        retail,
        [
            action(retail, BONUS, 3, 2),
            action(retail, SPLIT, 2, 1),
            action(retail, date(2023, 1, 2), 1, 1),  # a factor of one changes nothing
            action(retail.model_copy(update={"instrument_id": new_id("instrument")}), SPLIT, 10, 1),
        ],
    )
    assert [a.ex_date for a in changes.actions] == [SPLIT, BONUS]
    assert changes.factor_after(SPLIT - timedelta(days=1)) == 3
    assert changes.factor_after(SPLIT) == Fraction(3, 2)  # the ex-date itself is after it
    assert changes.factor_after(BONUS - timedelta(days=1)) == Fraction(3, 2)
    assert changes.factor_after(BONUS) == 1

    raw = [candle(date(2024, 7, 12)), candle(SPLIT, "150.00"), candle(BONUS, "100.00")]
    early, middle, late = changes.adjusted(raw)
    assert (early.open, early.high, early.low, early.close) == (D(100), D(101), D(99), D("100.3333"))  # fmt: skip
    assert early.volume == D(3000) and early.start == raw[0].start
    assert (middle.open, middle.close, middle.volume) == (D(100), D("100.6667"), D(1500))
    assert late == raw[2] and late is raw[2]
    assert [c.model_dump() for c in raw] == [  # the raw candles themselves are untouched
        c.model_dump() for c in [candle(date(2024, 7, 12)), candle(SPLIT, "150.00"), candle(BONUS, "100.00")]
    ]  # fmt: skip
    record = changes.record()
    assert record.corporate_action_ids == [a.corporate_action_id for a in changes.actions]
    corrected = [a.model_copy(update={"factor_numerator": 5}) for a in changes.actions]
    assert (
        len(record.hash) == 64
        and record.hash == share_changes(retail, list(changes.actions)).record().hash
    )
    assert record.hash != share_changes(retail, corrected).record().hash
    assert record.hash != share_changes(retail, list(changes.actions[:1])).record().hash
    none = share_changes(retail, [])
    assert not none and none.adjusted(raw) == raw and none.record().corporate_action_ids == []


@settings(max_examples=200)
@given(
    price=st.decimals(min_value="0.05", max_value="1000000", places=2),
    shares=st.integers(min_value=1, max_value=10**9),
    new=st.integers(min_value=1, max_value=50),
    old=st.integers(min_value=1, max_value=50),
)
def test_a_holding_is_worth_the_same_in_both_views(
    price: Decimal, shares: int, new: int, old: int
) -> None:
    """Shares before times the raw price equals shares after times the adjusted price, to
    within the rounding of the adjusted price, and high, low, open and close keep their order."""
    instrument = load_seed().by_symbol("SIM", "SIMRETAIL")
    assert instrument is not None
    changes = share_changes(instrument, [action(instrument, SPLIT, new, old)])
    raw = models.Candle(
        start=datetime(2024, 7, 12, 4, 0, tzinfo=UTC),
        open=price, high=price * 2, low=price / 2, close=price, volume=D(shares),
    )  # fmt: skip
    [adjusted] = changes.adjusted([raw])
    factor = Fraction(new, old)
    after = shares * factor
    step = D("0.0001")
    assert abs(Fraction(adjusted.close) * after - Fraction(price) * shares) <= Fraction(step) / 2 * after  # fmt: skip
    assert adjusted.low <= adjusted.open <= adjusted.high and adjusted.low <= adjusted.close <= adjusted.high  # fmt: skip
    assert adjusted.low >= 0 and adjusted.volume >= 0


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    app = create_app(
        token_verifier=verifier, master=master, clock=clock,
        feeds={models.DataSource.SYNTHETIC: SyntheticFeed(master, clock=clock)},
    )  # fmt: skip
    return {"client": TestClient(app), "master": master, "clock": clock}


def days(world: dict[str, Any], who: dict[str, str], symbol: str, more: str = "", start: str = "2024-07-08", end: str = "2024-07-20") -> dict[str, Any]:  # fmt: skip
    found = world["master"].by_symbol("SIM", symbol)
    response = world["client"].get(
        f"{URL}?instrument_id={found.instrument_id}&interval=1d"
        f"&from={start}T00:00:00Z&to={end}T00:00:00Z{more}",
        headers=who,
    )
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def test_the_default_is_the_price_as_traded_and_the_adjusted_view_has_no_false_jump(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    raw = days(world, trader, "SIMRETAIL")
    assert raw["adjustment"] == "NONE" and raw.get("adjusted_as_of") is None
    assert raw == days(world, trader, "SIMRETAIL", "&adjustment=NONE")
    by_day = {c["start"][:10]: c for c in raw["items"]}
    before, on = by_day["2024-07-12"], by_day["2024-07-15"]
    drop = D(on["open"]) / D(before["close"])
    assert D("0.40") < drop < D("0.60"), "a two-for-one split halves the price as traded"
    tick = D("0.05")
    assert all(D(c[n]) % tick == 0 for c in raw["items"] for n in ("open", "high", "low", "close"))
    assert all(D(c["volume"]) % 1 == 0 for c in raw["items"])

    adjusted = days(world, trader, "SIMRETAIL", "&adjustment=SPLITS")
    assert adjusted["adjustment"] == "SPLITS"
    schedule = load_schedule()[raw["instrument_id"]]
    assert adjusted["adjusted_as_of"]["corporate_action_ids"] == [
        a.corporate_action_id for a in sorted(schedule, key=lambda a: a.ex_date)
    ]
    assert [c["start"] for c in adjusted["items"]] == [c["start"] for c in raw["items"]]
    smooth = {c["start"][:10]: c for c in adjusted["items"]}
    step = D(smooth["2024-07-15"]["open"]) / D(smooth["2024-07-12"]["close"])
    assert D("0.90") < step < D("1.10"), "restated, the same days show no jump"
    for day, c in by_day.items():
        factor = 3 if day < "2024-07-15" else D("1.5")  # the bonus of 2025 is still ahead
        for name in ("open", "high", "low", "close"):
            assert D(smooth[day][name]) == (D(c[name]) / factor).quantize(D("0.0001"), "ROUND_HALF_EVEN")  # fmt: skip
        assert D(smooth[day]["volume"]) == D(c["volume"]) * factor

    late = days(world, trader, "SIMRETAIL", start="2026-12-01", end="2026-12-20")
    assert (
        late["items"]
        and late["items"]
        == days(
            world, trader, "SIMRETAIL", "&adjustment=SPLITS", start="2026-12-01", end="2026-12-20"
        )["items"]
    ), "after the last ex-date both views are the same"

    client = world["client"]
    wrong = client.get(
        f"{URL}?instrument_id={raw['instrument_id']}&interval=1d&from=2024-07-08T00:00:00Z"
        "&to=2024-07-20T00:00:00Z&adjustment=DIVIDENDS",
        headers=trader,
    )
    assert wrong.status_code == 422


def test_paging_is_the_same_in_both_views(world: dict[str, Any], trader: dict[str, str]) -> None:
    pages: dict[str, list[list[str]]] = {"": [], "&adjustment=SPLITS": []}
    for mode, seen in pages.items():
        cursor = ""
        while True:
            page = days(world, trader, "SIMRETAIL", f"{mode}&limit=4{cursor}")
            seen.append([c["start"] for c in page["items"]])
            if not page.get("next_cursor"):
                break
            cursor = f"&cursor={page['next_cursor']}"
    assert pages[""] == pages["&adjustment=SPLITS"] and len(pages[""]) == 3


def test_an_instrument_without_a_split_is_served_exactly_as_generated(
    world: dict[str, Any], trader: dict[str, str], clock: Any
) -> None:
    """Adding the schedule changed no other series: earlier results stay reproducible."""
    master = world["master"]
    market = SyntheticMarket()
    for symbol in ("SIMBANK", "BTCINR"):
        instrument = master.by_symbol("SIM", symbol)
        profile = master.profile(instrument.instrument_id)
        generated, _ = market.candles(
            instrument, profile, models.CandleInterval("1d"),
            datetime(2024, 7, 8, tzinfo=UTC), datetime(2024, 7, 20, tzinfo=UTC), now=clock(), limit=50,
        )  # fmt: skip
        raw = days(world, trader, symbol)
        adjusted = days(world, trader, symbol, "&adjustment=SPLITS")
        expected = [c.model_dump(mode="json") for c in generated]
        assert raw["items"] == expected and adjusted["items"] == expected
        assert adjusted["adjusted_as_of"]["corporate_action_ids"] == []  # dividends do not adjust

    compare = (
        world["client"]
        .get(
            "/v1/markets/candles/compare?interval=1d&from=2024-07-08T00:00:00Z&to=2024-07-20T00:00:00Z"
            f"&instrument_ids={master.by_symbol('SIM', 'SIMRETAIL').instrument_id},"
            f"{master.by_symbol('SIM', 'SIMBANK').instrument_id}&adjustment=SPLITS",
            headers=trader,
        )
        .json()
    )
    retail, bank = compare["series"]
    assert retail["adjustment"] == bank["adjustment"] == "SPLITS"
    assert len(retail["adjusted_as_of"]["corporate_action_ids"]) == 2
    assert retail["items"] == days(world, trader, "SIMRETAIL", "&adjustment=SPLITS")["items"]
    assert bank["items"] == days(world, trader, "SIMBANK")["items"]


def test_the_quote_today_is_not_restated(world: dict[str, Any], trader: dict[str, str]) -> None:
    master = world["master"]
    retail = master.by_symbol("SIM", "SIMRETAIL")
    quote = (
        world["client"]
        .get(f"/v1/markets/quotes?instrument_ids={retail.instrument_id}", headers=trader)
        .json()["items"][0]
    )
    generated = SyntheticMarket().quote(
        retail, master.profile(retail.instrument_id), now=world["clock"]()
    )
    assert generated is not None and D(quote["last"]) == generated.last


def test_an_action_with_an_ex_date_still_ahead_is_not_applied_until_that_day(
    clock: Any, verifier: Any, trader: dict[str, str]
) -> None:
    """Asked the day before the bonus issue of 2025, the adjusted view is in the shares of
    that day: only the split of 2024 is applied, and the newest candle is the price as
    traded. From the ex-date on, the bonus issue is applied too and the hash is another."""
    master = load_seed()
    retail = master.by_symbol("SIM", "SIMRETAIL")
    assert retail is not None

    def view(now: datetime, mode: str) -> dict[str, Any]:
        moved = type(clock)(now)
        app = create_app(
            token_verifier=verifier, master=master, clock=moved,
            feeds={models.DataSource.SYNTHETIC: SyntheticFeed(master, clock=moved)},
        )  # fmt: skip
        response = TestClient(app).get(
            f"{URL}?instrument_id={retail.instrument_id}&interval=1d"
            f"&from=2024-07-08T00:00:00Z&to=2025-09-20T00:00:00Z&limit=500{mode}",
            headers=trader,
        )
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    eve = datetime(2025, 9, 12, 12, 0, tzinfo=UTC)
    raw, adjusted = view(eve, ""), view(eve, "&adjustment=SPLITS")
    schedule = sorted(load_schedule()[retail.instrument_id], key=lambda a: a.ex_date)
    assert adjusted["adjusted_as_of"]["corporate_action_ids"] == [schedule[0].corporate_action_id]
    assert adjusted["items"][-1] == raw["items"][-1], "it ends at the price that trades"
    first_raw, first = raw["items"][0], adjusted["items"][0]
    assert D(first["close"]) == (D(first_raw["close"]) / 2).quantize(D("0.0001"))

    day = datetime(2025, 9, 15, 12, 0, tzinfo=UTC)
    after = view(day, "&adjustment=SPLITS")
    assert after["adjusted_as_of"]["corporate_action_ids"] == [a.corporate_action_id for a in schedule]  # fmt: skip
    assert after["adjusted_as_of"]["hash"] != adjusted["adjusted_as_of"]["hash"]
    assert view(day, "")["items"][: len(raw["items"])] == raw["items"], "raw is never rewritten"
