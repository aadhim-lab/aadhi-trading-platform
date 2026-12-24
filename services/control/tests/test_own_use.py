"""Prices licensed for one person's own use reach one workspace with one person (ADR 0044)."""

from __future__ import annotations

from typing import Any

import jwt
import pytest
from aadhi_control import cli, own_use

from .conftest import SERVICE_SECRET, Person, World, key

pytestmark = [pytest.mark.req("V3-06.02", "V3-06.05"), pytest.mark.at("AT-09")]


def set_prices(world: World, person: Person, *, allowed: bool) -> tuple[str, bool]:
    answer: tuple[str, bool] = world.run(
        lambda db: cli.set_own_use_prices(db, email=person.email, allowed=allowed)
    )
    return answer


def claims(token: str) -> dict[str, Any]:
    result: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    return result


def person_scopes(world: World, person: Person) -> list[str]:
    """The scopes of the person's next access token."""
    refreshed = world.client.post(
        "/v1/auth/refresh", json={"refresh_token": person.tokens.refresh_token}
    )
    assert refreshed.status_code == 200, refreshed.text
    person.tokens = type(person.tokens).model_validate(refreshed.json())
    return list(claims(person.tokens.access_token)["scopes"])


def service_scopes(world: World, person: Person) -> list[str]:
    issued = world.client.post(
        "/internal/v1/service-tokens",
        json={"service": "risk", "service_secret": SERVICE_SECRET, "tenant_id": person.tenant_id},
    )
    assert issued.status_code == 200, issued.text
    return list(claims(issued.json()["access_token"])["scopes"])


def test_nobody_has_own_use_prices_until_an_operator_allows_one_workspace(world: World) -> None:
    owner, other = world.new_workspace("INDIVIDUAL"), world.new_workspace("INDIVIDUAL")
    assert person_scopes(world, owner) == []
    assert service_scopes(world, owner) == ["service:risk"]

    answer, as_asked = set_prices(world, owner, allowed=True)
    assert answer.startswith("Allowed. ") and as_asked
    assert person_scopes(world, owner) == [own_use.OWN_USE_SCOPE]
    assert service_scopes(world, owner) == ["service:risk", own_use.OWN_USE_SCOPE]
    world.sign_in(owner)
    assert claims(owner.tokens.access_token)["scopes"] == [own_use.OWN_USE_SCOPE]
    # The other workspace is untouched.
    assert person_scopes(world, other) == []
    assert service_scopes(world, other) == ["service:risk"]

    assert set_prices(world, owner, allowed=False) == ("Withdrawn.", True)
    assert person_scopes(world, owner) == []
    assert service_scopes(world, owner) == ["service:risk"]


def test_only_a_personal_workspace_can_have_them_and_nobody_can_join_it(world: World) -> None:
    team, owner = world.new_workspace(), world.new_workspace("INDIVIDUAL")
    answer, as_asked = set_prices(world, team, allowed=True)
    assert answer.startswith("Refused") and not as_asked
    assert set_prices(world, owner, allowed=True)[1]
    world.step_up(owner)
    invited = world.client.post(
        "/v1/invitations",
        headers=owner.auth | key(),
        json={"email": "colleague@example.com", "roles": ["RESEARCHER"]},
    )
    assert "one person" in invited.text and invited.status_code in (409, 422, 501), invited.text


def test_a_permission_in_the_database_reaches_no_token_of_a_shared_workspace(world: World) -> None:
    owner = world.new_workspace()
    colleague = world.invite(owner, ["RESEARCHER"])
    world.admin_sql(
        "INSERT INTO workspace_permissions (tenant_id, scope) VALUES (%s, %s)",
        [owner.tenant_id, own_use.OWN_USE_SCOPE],
    )
    assert person_scopes(world, owner) == [] and person_scopes(world, colleague) == []
    assert service_scopes(world, owner) == ["service:risk"]


@pytest.mark.req("V3-15.02")
def test_each_change_is_audited_once_and_an_unknown_person_changes_nothing(world: World) -> None:
    owner = world.new_workspace("INDIVIDUAL")
    set_prices(world, owner, allowed=True)
    set_prices(world, owner, allowed=True)
    set_prices(world, owner, allowed=False)
    assert set_prices(world, owner, allowed=False)[0] == "This workspace did not have them."
    logged = world.admin_sql(
        "SELECT record->>'action', record->>'actor_id' FROM audit_events "
        "WHERE tenant_id = %s AND action LIKE 'tenant.own_use_prices.%%' ORDER BY seq",
        [owner.tenant_id],
    )
    assert logged == [
        ("tenant.own_use_prices.allowed", "operator-cli"),
        ("tenant.own_use_prices.withdrawn", "operator-cli"),
    ]
    unknown = world.run(
        lambda db: cli.set_own_use_prices(db, email="nobody@example.com", allowed=True)
    )
    assert unknown == ("No such person in an active workspace.", False)
    # Not even the database takes a scope that is not on the list.
    with pytest.raises(Exception, match="workspace_permissions_scope_check"):
        world.admin_sql(
            "INSERT INTO workspace_permissions (tenant_id, scope) VALUES (%s, 'service:oms')",
            [owner.tenant_id],
        )


def test_control_and_data_mean_the_same_scope() -> None:
    entitlements = pytest.importorskip("aadhi_data.entitlements")
    assert entitlements.EXCHANGE_INTERNAL_SCOPE == own_use.OWN_USE_SCOPE


@pytest.mark.req("V3-15.01", "V3-15.02")
def test_an_organization_with_one_person_becomes_their_personal_workspace(world: World) -> None:
    owner = world.new_workspace()
    account = {"name": "First look", "kind": "PAPER", "base_currency": "INR"}
    opened = world.client.post("/v1/accounts", headers=owner.auth | key(), json=account)
    assert opened.status_code == 201, opened.text
    assert not claims(owner.tokens.access_token)["account_ids"], "an administrator does not trade"

    answer, as_asked = world.run(lambda db: cli.make_personal(db, email=owner.email))
    assert as_asked and "Sign in again" in answer
    assert world.client.get("/v1/me", headers=owner.auth).status_code == 401
    world.sign_in(owner)  # the same password and the same authenticator
    mine = claims(owner.tokens.access_token)
    assert mine["tenant_id"] == owner.tenant_id and "RETAIL_TRADER" in mine["roles"]
    assert mine["account_ids"] == [opened.json()["account_id"]] and mine["mode_ceiling"] == "PAPER"
    me = world.client.get("/v1/me", headers=owner.auth).json()
    assert me["tenant"]["kind"] == "INDIVIDUAL"
    assert {s["surface"]: s["enabled"] for s in me["surfaces"]}["paper_trading"] is True

    again = world.run(lambda db: cli.make_personal(db, email=owner.email))
    assert again == ("This is a personal workspace already.", True)
    changes = world.admin_sql(
        "SELECT count(*) FROM audit_events WHERE tenant_id = %s AND action = 'tenant.made_personal'",
        [owner.tenant_id],
    )
    assert changes == [(1,)]
    assert set_prices(world, owner, allowed=True)[1] is True


def test_an_organization_with_two_people_is_not_made_personal(world: World) -> None:
    owner = world.new_workspace()
    world.invite(owner, ["RESEARCHER"])
    answer, as_asked = world.run(lambda db: cli.make_personal(db, email=owner.email))
    assert answer.startswith("Refused") and not as_asked
    assert world.client.get("/v1/me", headers=owner.auth).json()["tenant"]["kind"] == "ORGANIZATION"
