"""A person asks for alerts by email and confirms the address with the code sent to it."""

from __future__ import annotations

import re
from email.message import EmailMessage

from aadhi_control.mailer import Mailer

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    asked = await p.call("getEmailAlerts", who)
    assert asked["available"] is True and asked["confirmed"] is False
    assert asked["address"] == who.email
    kinds = ("bot_stopped", "loss_limit", "price_reached", "daily_summary")
    assert not any(asked[kind] for kind in kinds), "nothing is sent that nobody asked for"
    choice = {**dict.fromkeys(kinds, True), "time_zone": "Asia/Kolkata"}
    await p.call("setEmailAlerts", who, json=choice)
    await p.call("sendEmailCode", who)

    # The real mailer sends what waits. Only the mail provider is replaced.
    inbox: dict[str, str] = {}

    async def provider(address: str, message: EmailMessage) -> None:
        inbox[address] = message.get_content()

    async def no_portfolio(tenant_id: str, account_id: str) -> None:
        raise AssertionError("a code says nothing about an account")

    await Mailer(p.apps["control"].state.control, provider, no_portfolio).deliver()
    found = re.search(r"Your code is (\d{6})", inbox[who.email])
    assert found, "the code went to the address the person signs in with"
    done = await p.call("confirmEmail", who, json={"code": found[1]})
    assert done["confirmed"] is True and all(done[kind] for kind in kinds)


WALK = Walk(
    order=116,
    run=walk,
    # About the caller's own address and choices. Nobody can name another person or address.
    everyone={"getEmailAlerts", "setEmailAlerts", "sendEmailCode"},
    own_code={"confirmEmail"},
)
