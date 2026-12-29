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
    # A grid's range from the same bars: a grid, or the reason there is none. Never a forecast.
    suggestion = await ws.platform.call(
        "suggestGridRange", ws.manager,
        params={"instrument_id": ws.instrument, "interval": "1m", "bars": 30, "amount": "100000"},
    )  # fmt: skip
    assert suggestion["suggested"] is (suggestion.get("grid") is not None), suggestion
    assert suggestion["suggested"] or suggestion["reason"], suggestion
    assert "not a forecast" in suggestion["statement"], suggestion


WALK = Walk(
    order=21,
    run=walk,
    # A description of market data the person may already see.
    everyone={"getMarketContext", "suggestGridRange"},
)
