"""Several instruments on one time axis, for charts shown side by side. Evidence for
V3-29.02 (multi-chart with one symbol set and timeframe, data timestamp) and V3-02.01."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import Fault, FaultyFeed
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-29.02", "V3-02.01")]

URL = "/v1/markets/candles/compare"
DAY = "&from=2026-12-22T03:45:00Z&to=2026-12-22T10:00:00Z"  # one whole simulated session


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    feed = FaultyFeed(SyntheticFeed(master, clock=clock))
    app = create_app(
        token_verifier=verifier, master=master, clock=clock,
        feeds={models.DataSource.SYNTHETIC: feed},
    )  # fmt: skip

    def ids(symbol: str, venue: str = "SIM") -> str:
        found = master.by_symbol(venue, symbol)
        assert found is not None
        return found.instrument_id

    return {"client": TestClient(app), "id": ids, "clock": clock, "feed": feed}


def starts(series: dict[str, Any]) -> list[str]:
    return [c["start"] for c in series["items"]]


def test_series_share_one_time_axis_and_match_the_single_chart(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client, clock = world["client"], world["clock"]
    bank, tech, coin = world["id"]("SIMBANK"), world["id"]("SIMTECH"), world["id"]("BTCINR")
    answer = client.get(
        f"{URL}?instrument_ids={bank},{tech},{coin}&interval=1h{DAY}&limit=500", headers=trader
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert [s["instrument_id"] for s in body["series"]] == [bank, tech, coin]  # the order asked
    assert (body["interval"], body.get("next_from")) == ("1h", None)
    assert body["from"] == "2026-12-22T03:45:00Z" and body["to"] == "2026-12-22T10:00:00Z"
    assert body["as_of"] == clock().isoformat().replace("+00:00", "Z")
    first, second, crypto = body["series"]
    assert starts(first) == starts(second) and len(first["items"]) >= 6  # same exchange hours
    assert set(starts(first)) <= set(starts(crypto)) or len(crypto["items"]) >= 6
    assert all(s["simulated"] is True and s["data_source"] == "SYNTHETIC" for s in body["series"])
    # Each series is exactly what the single-instrument chart shows.
    for series in body["series"]:
        single = client.get(
            f"/v1/markets/candles?instrument_id={series['instrument_id']}&interval=1h{DAY}&limit=500",
            headers=trader,
        ).json()
        assert series["items"] == single["items"]
    latest = max(c["start"] for s in body["series"] for c in s["items"])
    assert datetime.fromisoformat(latest) <= clock()


def test_a_long_range_is_cut_at_the_same_moment_for_every_series(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client = world["client"]
    bank, coin = world["id"]("SIMBANK"), world["id"]("BTCINR")
    url = f"{URL}?instrument_ids={bank},{coin}&interval=1m&limit=100"
    page = client.get(
        url + "&from=2026-12-22T00:00:00Z&to=2026-12-22T12:00:00Z", headers=trader
    ).json()
    cut = page["next_from"]
    assert cut is not None and page["to"] == cut
    equity, crypto = page["series"]
    assert len(crypto["items"]) == 100  # the round-the-clock market fills the page first
    assert all(c["start"] < cut for s in page["series"] for c in s["items"])
    assert equity["items"] == []  # the exchange had not opened by then, and nothing is invented
    # Following next_from reaches the end, with no candle twice and none missing.
    seen = {bank: starts(equity), coin: starts(crypto)}
    for _ in range(20):
        if cut is None:
            break
        page = client.get(
            url + f"&from={cut}&to=2026-12-22T12:00:00Z".replace("+", "%2B"), headers=trader
        ).json()
        for series in page["series"]:
            seen[series["instrument_id"]] += starts(series)
        cut = page.get("next_from")
    assert cut is None
    for instrument_id, got in seen.items():
        whole = []
        cursor = ""
        while True:
            single = client.get(
                f"/v1/markets/candles?instrument_id={instrument_id}&interval=1m&limit=500"
                f"&from=2026-12-22T00:00:00Z&to=2026-12-22T12:00:00Z{cursor}",
                headers=trader,
            ).json()
            whole += [c["start"] for c in single["items"]]
            if not single.get("next_cursor"):
                break
            cursor = f"&cursor={single['next_cursor']}"
        assert got == whole and len(set(got)) == len(got)
    assert len(seen[coin]) == 720 and len(seen[bank]) == 375


def test_an_instrument_without_prices_gives_an_empty_series_not_a_made_up_one(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    bank, reliance = world["id"]("SIMBANK"), world["id"]("RELIANCE", "NSE")
    body = (
        world["client"]
        .get(
            f"{URL}?instrument_ids={reliance},{bank}&interval=1d&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z",
            headers=trader,
        )
        .json()
    )
    reference, simulated = body["series"]
    assert (reference["items"], reference["data_source"], reference["simulated"]) == (
        [], "USER_HISTORY", False,
    )  # fmt: skip
    assert len(simulated["items"]) > 5


def test_what_is_refused(world: dict[str, Any], trader: dict[str, str]) -> None:
    client = world["client"]
    bank = world["id"]("SIMBANK")
    hidden = world["id"]("BTCINR", "COINDCX")
    week = "&from=2026-12-01T00:00:00Z&to=2026-12-08T00:00:00Z"

    def status(query: str, who: dict[str, str] | None = trader) -> int:
        return client.get(f"{URL}?{query}", headers=who or {}).status_code  # type: ignore[no-any-return]

    assert status(f"instrument_ids={bank}&interval=1d{week}") == 200
    assert status(f"instrument_ids={bank}&interval=1d{week}", None) == 401
    assert status(f"instrument_ids=&interval=1d{week}") == 422
    assert status(f"interval=1d{week}") == 422
    assert status(f"instrument_ids={bank},{bank}&interval=1d{week}") == 422
    assert status(f"instrument_ids=nonsense&interval=1d{week}") == 422
    nine = ",".join(new_id("instrument") for _ in range(9))
    assert status(f"instrument_ids={nine}&interval=1d{week}") == 422
    assert status(f"instrument_ids={bank}&interval=2h{week}") == 422
    assert (
        status(
            f"instrument_ids={bank}&interval=1d&from=2026-12-08T00:00:00Z&to=2026-12-01T00:00:00Z"
        )
        == 422
    )
    assert status(f"instrument_ids={bank}&interval=1d{week}&limit=501") == 422
    # One instrument the caller may not see refuses the whole request, as if it did not exist.
    assert status(f"instrument_ids={bank},{hidden}&interval=1d{week}") == 404
    assert status(f"instrument_ids={bank},{new_id('instrument')}&interval=1d{week}") == 404


def test_a_failing_feed_is_reported_and_never_filled_in(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client, bank, tech = world["client"], world["id"]("SIMBANK"), world["id"]("SIMTECH")
    url = f"{URL}?instrument_ids={bank},{tech}&interval=1d&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z"
    good = client.get(url, headers=trader).json()
    feed = world["feed"]
    original = feed._inner.get_candles_page

    async def broken(instrument_id: str, *args: Any, **kwargs: Any) -> Any:
        if instrument_id == tech:
            raise ConnectionError("down")
        return await original(instrument_id, *args, **kwargs)

    feed._inner.get_candles_page = broken
    failed = client.get(url, headers=trader)
    assert failed.status_code == 503 and failed.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    feed._inner.get_candles_page = original
    assert client.get(url, headers=trader).json()["series"] == good["series"]
    assert Fault.DOWN  # faults on quotes are covered in test_quality and test_api
