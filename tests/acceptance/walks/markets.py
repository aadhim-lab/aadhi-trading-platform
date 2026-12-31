"""Instruments, prices, candles and news."""

from __future__ import annotations

from datetime import timedelta

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    await p.call("listConnectors", who)
    await p.call("listInstruments", who)
    await p.call("getInstrument", who, instrument_id=ws.instrument)
    await p.call("getQuotes", who, params={"instrument_ids": ws.instrument})
    until = p.market_clock().replace(microsecond=0)
    await p.call(
        "getCandles", who,
        params={"instrument_id": ws.instrument, "interval": "1m",
                "from": (until - timedelta(minutes=30)).isoformat(), "to": until.isoformat()},
    )  # fmt: skip
    await p.call(
        "getCandleSeries", who,
        params={"instrument_ids": ws.instrument, "interval": "1m",
                "from": (until - timedelta(minutes=30)).isoformat(), "to": until.isoformat()},
    )  # fmt: skip
    await p.call("listNews", who, params={"instrument_id": ws.instrument})
    await p.call("getPriceGapWatch", who)
    day = until.date()
    await p.call(
        "listSettlementPrices", who, instrument_id=ws.instrument,
        params={"from": (day - timedelta(days=7)).isoformat(), "to": day.isoformat()},
    )  # fmt: skip
    await p.call("listFinalSettlements", who, params={"instrument_ids": ws.instrument})
    await p.call("getOptionChain", who, instrument_id=ws.instrument)
    await p.call("getContractPayoff", who, instrument_id=ws.instrument)


WALK = Walk(
    order=20,
    run=walk,
    everyone={
        "listConnectors",
        "listInstruments",
        "getInstrument",
        "getQuotes",
        "getCandles",
        "getCandleSeries",
        "listNews",
        "getPriceGapWatch",
        "listSettlementPrices",
        "listFinalSettlements",
        "getOptionChain",
        "getContractPayoff",
    },
)
