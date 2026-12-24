"""Market regimes and correlations (VORO, WP-10)."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    described = await ws.platform.call(
        "getMarketContext", ws.manager,
        params={"instrument_ids": ws.instrument, "interval": "1m", "bars": 31},
    )  # fmt: skip
    assert described["instruments"][0]["data_version"], described


WALK = Walk(
    order=21,
    run=walk,
    # A description of market data the person may already see.
    everyone={"getMarketContext"},
)
