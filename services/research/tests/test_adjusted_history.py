"""A split or bonus issue is not a fall in price: tests of a strategy read history restated in
today's shares and record which corporate actions the restatement was built on."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_research.backtest import ENGINE_VERSION
from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.backtest.runner import dataset_hash
from aadhi_research.strategy.sdk import Bar
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from .conftest import T0, World, make_bars
from .test_evaluations import HELD_FROM, TESTED_TO, plan, register

D = Decimal
pytestmark = [pytest.mark.req("V3-08.04"), pytest.mark.at("AT-03")]
CA_1, CA_2 = new_id("corporate_action"), new_id("corporate_action")
EX_DATE = T0 + timedelta(days=400)


def as_traded(bars: list[Bar], ex_date: datetime = EX_DATE, factor: int = 2) -> list[Bar]:
    """The same company before a ``factor``-for-one split: older candles in the old shares,
    so the price as it traded falls to one part in ``factor`` on the ex-date."""
    return [
        Bar(b.start, b.open * factor, b.high * factor, b.low * factor, b.close * factor, b.volume / factor)
        if b.start < ex_date else b
        for b in bars
    ]  # fmt: skip


def split_share(world: World) -> str:
    instrument = world.market.add("SIMSPLIT", as_traded(make_bars(900)))
    world.market.splits[instrument] = [(EX_DATE, D(2))]
    return instrument


def test_a_split_is_not_read_as_a_crash(world: World) -> None:
    """Two shares with the same true history, one of which split two for one. The test of
    the strategy comes out the same for both, to the last figure."""
    version = world.ready()
    plain = world.backtest(version)
    instrument = split_share(world)
    split = world.backtest(version, instrument_ids=[instrument])
    assert plain["status"] == split["status"] == "SUCCEEDED"
    assert split["in_sample"] == plain["in_sample"]
    assert split["engine_version"] == ENGINE_VERSION == "backtest-engine@1.2.0"
    # The run says what its prices were restated for, and its data fingerprint covers that.
    assert (
        split["price_adjustment"] == "SPLITS"
        and split["corporate_action_ids"] == world.market.action_ids[instrument]
    )
    assert plain["price_adjustment"] == "SPLITS" and plain["corporate_action_ids"] == []
    assert split["dataset_hash"] != plain["dataset_hash"]
    trades = world.client.get(f"/v1/backtests/{split['backtest_id']}/trades", headers=world.headers(key=None)).json()  # fmt: skip
    assert (
        trades["price_adjustment"] == "SPLITS"
        and trades["corporate_action_ids"] == world.market.action_ids[instrument]
    )


def test_read_as_traded_the_same_share_would_show_a_fall_that_never_happened(world: World) -> None:
    """What this guards against: without the corporate action on record the fall is in the data."""
    version = world.ready()
    unrecorded = world.market.add("SIMRAW", as_traded(make_bars(900)))
    wrong = world.backtest(version, instrument_ids=[unrecorded])
    right = world.backtest(version, instrument_ids=[split_share(world)])
    assert wrong["in_sample"] != right["in_sample"]
    assert D(wrong["in_sample"]["benchmark_return_pct"]) < D(right["in_sample"]["benchmark_return_pct"]) - 40  # fmt: skip


def test_a_share_without_corporate_actions_keeps_the_data_fingerprint_it_had(world: World) -> None:
    """Earlier results stay reproducible: for such a share the restated prices are the prices
    as they traded, and the fingerprint is worked out exactly as before."""
    done = world.backtest(world.ready())
    start, end = datetime.fromisoformat("2023-01-02T00:00:00+00:00"), datetime.fromisoformat("2025-06-20T00:00:00+00:00")  # fmt: skip
    read = [b for b in world.market.history[world.instrument] if start <= b.start < end]
    before = dataset_hash({world.instrument: read}, "1d", {world.instrument: "SYNTHETIC"})
    assert done["dataset_hash"] == before
    assert (
        dataset_hash({world.instrument: read}, "1d", {world.instrument: "SYNTHETIC"}, {}) == before
    )
    assert dataset_hash({world.instrument: read}, "1d", {world.instrument: "SYNTHETIC"}, {world.instrument: "a" * 64}) != before  # fmt: skip


def test_a_corrected_corporate_action_changes_the_data_fingerprint(world: World) -> None:
    version = world.ready()
    instrument = split_share(world)
    first = world.backtest(version, instrument_ids=[instrument])
    again = world.backtest(version, instrument_ids=[instrument])
    assert (
        again["dataset_hash"] == first["dataset_hash"]
        and again["result_hash"] == first["result_hash"]
    )
    world.market.splits[instrument] = [
        (EX_DATE + timedelta(days=1), D(2))
    ]  # the ex-date is corrected
    later = world.backtest(version, instrument_ids=[instrument])
    assert later["dataset_hash"] != first["dataset_hash"]


def test_a_locked_evaluation_reads_restated_prices_too(world: World) -> None:
    instrument = split_share(world)
    world.market.splits[instrument] = [(datetime.fromisoformat(HELD_FROM.replace("Z", "+00:00")) + timedelta(days=20), D(2))]  # fmt: skip
    world.market.history[instrument] = as_traded(
        make_bars(900), world.market.splits[instrument][0][0]
    )
    strategy_id = world.strategy()["strategy_id"]
    version = str(world.version(strategy_id)["strategy_version_id"])
    assert (
        world.backtest(version, to=TESTED_TO, instrument_ids=[instrument])["status"] == "SUCCEEDED"
    )
    split = register(world, plan(version))
    # The same strategy on the share that never split, in a workspace of its own.
    assert split["status"] in {"FAILED", "AWAITING_SIGN_OFF"}, split
    assert (
        split["price_adjustment"] == "SPLITS"
        and split["corporate_action_ids"] == world.market.action_ids[instrument]
    )
    assert split["engine_version"] == ENGINE_VERSION
    # A split inside the held-out months did not cost the market baseline half its value.
    assert D(split["baseline_value"]) > -40


# -- the price source over HTTP ---------------------------------------------------------------


def _page(items: list[models.Candle], following: str | None, **extra: Any) -> dict[str, Any]:
    return {"instrument_id": new_id("instrument"), "interval": "1d", "data_source": "SYNTHETIC",
            "items": [c.to_wire() for c in items], "next_cursor": following} | extra  # fmt: skip


def _source(pages: list[dict[str, Any]], asked: list[dict[str, str]]) -> HttpMarketData:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, json=pages[len(asked) - 1])

    return HttpMarketData("http://data.test", transport=httpx.MockTransport(answer))


def _candles(count: int) -> list[models.Candle]:
    return [models.Candle(start=b.start, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume) for b in make_bars(count)]  # fmt: skip


async def test_the_price_source_asks_for_split_adjusted_history_and_keeps_what_it_was_built_on() -> None:  # fmt: skip
    candles, asked = _candles(4), []
    basis = {"corporate_action_ids": [CA_1, CA_2], "hash": "b" * 64}
    source = _source(
        [_page(candles[:2], "2", adjustment="SPLITS", adjusted_as_of=basis),
         _page(candles[2:], None, adjustment="SPLITS", adjusted_as_of=basis)], asked,
    )  # fmt: skip
    history = await source.adjusted_history("token", "ins", models.CandleInterval.field_1d, candles[0].start, candles[-1].start)  # fmt: skip
    assert history.candles == candles and history.source is models.DataSource.SYNTHETIC
    assert history.corporate_action_ids == (CA_1, CA_2) and history.adjustment_hash == "b" * 64
    assert [a.get("adjustment") for a in asked] == ["SPLITS", "SPLITS"]
    # Reading prices as they traded asks for nothing new.
    asked.clear()
    plain = _source([_page(candles, None, adjustment="NONE", adjusted_as_of=None)], asked)
    await plain.candles("token", "ins", models.CandleInterval.field_1d, candles[0].start, candles[-1].start)  # fmt: skip
    assert "adjustment" not in asked[0]


@pytest.mark.parametrize(
    "pages",
    [
        # An answer that does not say it is adjusted, as from a data service before the change.
        [_page(_candles(2), None)],
        [_page(_candles(2), None, adjustment="NONE", adjusted_as_of=None)],
        [_page(_candles(2), None, adjustment="SPLITS", adjusted_as_of=None)],
        # A corporate action was recorded between two pages, so they are in different shares.
        [_page(_candles(2), "2", adjustment="SPLITS", adjusted_as_of={"corporate_action_ids": [], "hash": "a" * 64}),
         _page(_candles(2), None, adjustment="SPLITS", adjusted_as_of={"corporate_action_ids": [CA_1], "hash": "b" * 64})],
    ],
)  # fmt: skip
async def test_a_test_never_runs_on_history_that_is_not_clearly_adjusted(pages: list[dict[str, Any]]) -> None:  # fmt: skip
    source = _source(pages, [])
    with pytest.raises(ApiError) as refused:
        await source.adjusted_history("token", "ins", models.CandleInterval.field_1d, T0, T0 + timedelta(days=9))  # fmt: skip
    assert refused.value.status == 503
