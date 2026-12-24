"""Market regimes, indicators, correlations and events (VORO, WP-10)."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    described = await ws.platform.call(
        "getMarketContext", ws.manager,
        params={"instrument_ids": ws.instrument, "interval": "1m", "bars": 31},
    )  # fmt: skip
    [one] = described["instruments"]
    assert one["data_version"] and all(i["value"] for i in one["indicators"]), described
    # Both event feeds were read from the market data service with the person's own token.
    feeds = {feed["feed"]: feed for feed in described["event_feeds"]}
    assert feeds["CORPORATE_ACTIONS"]["available"] is True, described
    assert feeds["NEWS"]["reason"] != "SOURCE_UNAVAILABLE", described


WALK = Walk(
    order=21,
    run=walk,
    # A description of market data the person may already see.
    everyone={"getMarketContext"},
)
