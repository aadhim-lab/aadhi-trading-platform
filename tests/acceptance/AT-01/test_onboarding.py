"""AT-01, onboarding: how a person gets a token, and what it lets an administrator do.

The merged services run together on a real PostgreSQL; every token here was signed by the
control service after a real sign-in.
"""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models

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
