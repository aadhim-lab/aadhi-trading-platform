"""AT-17.05, feed split: when two sources disagree about a price, the instrument is flagged
and nothing new can be traded on it until they agree again.

The data service runs with the platform and compares its simulated feed with a second
source. The test moves the second source and looks at what a person is shown, what the
service publishes, and what risk, asking the data service itself, then decides.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

pytestmark = [pytest.mark.at("AT-17"), pytest.mark.req("V3-07.04", "V3-05.09", "V3-11.09")]


@pytest.mark.scenario("AT-17.05")
async def test_when_two_feeds_disagree_the_instrument_is_flagged_and_its_orders_blocked(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    found = await p.call("listInstruments", ws.manager, params={"q": "ETHINR", "venue": "SIM"})
    other = found["items"][0]["instrument_id"]
    assert other != ws.instrument

    async def shown(instrument: str) -> dict[str, Any]:
        page = await p.call("getQuotes", ws.manager, params={"instrument_ids": instrument})
        return page["items"][0]  # type: ignore[no-any-return]

    def said() -> list[str]:
        events = p.apps["data"].state.event_sink.events("market.quality/v1")
        return [e.to_wire()["payload"]["kind"] for e in events if e.partition_key == ws.instrument]

    connectors = (await p.call("listConnectors", ws.manager))["items"]
    assert next(c for c in connectors if c["venue"] == "SIM")["cross_checked"] is True
    assert (await ws.reserve())["outcome"] == "APPROVED"
    priced = await ws.intent()
    assert (await shown(ws.instrument))["disputed"] is False and said() == []

    # The second source now says 3% more than the first.
    p.second_feed.move(ws.instrument, Decimal("1.03"))
    p.advance(seconds=1)
    refused = await ws.reserve(limit_price=priced["limit_price"])
    assert refused["outcome"] == "REJECTED", refused["checks"]
    assert "STALE_DATA" in refused["reason_codes"] and refused["reservation"] is None
    quote = await shown(ws.instrument)
    assert quote["disputed"] is True and quote["stale"] is True
    assert Decimal(quote["last"]) > 0, "the price is still shown, marked, not hidden"
    assert said() == ["FEED_DISAGREEMENT"]

    # Only that instrument. A clean account, because the first holds an approval already.
    affected, ws.instrument = ws.instrument, other
    healthy = await ws.reserve(account_id=await ws.another_account())
    assert healthy["outcome"] == "APPROVED", healthy["checks"]
    assert (await shown(other))["disputed"] is False
    ws.instrument = affected

    # One agreeing comparison is not enough to trade again; three in a row are.
    p.second_feed.move(ws.instrument, Decimal(1))
    p.advance(seconds=1)
    early = await ws.reserve()
    assert early["outcome"] == "REJECTED" and "STALE_DATA" in early["reason_codes"]
    for _ in range(3):
        p.advance(seconds=1)
        await shown(ws.instrument)
    assert said() == ["FEED_DISAGREEMENT", "FEEDS_AGREE_AGAIN"]
    assert (await shown(ws.instrument))["disputed"] is False
    back = await ws.reserve()
    assert back["outcome"] == "APPROVED", back["checks"]
