"""Inviting testers: one command, a workspace of their own each, and a notice they agree to
before they join (ADR 0045)."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_control import beta_notice, cli
from aadhi_sdk.errors import ApiError

from .conftest import PASSWORD, World

pytestmark = [pytest.mark.req("V3-15.02", "V3-06.01"), pytest.mark.at("AT-09")]


def invite(world: World, *emails: str) -> dict[str, models.InvitationIssued | None]:
    issued = world.run(
        lambda db: cli.invite_testers(db, emails=list(emails), invitation_ttl_seconds=3600)
    )
    return dict(issued)


def accept(world: World, token: str, **extra: Any) -> Any:
    return world.client.post(
        "/v1/auth/invitations/accept",
        json={"invitation_token": token, "display_name": "A Tester", "password": PASSWORD, **extra},
    )


def test_each_tester_gets_a_workspace_of_their_own(world: World) -> None:
    known = world.new_workspace()
    issued = invite(world, "One@example.com", "two@example.com", "one@example.com", known.email)
    assert list(issued) == ["one@example.com", "two@example.com", known.email]
    assert issued[known.email] is None, "somebody with an account is not invited again"
    one, two = issued["one@example.com"], issued["two@example.com"]
    assert one is not None and two is not None
    assert accept(world, one.invitation_token, notice_version=1).status_code == 201
    kinds = world.admin_sql(
        "SELECT t.kind, m.roles, count(*) OVER () FROM memberships m JOIN tenants t USING (tenant_id) "
        "JOIN users u USING (user_id) WHERE u.email = 'one@example.com'"
    )
    assert kinds == [("INDIVIDUAL", ["RETAIL_TRADER", "RESEARCHER", "TENANT_ADMIN"], 1)]
    tenants = world.admin_sql(
        "SELECT count(DISTINCT tenant_id) FROM invitations WHERE email IN ('one@example.com', 'two@example.com')"
    )
    assert tenants == [(2,)]


@pytest.mark.parametrize(
    "wrong", ["not an address", "a@example.com,", "a@example.com;b@example.com"]
)
def test_a_typing_error_in_one_address_invites_nobody(world: World, wrong: str) -> None:
    with pytest.raises(ApiError):
        invite(world, "careful@example.com", wrong)
    assert world.admin_sql("SELECT 1 FROM invitations WHERE email = 'careful@example.com'") == []


def test_addresses_of_every_script_are_accepted(world: World) -> None:
    assert len(invite(world, "a@example.xn--h2brj9c", "b@example.भारत")) == 2


def test_a_tester_joins_only_after_agreeing_to_the_current_notice(world: World) -> None:
    shown = world.client.get("/v1/auth/invitations/notice")
    assert shown.status_code == 200, "it is readable before anybody has an account"
    notice = shown.json()
    text = " ".join(notice["points"])
    for said in ("simulated", "not market prices", "not", "investment advice", "18 or older"):
        assert said in text
    issued = invite(world, "reader@example.com")["reader@example.com"]
    assert issued is not None
    assert accept(world, issued.invitation_token).status_code == 422
    changed = accept(world, issued.invitation_token, notice_version=beta_notice.VERSION + 1)
    assert changed.status_code == 409 and changed.json()["reason_codes"] == ["NOTICE_CHANGED"]
    joined = accept(world, issued.invitation_token, notice_version=notice["version"])
    assert joined.status_code == 201, joined.text
    agreed = world.admin_sql(
        "SELECT record->'after'->>'notice_version' FROM audit_events "
        "WHERE action = 'member.joined' AND record->>'actor_id' = %s",
        [joined.json()["user_id"]],
    )
    assert agreed == [(str(beta_notice.VERSION),)]
