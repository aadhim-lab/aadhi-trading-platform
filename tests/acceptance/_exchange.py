"""CoinDCX on the other side of the wire, for the acceptance tests.

The real adapter asks and reads; only the exchange is stood in, with the answers its public
API documents. Its prices are those of the simulated coin of the same name times a factor of
its own, so that they move, never close and differ from the simulated market's. No test
reaches the network.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from aadhi_adapter_coindcx import VENUE, CoinDCXFeed
from aadhi_contracts import models

_FACTOR = Decimal("1.25")
_PAIRS = {
    "BTCINR": "I-BTC_INR", "ETHINR": "I-ETH_INR", "SOLINR": "I-SOL_INR", "XRPINR": "I-XRP_INR",
}  # fmt: skip


class Exchange:
    def __init__(self, market: Any, master: Any) -> None:
        self._market = market
        self._master = master
        self._like = {i.symbol: i for i in master.all() if i.venue == "SIM" and i.symbol in _PAIRS}
        self.jump = Decimal(1)
        """How many times yesterday's level the ticker is at. Finished candles do not move."""
        self.down = False
        self.asked: list[httpx.Request] = []

    def instrument(self, symbol: str) -> models.Instrument:
        """The record of the exchange's own market."""
        found: models.Instrument = next(
            i for i in self._master.all() if (i.venue, i.symbol) == (VENUE, symbol)
        )
        return found

    def feed(self, clock: Callable[[], datetime]) -> CoinDCXFeed:
        return CoinDCXFeed(
            [i for i in self._master.all() if i.venue == VENUE], clock=clock,
            client=httpx.AsyncClient(transport=httpx.MockTransport(self._answer)),
        )  # fmt: skip

    @staticmethod
    def _at(price: Decimal, jump: Decimal = Decimal(1)) -> str:
        return format((price * _FACTOR * jump).quantize(Decimal("0.01")), "f")

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.down:
            return httpx.Response(503)
        path, asked = request.url.path, request.url.params
        if path == "/exchange/v1/markets_details":
            return httpx.Response(
                200, json=[{"symbol": s, "pair": p, "status": "active"} for s, p in _PAIRS.items()]
            )
        if path == "/exchange/ticker":
            ids = {i.instrument_id: s for s, i in self._like.items()}
            quotes = await self._market.get_quotes(list(ids))
            return httpx.Response(200, json=[
                {"market": ids[q.instrument_id], "last_price": self._at(q.last, self.jump), "bid": self._at(q.bid, self.jump),
                 "ask": self._at(q.ask, self.jump), "volume": "12.5", "timestamp": int(q.as_of.timestamp())}
                for q in quotes
            ])  # fmt: skip
        assert path == "/market_data/candles", path
        symbol = next(s for s, pair in _PAIRS.items() if pair == asked["pair"])
        begin, end = (
            datetime.fromtimestamp(int(asked[k]) / 1000, UTC) for k in ("startTime", "endTime")
        )
        candles, _ = await self._market.get_candles_page(
            self._like[symbol].instrument_id, models.CandleInterval(asked["interval"]), begin, end,
            limit=int(asked["limit"]),
        )  # fmt: skip
        # The exchange answers newest first, with plain JSON numbers.
        rows = [
            "{" + ",".join(f'"{k}":{self._at(getattr(c, k))}' for k in ("open", "high", "low", "close"))
            + f',"volume":{c.volume:f},"time":{int(c.start.timestamp() * 1000)}' + "}"
            for c in reversed(candles)
        ]  # fmt: skip
        return httpx.Response(200, content=("[" + ",".join(rows) + "]").encode())
