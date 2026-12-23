"""Workspaces: tenant isolation, roles, separation of duties, accounts and assignments."""

from __future__ import annotations

import jwt
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_sdk import eligibility

from .conftest import World, key

pytestmark = [pytest.mark.at("AT-01", "AT-09")]


def claims_of(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def paper_account(world: World, person, name: str = "Paper", cash: str | None = "100000.00"):  # type: ignore[no-untyped-def]
    body: dict = {"name": name, "kind": "PAPER", "base_currency": "INR"}
    if cash is not None:
        body["starting_cash"] = {"amount": cash, "currency": "INR"}
    return world.client.post("/v1/accounts", headers=person.auth | key(), json=body)


@pytest.mark.req("V3-13.13", "V3-03.10", "V3-25.09")
def test_one_workspace_cannot_see_or_touch_another(world: World) -> None:
    alice, bob = world.new_workspace(), world.new_workspace()
    trader = world.invite(alice, ["TRADER_OPERATOR"])
    world.sign_in(alice)
    account = paper_account(world, alice).json()

    assert world.client.get("/v1/tenant", headers=bob.auth).json()["tenant_id"] == bob.tenant_id
    assert world.client.get(f"/v1/accounts/{account['account_id']}", headers=bob.auth).status_code == 404  # fmt: skip
    assert world.client.get("/v1/accounts", headers=bob.auth).json()["items"] == []
    members = world.client.get("/v1/members", headers=bob.auth).json()["items"]
    assert [m["user"]["user_id"] for m in members] == [bob.user_id]
    audit = world.client.get("/v1/audit/events", headers=bob.auth).json()["items"]
    assert audit and {e["tenant_id"] for e in audit} == {bob.tenant_id}

    # Bob, an administrator of his own workspace, cannot act on Alice's people or accounts.
    world.step_up(bob)
    for response in (
        world.client.put(f"/v1/members/{trader.user_id}/roles", headers=bob.auth | key(), json={"roles": ["RESEARCHER"]}),
        world.client.put(f"/v1/members/{trader.user_id}/accounts", headers=bob.auth | key(), json={"account_ids": []}),
        world.client.delete(f"/v1/members/{trader.user_id}", headers=bob.auth | key()),
    ):  # fmt: skip
        assert response.status_code == 404, "another workspace's member is reported as not found"
    assert world.client.get("/v1/me", headers=trader.auth).status_code == 200


@pytest.mark.req("V3-13.13", "V3-13.01")
def test_a_tenant_named_in_the_request_is_ignored(world: World) -> None:
    alice, bob = world.new_workspace("INDIVIDUAL"), world.new_workspace("INDIVIDUAL")
    spoofed = world.client.get(
        "/v1/tenant", headers=alice.auth | {"X-Tenant-Id": bob.tenant_id}, params={"tenant_id": bob.tenant_id}
    )  # fmt: skip
    assert spoofed.json()["tenant_id"] == alice.tenant_id
    body = {"name": "Mine", "kind": "PAPER", "base_currency": "INR", "tenant_id": bob.tenant_id}
    assert (
        world.client.post("/v1/accounts", headers=alice.auth | key(), json=body).status_code == 422
    )


@pytest.mark.req("V3-13.13", "V3-05.11")
def test_the_database_itself_isolates_tenants(world: World) -> None:
    """Row-level security is forced on every tenant table, for the service's own role too."""
    alice, bob = world.new_workspace(), world.new_workspace()
    tables = world.admin_sql(
        """
        SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'control' AND c.relkind = 'r'
          AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id')
        """
    )
    assert len(tables) >= 9 and all(forced for _, forced in tables), tables

    with psycopg.connect(world.settings.database_url or "") as conn:
        role = conn.execute(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert role == (False,)
        for table, _ in tables:
            count = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
            assert count == (0,), f"{table} is visible without a tenant"
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", [alice.tenant_id])
        seen = conn.execute("SELECT DISTINCT tenant_id FROM memberships").fetchall()
        assert seen == [(alice.tenant_id,)]
        # A write for another tenant is refused by the database, not just hidden.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO tenants (tenant_id, name, kind) VALUES (%s, 'x', 'INDIVIDUAL')",
                ["ten_" + "0" * 26],
            )
        conn.rollback()
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", [alice.tenant_id])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE memberships SET tenant_id = %s", [bob.tenant_id])


@pytest.mark.req("V3-03.07", "V3-03.10", "V3-03.04")
def test_an_administrator_manages_people_but_cannot_trade(world: World) -> None:
    admin = world.new_workspace()
    claims = claims_of(admin.tokens.access_token)
    assert claims["roles"] == ["TENANT_ADMIN"] and claims["account_ids"] == []
    assert claims["mode_ceiling"] == "RESEARCH"

    created = paper_account(world, admin)
    assert created.status_code == 201
    account_id = created.json()["account_id"]
    assert created.json()["simulated"] is True and created.json()["mode"] == "PAPER"
    world.sign_in(admin)
    assert claims_of(admin.tokens.access_token)["account_ids"] == [], "no implicit ability to trade"

    trader = world.invite(admin, ["TRADER_OPERATOR"])
    assert claims_of(trader.tokens.access_token)["account_ids"] == []
    assert world.client.get(f"/v1/accounts/{account_id}", headers=trader.auth).status_code == 404
    assert world.client.get("/v1/members", headers=trader.auth).status_code == 403
    assert world.client.get("/v1/audit/events", headers=trader.auth).status_code == 403
    assert paper_account(world, trader, "Not allowed").status_code == 403

    world.sign_in(admin)
    world.step_up(admin)
    idem = key()
    assign = lambda: world.client.put(  # noqa: E731
        f"/v1/members/{trader.user_id}/accounts", headers=admin.auth | idem, json={"account_ids": [account_id]}
    )  # fmt: skip
    first, replay = assign(), assign()
    assert first.status_code == 200 and first.json()["account_ids"] == [account_id]
    assert replay.json() == first.json() and replay.headers["Idempotent-Replay"] == "true"
    conflict = world.client.put(
        f"/v1/members/{trader.user_id}/accounts", headers=admin.auth | idem, json={"account_ids": []}
    )  # fmt: skip
    assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"

    # The change takes effect at once: the trader's old session is over.
    assert world.client.get("/v1/me", headers=trader.auth).status_code == 401
    world.sign_in(trader)
    claims = claims_of(trader.tokens.access_token)
    assert claims["account_ids"] == [account_id] and claims["mode_ceiling"] == "PAPER"
    assert world.client.get(f"/v1/accounts/{account_id}", headers=trader.auth).status_code == 200


@pytest.mark.req("V3-03.11", "V3-03.07", "V3-03.05")
def test_role_changes_need_step_up_another_person_and_compatible_duties(world: World) -> None:
    admin = world.new_workspace()
    risk = world.invite(admin, ["RISK_OFFICER"])
    world.sign_in(admin)
    change = lambda user_id, roles: world.client.put(  # noqa: E731
        f"/v1/members/{user_id}/roles", headers=admin.auth | key(), json={"roles": roles}
    )
    blocked = change(risk.user_id, ["RESEARCHER"])
    assert blocked.status_code == 401 and blocked.json()["reason_codes"] == ["STEP_UP_REQUIRED"]
    world.step_up(admin)

    assert change(admin.user_id, ["TENANT_ADMIN", "TRADER_OPERATOR"]).status_code == 403
    assert world.client.delete(f"/v1/members/{admin.user_id}", headers=admin.auth | key()).status_code == 403  # fmt: skip
    conflict = change(risk.user_id, ["RISK_OFFICER", "TRADER_OPERATOR"])
    assert conflict.status_code == 422 and conflict.json()["reason_codes"] == [
        "SEPARATION_OF_DUTIES"
    ]
    assert change(risk.user_id, ["PLATFORM_SUPPORT"]).status_code == 403
    assert change(risk.user_id, ["RETAIL_TRADER"]).status_code == 422

    # A risk officer is not an administrator and cannot grant anything.
    world.step_up(risk)
    assert world.client.put(
        f"/v1/members/{admin.user_id}/roles", headers=risk.auth | key(), json={"roles": ["RESEARCHER"]}
    ).status_code == 403  # fmt: skip

    ok = change(risk.user_id, ["RISK_OFFICER", "COMPLIANCE_OFFICER"])
    assert ok.status_code == 200 and ok.json()["roles"] == ["COMPLIANCE_OFFICER", "RISK_OFFICER"]
    assert world.client.get("/v1/me", headers=risk.auth).status_code == 401
    world.sign_in(risk)
    assert world.client.get("/v1/audit/events", headers=risk.auth).status_code == 200


@pytest.mark.req("V3-03.07", "V3-06.01")
def test_a_removed_member_is_signed_out_everywhere_and_cannot_return(world: World) -> None:
    admin = world.new_workspace()
    member = world.invite(admin, ["RESEARCHER"])
    world.sign_in(admin)
    world.step_up(admin)
    removed = world.client.delete(f"/v1/members/{member.user_id}", headers=admin.auth | key())
    assert removed.status_code == 204
    assert world.client.get("/v1/me", headers=member.auth).status_code == 401
    assert world.client.post("/v1/auth/refresh", json={"refresh_token": member.tokens.refresh_token}).status_code == 401  # fmt: skip
    assert world.password_step(member.email).status_code == 401
    ids = [m["user"]["user_id"] for m in world.client.get("/v1/members", headers=admin.auth).json()["items"]]  # fmt: skip
    assert ids == [admin.user_id]


@pytest.mark.req("V3-03.07", "V3-03.01")
def test_invitations_are_for_administrators_of_organizations(world: World) -> None:
    solo = world.new_workspace("INDIVIDUAL")
    world.step_up(solo)
    refused = world.client.post(
        "/v1/invitations", headers=solo.auth | key(), json={"email": "friend@example.com", "roles": ["RESEARCHER"]}
    )  # fmt: skip
    assert refused.status_code == 422 and refused.json()["code"] == "UNSUPPORTED_OPERATION"

    admin = world.new_workspace()
    world.step_up(admin)
    idem = key()
    body = {"email": "New.Person@Example.com", "roles": ["RESEARCHER"]}
    issued = world.client.post("/v1/invitations", headers=admin.auth | idem, json=body)
    assert (
        issued.status_code == 201
        and issued.json()["invitation"]["email"] == "new.person@example.com"
    )
    replay = world.client.post("/v1/invitations", headers=admin.auth | idem, json=body)
    assert replay.status_code == 201 and replay.json()["invitation_token"] == "", (
        "the token is shown once"
    )
    listed = world.client.get("/v1/invitations", headers=admin.auth).json()["items"]
    assert "invitation_token" not in listed[0] and "token_hash" not in listed[0]

    invitation_id = issued.json()["invitation"]["invitation_id"]
    assert world.client.delete(f"/v1/invitations/{invitation_id}", headers=admin.auth | key()).status_code == 204  # fmt: skip
    assert world.accept(issued.json()["invitation_token"]).status_code == 422, "withdrawn"


@pytest.mark.req("V3-03.10", "V3-03.01")
@pytest.mark.at("AT-06")
def test_accounts_are_paper_or_import_only_and_money_is_exact(world: World) -> None:
    owner = world.new_workspace("INDIVIDUAL")
    idem = key()
    body = {"name": "Main", "kind": "PAPER", "base_currency": "INR", "starting_cash": {"amount": "250000.50", "currency": "INR"}}  # fmt: skip
    created = world.client.post("/v1/accounts", headers=owner.auth | idem, json=body)
    account = models.Account.model_validate(created.json())
    assert account.simulated and account.mode is models.ExecutionMode.PAPER
    replay = world.client.post("/v1/accounts", headers=owner.auth | idem, json=body)
    assert replay.json() == created.json()
    assert len(world.client.get("/v1/accounts", headers=owner.auth).json()["items"]) == 1

    post = lambda extra: world.client.post(  # noqa: E731
        "/v1/accounts", headers=owner.auth | key(), json={"name": "Other", "kind": "PAPER", "base_currency": "INR"} | extra
    )  # fmt: skip
    assert post({"name": "main"}).status_code == 409, "names are unique in a workspace"
    assert post({"starting_cash": {"amount": 1000.5, "currency": "INR"}}).status_code == 422, (
        "no floats"
    )
    assert post({"starting_cash": {"amount": "10.005", "currency": "INR"}}).status_code == 422
    assert post({"starting_cash": {"amount": "-5", "currency": "INR"}}).status_code == 422
    assert post({"starting_cash": {"amount": "5", "currency": "USD"}}).status_code == 422
    assert post({"broker": "zerodha"}).status_code == 422
    assert post({"kind": "LIVE"}).status_code == 422, "there is no live account kind"
    assert world.client.post("/v1/accounts", headers=owner.auth, json=body).status_code == 400

    imported = post({"name": "Zerodha history", "kind": "IMPORTED", "broker": "zerodha"})
    assert imported.status_code == 201
    assert imported.json()["mode"] == "RESEARCH", "an imported account cannot trade"

    # The owner trades their own account after signing in again; the event for the books
    # and the audit record were written with the account.
    world.sign_in(owner)
    assert account.account_id in claims_of(owner.tokens.access_token)["account_ids"]
    events = world.admin_sql(
        "SELECT envelope FROM outbox WHERE topic = 'account.opened/v1' AND envelope->'payload'->>'account_id' = %s",
        [account.account_id],
    )
    payload = events[0][0]["payload"]
    assert payload["starting_cash"] == {"amount": "250000.50", "currency": "INR"}
    assert payload["simulated"] is True and events[0][0]["tenant_id"] == owner.tenant_id


@pytest.mark.req("V3-06.02", "V3-02.01")
def test_the_eligibility_table_is_published_as_enforced_and_unconfirmed(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    response = world.client.get("/v1/eligibility", headers=person.auth)
    assert response.status_code == 200, response.text
    table = models.EligibilityMatrix.model_validate(response.json())
    assert table.legal_review == "UNCONFIRMED" and table.version == eligibility.VERSION
    shown = {(r.asset_class, r.mode, r.prices): r.allowed for r in table.items}
    assert shown == {(r.asset_class, r.mode, r.prices): r.allowed for r in eligibility.matrix()}
    assert world.client.get("/v1/eligibility").status_code == 401
