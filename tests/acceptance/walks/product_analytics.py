"""A person allows counting which screens they open."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    asked = await p.call("getProductAnalytics", who)
    assert asked["allowed"] is False
    choice = {"allowed": True, "notice_version": asked["notice_version"]}
    await p.call("setProductAnalytics", who, json=choice)
    sent = {"client": "WEB", "screens": ["HOME", "PORTFOLIO"]}
    assert (await p.call("recordProductEvents", who, json=sent))["counted"] == 2


WALK = Walk(
    order=115,
    run=walk,
    # About the caller's own choice and use. Nobody can name another person.
    everyone={"getProductAnalytics", "setProductAnalytics", "recordProductEvents"},
)
