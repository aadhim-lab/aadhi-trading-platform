"""Two sources for one price. Evidence for V3-07.04 (a broken feed is caught and marked)
and AT-17.05 (when two feeds disagree the instrument is flagged and cannot be traded on)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.market import MarketService
from aadhi_data.quality import QualityMonitor
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import FeedDown
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-07.04"), pytest.mark.at("AT-17")]

T0 = datetime(2026, 12, 23, 6, 0, 0, tzinfo=UTC)
INSTRUMENT = new_id("instrument")


def quote(seconds: float, price: str | Decimal = "100.00", **changes: object) -> models.Quote:
    price = Decimal(price)
    base = {
        "instrument_id": INSTRUMENT, "bid": None, "ask": None, "last": price, "currency": "INR",
        "as_of": T0 + timedelta(seconds=seconds), "received_at": T0 + timedelta(seconds=seconds),
        "stale": False, "data_source": "SYNTHETIC", "sequence": int(seconds * 10),
    }  # fmt: skip
    return models.Quote.model_validate(base | changes)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class Pair:
    """A monitor fed by two sources, one second apart per step."""

    def __init__(self) -> None:
        self.issues: list[models.DataQualityIssue] = []
        self.published: list[models.Quote] = []
        self.monitor = QualityMonitor(on_issue=self.issues.append, on_quote=self.published.append)
        self.t = 0.0

    def step(self, ours: str, theirs: str | None) -> models.Quote:
        self.t += 1
        self.monitor.observe(quote(self.t, ours), now=at(self.t))
        if theirs is not None:
            self.monitor.compare(quote(self.t, theirs), now=at(self.t))
        served = self.monitor.latest(INSTRUMENT, now=at(self.t))
        assert served is not None
        return served

    @property
    def kinds(self) -> list[str]:
        return [issue.kind.value for issue in self.issues]


def test_one_disagreement_flags_the_instrument_and_three_agreements_clear_it() -> None:
    pair = Pair()
    calm = pair.step("100.00", "100.90")  # inside the 1% limit
    assert (calm.stale, calm.disputed) == (False, False) and pair.kinds == []

    split = pair.step("100.00", "102.00")
    assert (split.stale, split.disputed) == (True, True)
    assert pair.kinds == ["FEED_DISAGREEMENT"]
    assert "100.00" in (pair.issues[0].detail or "") and "102.00" in (pair.issues[0].detail or "")
    assert pair.monitor.disputed(INSTRUMENT)

    pair.step("100.00", "103.00")
    # What is published from then on says the same as what is served.
    assert pair.published[-1].disputed is True and pair.published[-1].stale is True
    assert pair.kinds == ["FEED_DISAGREEMENT"]  # said once per episode
    for _ in range(2):
        assert pair.step("100.00", "100.10").disputed is True
    assert pair.step("100.00", "104.00").disputed is True  # the count starts again
    for _ in range(2):
        assert pair.step("100.00", "100.10").disputed is True
    clear = pair.step("100.00", "100.10")
    assert (clear.stale, clear.disputed) == (False, False)
    assert pair.kinds == ["FEED_DISAGREEMENT", "FEEDS_AGREE_AGAIN"]
    after = pair.step("100.00", "100.10")
    assert after.disputed is False and pair.published[-1].stale is False


def test_a_silent_or_useless_second_source_neither_flags_nor_clears() -> None:
    pair = Pair()
    monitor = pair.monitor
    pair.step("100.00", None)
    for useless in (
        quote(pair.t - 30, "150.00"),  # old
        quote(pair.t + 30, "150.00"),  # ahead of the clock
        quote(pair.t, "100.00", last=None),  # no price
        quote(pair.t, "100.00", last=Decimal("-5")),
        quote(pair.t, "150.00", instrument_id=new_id("instrument")),  # not held here
    ):
        monitor.compare(useless, now=at(pair.t))
    assert pair.kinds == [] and not monitor.disputed(INSTRUMENT)

    assert pair.step("100.00", "150.00").disputed is True
    for _ in range(10):  # the second source goes quiet: nothing clears
        assert pair.step("100.00", None).disputed is True
    same = quote(pair.t + 1, "100.00")
    pair.t += 1
    monitor.observe(quote(pair.t, "100.00"), now=at(pair.t))
    for _ in range(5):  # one agreeing quote repeated is one agreement, not five
        monitor.compare(same, now=at(pair.t))
    assert monitor.disputed(INSTRUMENT)
    # Our own price going old is no agreement either.
    monitor.compare(quote(pair.t + 20, "100.00"), now=at(pair.t + 20))
    assert monitor.disputed(INSTRUMENT) and pair.kinds == ["FEED_DISAGREEMENT"]


@given(
    ours=st.decimals(min_value="0.01", max_value="10000000", places=2),
    ratio=st.decimals(min_value="-0.5", max_value="0.5", places=4),
)
def test_the_limit_is_exact_and_the_same_from_either_side(ours: Decimal, ratio: Decimal) -> None:
    theirs = (ours * (1 + ratio)).quantize(Decimal("0.01"))
    if theirs <= 0:
        return
    expected = abs(ours - theirs) > min(ours, theirs) * Decimal("0.01")
    for a, b in ((ours, theirs), (theirs, ours)):
        monitor = QualityMonitor()
        monitor.observe(quote(1, a), now=at(1))
        monitor.compare(quote(1, b), now=at(1))
        assert monitor.disputed(INSTRUMENT) is expected


class Second:
    """A second source: the same simulated market, moved or broken on request."""

    def __init__(self, inner: SyntheticFeed) -> None:
        self.inner, self.down, self.calls = inner, False, 0
        self.factor: dict[str, Decimal] = {}

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]:
        self.calls += 1
        if self.down:
            raise FeedDown("down")
        quotes = await self.inner.get_quotes(instrument_ids)
        return [
            q.model_copy(
                update={
                    n: getattr(q, n) * self.factor.get(q.instrument_id, Decimal(1))
                    for n in ("bid", "ask", "last")
                    if getattr(q, n) is not None
                }
            )
            for q in quotes
        ]


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    second = Second(SyntheticFeed(master, clock=clock))
    app = create_app(
        token_verifier=verifier, master=master, clock=clock,
        feeds={models.DataSource.SYNTHETIC: SyntheticFeed(master, clock=clock)},
        check_feeds={models.DataSource.SYNTHETIC: second},
    )  # fmt: skip

    def sim(symbol: str) -> str:
        found = master.by_symbol("SIM", symbol)
        assert found is not None
        return found.instrument_id

    return {"client": TestClient(app), "app": app, "second": second, "sim": sim, "clock": clock}


def test_a_disputed_instrument_is_served_flagged_and_the_others_are_not(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client, second, clock = world["client"], world["second"], world["clock"]
    btc, eth = world["sim"]("BTCINR"), world["sim"]("ETHINR")

    def quotes() -> dict[str, dict[str, Any]]:
        clock.advance(seconds=1)
        page = client.get(f"/v1/markets/quotes?instrument_ids={btc},{eth}", headers=trader)
        assert page.status_code == 200, page.text
        return {q["instrument_id"]: q for q in page.json()["items"]}

    def issues() -> list[tuple[str, str]]:
        events = world["app"].state.event_sink.events("market.quality/v1")
        return [(e.to_wire()["payload"]["kind"], e.partition_key) for e in events]

    connectors = client.get("/v1/markets/connectors", headers=trader).json()["items"]
    assert [c["cross_checked"] for c in connectors if c["venue"] in ("SIM", "SIM2")] == [True, True]  # fmt: skip
    assert [c.get("cross_checked", False) for c in connectors if c["venue"] not in ("SIM", "SIM2")] == [False, False]  # fmt: skip

    first = quotes()
    assert not first[btc]["stale"] and first[btc].get("disputed") is False and issues() == []

    second.factor[btc] = Decimal("1.03")
    split = quotes()
    assert split[btc]["stale"] is True and split[btc]["disputed"] is True
    assert Decimal(split[btc]["last"]) > 0  # our own price is still shown, marked
    assert split[eth]["stale"] is False and split[eth]["disputed"] is False
    assert issues() == [("FEED_DISAGREEMENT", btc)]
    second.down = True
    assert quotes()[btc]["disputed"] is True  # a second source that is down clears nothing
    published = [
        e.to_wire()["payload"]
        for e in world["app"].state.event_sink.events("market.quote/v1")
        if e.partition_key == btc
    ]
    assert published[-1]["disputed"] is True and published[-1]["stale"] is True

    second.down = False
    second.factor.clear()
    assert [quotes()[btc]["disputed"] for _ in range(3)] == [True, True, False]
    assert issues() == [("FEED_DISAGREEMENT", btc), ("FEEDS_AGREE_AGAIN", btc)]
    assert quotes()[btc]["stale"] is False


def test_a_price_alert_does_not_fire_on_a_disputed_price(world: dict[str, Any]) -> None:
    market: MarketService = world["app"].state.market
    second, clock = world["second"], world["clock"]
    instrument = market.master.find(world["sim"]("BTCINR"))
    assert instrument is not None

    async def fresh() -> bool:
        clock.advance(seconds=1)
        return instrument.instrument_id in await market.fresh_quotes([instrument])

    assert asyncio.run(fresh()) is True
    second.factor[instrument.instrument_id] = Decimal("0.90")
    assert asyncio.run(fresh()) is False


def test_a_second_source_needs_a_first(clock: Any) -> None:
    master = load_seed()
    with pytest.raises(ValueError, match="check feed"):
        MarketService(
            master, {}, QualityMonitor(),
            check_feeds={models.DataSource.SYNTHETIC: SyntheticFeed(master, clock=clock)},
        )  # fmt: skip
