"""The second simulated exchange: the same things, with gaps of our own making (ADR 0094)."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from aadhi_contracts import models
from aadhi_data.instruments import InstrumentMaster, SyntheticProfile, load_seed
from aadhi_data.synthetic import SyntheticFeed

pytestmark = [pytest.mark.req("V3-22.06"), pytest.mark.at("AT-06")]
START = datetime(2026, 12, 29, 4, 0, tzinfo=UTC)
MASTER = load_seed()
PAIRS = [(MASTER.by_symbol("SIM", i.symbol), i) for i in MASTER.all() if i.venue == "SIM2"]


def test_it_lists_coins_shares_and_a_fund_that_the_first_lists_too() -> None:
    assert len(PAIRS) == 7
    assert {other.asset_class.value for _, other in PAIRS} == {"CRYPTO_SPOT", "EQUITY", "ETF"}
    for one, other in PAIRS:
        assert one is not None
        profile = MASTER.profile(other.instrument_id)
        assert profile is not None and profile.mirrors == one.instrument_id
        assert (one.lot_size, one.tick_size, one.quote_currency) == (other.lot_size, other.tick_size, other.quote_currency)  # fmt: skip


@pytest.mark.parametrize("symbol", ["XRPINR", "SIMBANK"])
def test_the_two_prices_stay_close_part_now_and_then_and_meet_again(symbol: str) -> None:
    now = [START]
    feed = SyntheticFeed(MASTER, clock=lambda: now[0])
    one, other = (MASTER.by_symbol(venue, symbol) for venue in ("SIM", "SIM2"))
    assert one is not None and other is not None
    profile = MASTER.profile(other.instrument_id)
    assert profile is not None

    async def apart() -> list[Decimal]:
        out = []
        for minute in range(360):
            now[0] = START + timedelta(minutes=minute)
            a, b = await feed.get_quotes([one.instrument_id, other.instrument_id])
            assert a.last and b.last and b.bid and b.ask and b.bid < b.ask
            assert a.as_of == b.as_of
            out.append(abs(a.last - b.last) / a.last * 100)
        return out

    found = sorted(asyncio.run(apart()))
    assert found[len(found) // 2] < profile.gap_pct / 50  # next to nothing most of the time
    assert profile.gap_pct / 5 < found[-1] <= profile.gap_pct * Decimal("1.1")
    assert asyncio.run(apart())[:20] == asyncio.run(apart())[:20]  # the same for everyone


def test_a_mirror_of_something_else_is_refused() -> None:
    one, two = MASTER.by_symbol("SIM", "BTCINR"), MASTER.by_symbol("SIM2", "ETHINR")
    assert one is not None and two is not None
    base = MASTER.profile(one.instrument_id)
    assert base is not None
    wrong = replace(base, mirrors=one.instrument_id, gap_pct=Decimal(2))
    with pytest.raises(ValueError, match="not what it mirrors"):
        InstrumentMaster([one, two], {one.instrument_id: base, two.instrument_id: wrong})
    with pytest.raises(ValueError, match="gap_pct"):
        SyntheticProfile.from_seed(asdict(wrong) | {"gap_pct": "11"})


def test_real_exchanges_list_nothing_that_mirrors() -> None:
    for instrument in MASTER.all():
        profile = MASTER.profile(instrument.instrument_id)
        if instrument.data_source is not models.DataSource.SYNTHETIC:
            assert profile is None
