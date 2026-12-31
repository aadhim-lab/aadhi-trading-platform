"""AT-01, onboarding: how a person gets a token, and what it lets an administrator do.

The merged services run together on a real PostgreSQL; every token here was signed by the
control service after a real sign-in.
"""

from __future__ import annotations

import secrets
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_control import cli
from aadhi_risk.testing import limits
from aadhi_sdk.db import Database

pytestmark = [pytest.mark.at("AT-01"), pytest.mark.req("V3-03.10", "V3-15.01")]

R = models.Role
PASSWORD = "correct horse battery staple 42"


@pytest.mark.scenario("AT-01.01")
async def test_a_retail_person_needs_every_step_and_gets_one_tenant(platform: Any) -> None:
    """No step short of invitation, password and second factor gives a working token; the
    token that comes out names one tenant, and that tenant has this person only."""
    me = await platform.workspace("INDIVIDUAL")
    profile = await platform.call("getMe", me)
    assert profile["tenant"]["kind"] == "INDIVIDUAL"
    assert profile["tenant"]["tenant_id"] == me.tenant_id
    members = await platform.call("listMembers", me)
    assert [m["user"]["user_id"] if "user" in m else m["user_id"] for m in members["items"]] == [
        me.user_id
    ]

    # Signing in again: the password alone is not enough, and its interim token is no token.
    refused = await platform.ask("signIn", None, json={"email": me.email, "password": "wrong " * 3})
    assert refused.status_code == 401
    first = await platform.call("signIn", None, json={"email": me.email, "password": PASSWORD})
    assert first["status"] == "MFA_REQUIRED" and "access_token" not in first
    interim = type(me)(first["mfa_token"], "")
    for operation in ("getMe", "listAccounts", "getTenant"):
        assert (await platform.ask(operation, interim)).status_code == 401
    wrong = await platform.ask(
        "verifyMfa", None, json={"mfa_token": first["mfa_token"], "code": "000000"}
    )
    assert wrong.status_code == 401

    # An unknown invitation opens nothing.
    forged = await platform.ask(
        "acceptInvitation", None,
        json={"invitation_token": "x" * 60, "display_name": "Nobody", "password": PASSWORD},
    )  # fmt: skip
    assert forged.status_code == 422

    # Two people who onboard are two tenants, and each token works in its own only.
    other = await platform.workspace("INDIVIDUAL")
    assert other.tenant_id != me.tenant_id
    seen = (await platform.call("getTenant", other))["tenant_id"]
    assert seen == other.tenant_id


@pytest.mark.scenario("AT-01.02")
async def test_an_administrator_manages_people_of_their_own_organisation_only(
    platform: Any,
) -> None:
    """An administrator invites a colleague and gives roles, which are in the colleague's
    next token. The same administrator cannot do anything to a person of another tenant,
    and cannot give a role that only the platform operator grants."""
    admin, elsewhere = await platform.workspace(), await platform.workspace()
    colleague = await platform.member(admin, R.RESEARCHER)
    assert colleague.tenant_id == admin.tenant_id
    assert (await platform.call("getMe", colleague))["membership"]["roles"] == ["RESEARCHER"]

    await platform.step_up(admin)
    await platform.call(
        "replaceMemberRoles", admin, user_id=colleague.user_id, json={"roles": ["RISK_OFFICER"]}
    )
    # The old session ends with the old role.
    assert (await platform.ask("getMe", colleague)).status_code == 401
    await platform.sign_in(colleague)
    assert (await platform.call("getMe", colleague))["membership"]["roles"] == ["RISK_OFFICER"]

    stranger = await platform.member(elsewhere, R.RESEARCHER)
    before = platform.everything_of(elsewhere.tenant_id)
    await platform.step_up(admin)
    for operation, body in (
        ("replaceMemberRoles", {"roles": ["RISK_OFFICER"]}),
        ("replaceMemberAccounts", {"account_ids": []}),
        ("removeMember", None),
    ):
        answer = await platform.ask(operation, admin, user_id=stranger.user_id, json=body)
        assert answer.status_code == 404, operation
    assert platform.everything_of(elsewhere.tenant_id) == before
    listed = (await platform.ask("listMembers", admin)).text
    assert colleague.user_id in listed and stranger.user_id not in listed

    too_much = await platform.ask(
        "createInvitation", admin, json={"email": "x@example.com", "roles": ["PLATFORM_SUPPORT"]}
    )
    assert too_much.status_code == 403


@pytest.mark.scenario("AT-01.11")
@pytest.mark.req("V3-15.02", "V3-14.05", "V3-11.10")
async def test_an_invited_tester_agrees_joins_and_places_a_simulated_trade(platform: Any) -> None:
    """The operator's one command invites two people. The first reads the notice, cannot join
    without agreeing to it, and then trades simulated money on generated prices, with nobody
    else's help. Nothing of that is visible to the second tester."""
    p = platform
    emails = [f"{secrets.token_hex(6)}@example.com" for _ in range(2)]
    db = Database(p.database.service_dsn("control"), service="control", max_size=2)
    try:
        issued = dict(await cli.invite_testers(db, emails=emails, invitation_ttl_seconds=600))
    finally:
        await db.close()

    notice = await p.call("getBetaNotice", None)
    unread = await p.ask(
        "acceptInvitation", None,
        json={"invitation_token": issued[emails[0]].invitation_token, "display_name": "Hasty",
              "password": PASSWORD},
    )  # fmt: skip
    assert unread.status_code == 422, "nobody joins without agreeing to the notice"
    tester, neighbour = [
        await p.join(issued[email].invitation_token, email, notice_version=notice["version"])
        for email in emails
    ]
    assert tester.tenant_id != neighbour.tenant_id

    paper = await p.call(
        "createAccount", tester,
        json={"name": "Practice", "kind": "PAPER", "base_currency": "INR",
              "starting_cash": {"amount": "100000.00", "currency": "INR"}},
    )  # fmt: skip
    account = paper["account_id"]
    await p.sign_in(tester)
    await p.deliver()
    found = await p.call("listInstruments", tester, params={"q": "BTCINR"})
    assert {item["venue"] for item in found["items"]} == {"SIM", "SIM2"}, "generated prices only"
    instrument = next(item for item in found["items"] if item["venue"] == "SIM")
    order = {
        "account_id": account, "instrument_id": instrument["instrument_id"], "side": "BUY",
        "type": "MARKET", "quantity": str(10 * Decimal(instrument["min_quantity"])),
        "time_in_force": "DAY", "client_order_id": f"acceptance-{secrets.token_hex(8)}",
    }  # fmt: skip
    # Risk fails closed: without limits there is no trade.
    early = await p.ask("submitOrder", tester, json=order)
    assert not early.is_success or early.json()["state"] == "RISK_REJECTED", early.text
    await p.step_up(tester)
    await p.call(
        "updateRiskPolicy", tester, account_id=account, json=limits(), headers={"If-Match": '"0"'}
    )
    order["client_order_id"] = f"acceptance-{secrets.token_hex(8)}"
    placed = await p.call("submitOrder", tester, json=order)
    assert (placed["state"], placed["mode"], placed["simulated"]) == ("FILLED", "PAPER", True)
    await p.deliver()
    held = (await p.call("listPositions", tester, account_id=account))["items"]
    assert [(item["instrument_id"], item["simulated"]) for item in held] == [
        (instrument["instrument_id"], True)
    ]

    # The other tester sees an empty workspace.
    for operation in ("listAccounts", "listOrders"):
        assert (await p.call(operation, neighbour))["items"] == []
    assert (await p.ask("getOrder", neighbour, order_id=placed["order_id"])).status_code == 404
