"""Two bots on a strategy version of their own, under an approved mandate. One is
started and stopped; no candle closes meanwhile, so neither sends an order."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    templates = await p.call("listStrategyTemplates", who)
    template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
    version = await ws.strategy_version(template["spec"], template["kind"], "Trend for a bot")
    mandate = await ws.mandate(version)
    bots = [await ws.bot(version, mandate, name) for name in ("Trend bot", "Trend bot, second")]
    ws.twins[bots[0]] = bots[1]
    await p.call("listBots", who)
    await p.call("getBotTrackRecord", who)
    await p.call("getBot", who, bot_id=bots[0])
    for action in ("start", "stop"):
        await p.call("controlBot", who, bot_id=bots[0], action=action)


WALK = Walk(
    order=80,
    run=walk,
    # Bots are listed for the accounts the person may see, and so is their track record.
    everyone={"listBots", "getBotTrackRecord"},
)
