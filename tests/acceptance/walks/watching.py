"""Watchlists and price alerts. One of each is kept, so there is something for the
isolation tests to fail to reach. The alert's level is far from the market: it must
not fire while those tests compare what is stored."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    for name in ("Morning", "Spare"):
        watchlist = await p.call(
            "createWatchlist", who, json={"name": name, "instrument_ids": [ws.instrument]}
        )
    ws.own(watchlist["watchlist_id"], account=False)
    await p.call("deleteWatchlist", who, watchlist_id=watchlist["watchlist_id"])
    kept = (await p.call("listWatchlists", who))["items"][0]["watchlist_id"]
    ws.own(kept, account=False)
    await p.call("getWatchlist", who, watchlist_id=kept)
    await p.call(
        "replaceWatchlist", who, watchlist_id=kept,
        json={"name": "Evening", "instrument_ids": []}, headers={"If-Match": '"1"'},
    )  # fmt: skip
    level = {"instrument_id": ws.instrument, "condition": "ABOVE", "price": "900000000000"}
    for _ in range(2):
        alert = await p.call("createPriceAlert", who, json=level)
    ws.own(alert["price_alert_id"], account=False)
    await p.call("deletePriceAlert", who, price_alert_id=alert["price_alert_id"])
    kept = (await p.call("listPriceAlerts", who))["items"][0]["price_alert_id"]
    ws.own(kept, account=False)
    await p.call("getPriceAlert", who, price_alert_id=kept)
    await p.call("rearmPriceAlert", who, price_alert_id=kept)


WALK = Walk(
    order=30,
    run=walk,
    # They belong to the person. Someone else's answers 404.
    everyone={"listWatchlists", "createWatchlist", "listPriceAlerts", "createPriceAlert"},
)
