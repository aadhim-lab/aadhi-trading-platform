"""AT-01, the console: an organisation run by several people with separate powers."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

R = models.Role


@pytest.mark.at("AT-01")
@pytest.mark.scenario("AT-01.09")
@pytest.mark.req("V3-01.09", "V3-06.09")
async def test_people_roles_approval_and_the_audit_trail(platform: Any, organisation: Any) -> None:
    """The administrator invites a colleague and gives them one account. The manager asks
    for a mandate and cannot approve it, nor can the colleague; the risk officer can. The audit trail is whole, names each person for what they did, and cannot
    be read by the colleague; once removed, the colleague is shut out."""
    ws, p = organisation, platform
    trader = await p.member(ws.admin, R.TRADER_OPERATOR, accounts=(ws.account,))
    members = {m["user"]["user_id"]: m for m in (await p.call("listMembers", ws.admin))["items"]}
    assert {ws.admin.user_id, ws.officer.user_id, ws.manager.user_id, trader.user_id} <= set(members)  # fmt: skip
    seen = {a["account_id"] for a in (await p.call("listAccounts", trader))["items"]}
    assert seen == {ws.account}, "a colleague sees the accounts they were given"

    terms = {
        "account_id": ws.account, "strategy_version_ids": [new_id("strategy_version")],
        "instrument_ids": [ws.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": "1000", "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
    }  # fmt: skip
    mandate = (await p.call("createMandate", ws.manager, json=terms))["mandate_id"]
    for person in (ws.manager, trader):
        assert (await p.ask("approveMandate", person, mandate_id=mandate)).status_code == 403
    approved = await p.call("approveMandate", ws.officer, mandate_id=mandate)
    assert approved["status"] == "APPROVED", approved
    assert approved["approved_by"] == ws.officer.user_id != approved["proposed_by"]

    await p.step_up(ws.admin)
    await p.call("removeMember", ws.admin, user_id=trader.user_id)
    assert (await p.ask("listAccounts", trader)).status_code == 401
    assert (await p.call("verifyAuditTrail", ws.admin))["intact"] is True
    trail = (await p.call("listAuditEvents", ws.admin, params={"limit": 100}))["items"]
    did = {(e["actor_id"], e["action"]) for e in trail}
    for person, action in (
        (ws.admin, "invitation.created"), (ws.admin, "member.accounts.changed"),
        (ws.admin, "member.removed"), (ws.manager, "account.created"),
    ):  # fmt: skip
        assert (person.user_id, action) in did, action
    assert (await p.ask("listAuditEvents", ws.manager)).status_code == 403
