"""AT-05.09: an order for the day does not outlive its trading day.

All services run together. The clock of the market is moved; the instruments, their trading
calendars and their prices are the data service's own.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from .._platform import Platform, Workspace


def _to(p: Platform, moment: datetime) -> None:
    p.advance(seconds=(moment - p.market_clock()).total_seconds())


def _monday(p: Platform) -> datetime:
    """Midnight UTC of the next Monday, at least a day ahead."""
    today = p.market_clock().replace(hour=0, minute=0, second=0, microsecond=0)
    return today + timedelta(days=(7 - today.weekday()) or 7)


class Desk:
    def __init__(self, ws: Workspace) -> None:
        self.ws, self.p = ws, ws.platform

    async def rest(self, instrument: str, tif: str) -> str:
        """An order one percent below the market, which waits at the venue."""
        self.ws.instrument = instrument
        found = await self.p.call(
            "getQuotes", self.ws.manager, params={"instrument_ids": instrument}
        )
        terms = await self.p.call("getInstrument", self.ws.manager, instrument_id=instrument)
        tick = Decimal(terms["tick_size"])
        price = Decimal(found["items"][0]["bid"]) * Decimal("0.99") // tick * tick
        placed = await self.p.call(
            "submitOrder",
            self.ws.manager,
            json=await self.ws.order(type="LIMIT", limit_price=str(price), time_in_force=tif),
        )
        assert placed["state"] == "WORKING", placed
        return str(placed["order_id"])

    async def seen(self, *order_ids: str) -> list[tuple[str, str]]:
        orders = [await self.p.call("getOrder", self.ws.manager, order_id=i) for i in order_ids]
        return [(o["state"], o["filled_quantity"]) for o in orders]

    def held(self) -> int:
        """How many reservations the risk service still holds for the account."""
        [(count,)] = self.p.sql(
            "SELECT count(*) FROM risk.reservations WHERE account_id = %s "
            "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
            [self.ws.account],
        )
        return int(count)


async def _instrument(p: Platform, ws: Workspace, symbol: str) -> dict[str, Any]:
    found = await p.call("listInstruments", ws.manager, params={"q": symbol, "venue": "SIM"})
    return next(i for i in found["items"] if i["symbol"] == symbol)


@pytest.mark.scenario("AT-05.09")
@pytest.mark.req("V3-10.02")
async def test_an_order_for_the_day_ends_with_its_trading_day(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, desk = platform, organisation, Desk(organisation)
    share = await _instrument(p, ws, "SIMBANK")
    coin = await _instrument(p, ws, "BTCINR")
    assert (share["calendar"], coin["calendar"]) == ("XSIM", "24x7")
    monday = _monday(p)
    _to(p, monday + timedelta(hours=9, minutes=59))  # 15:29 in India, a minute to the close
    day, kept = await desk.rest(share["instrument_id"], "DAY"), await desk.rest(share["instrument_id"], "GTC")  # fmt: skip
    crypto = await desk.rest(coin["instrument_id"], "DAY")
    await p.deliver()
    assert await desk.seen(day, kept, crypto) == [("WORKING", "0")] * 3 and desk.held() == 3

    _to(p, monday + timedelta(hours=10))
    await p.deliver()
    assert await desk.seen(day, kept, crypto) == [("EXPIRED", "0"), ("WORKING", "0"), ("WORKING", "0")]  # fmt: skip
    assert desk.held() == 2

    _to(p, monday + timedelta(days=1))  # midnight UTC: the day of a market that never closes
    await p.deliver()
    assert await desk.seen(crypto) == [("EXPIRED", "0")] and desk.held() == 1

    # The next morning both prices fall to where the orders had waited: only the order that
    # was good until cancelled trades.
    for instrument in (share, coin):
        p.feed.move(instrument["instrument_id"], Decimal("0.8"))
    _to(p, monday + timedelta(days=1, hours=4))
    await p.deliver()
    states = await desk.seen(day, kept, crypto)
    assert [state for state, _ in states] == ["EXPIRED", "FILLED", "EXPIRED"], states
    await p.deliver()
    assert desk.held() == 0
