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


def invite(world: World, owner: Person) -> Any:
    world.step_up(owner)
    return world.client.post(
        "/v1/invitations",
        headers=owner.auth | key(),
        json={"email": "colleague@example.com", "roles": ["RESEARCHER"]},
    )


def test_a_workspace_that_has_or_had_own_use_prices_stays_with_one_person(world: World) -> None:
    owner = world.new_workspace()
    set_prices(world, owner, allowed=True)
    refused = invite(world, owner)
    assert refused.status_code == 409 and "only you may see" in refused.text
    # Simulated trades made with these prices are still there after the permission is withdrawn.
    set_prices(world, owner, allowed=False)
    assert invite(world, owner).status_code == 409
    # Another workspace invites as before.
    assert invite(world, world.new_workspace()).status_code == 201


def test_a_workspace_with_a_colleague_or_an_open_invitation_is_refused(world: World) -> None:
    owner = world.new_workspace()
    invited = invite(world, owner)
    assert invited.status_code == 201, invited.text
    answer, as_asked = set_prices(world, owner, allowed=True)
    assert "open invitation" in answer and not as_asked
    colleague = world.join(invited.json()["invitation_token"], "colleague@example.com")
    assert set_prices(world, owner, allowed=True)[1] is False
    # Even a permission that got into the database reaches no token of a shared workspace.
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
