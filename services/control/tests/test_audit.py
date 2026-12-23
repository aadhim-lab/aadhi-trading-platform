"""The audit trail: complete, append-only and tamper-evident; and service identity."""

from __future__ import annotations

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_control import cli
from aadhi_sdk import canonical, tokens

from .conftest import SERVICE_SECRET, World, key

pytestmark = [pytest.mark.req("V3-15.02", "V3-06.15"), pytest.mark.at("AT-09")]


def trail(world: World, person, **params):  # type: ignore[no-untyped-def]
    return world.client.get("/v1/audit/events", headers=person.auth, params=params).json()


def test_identity_events_are_recorded_and_the_chain_verifies(world: World) -> None:
    admin = world.new_workspace()
    world.password_step(admin.email, "wrong password entirely")
    world.sign_in(admin)
    events = trail(world, admin, limit=500)["items"]
    actions = [e["action"] for e in reversed(events)]
    assert actions == [
        "tenant.created", "invitation.created", "member.joined", "auth.mfa.enrolled",
        "auth.sign_in.succeeded", "auth.sign_in.failed", "auth.sign_in.succeeded",
    ]  # fmt: skip
    previous = None
    for event in reversed(events):
        models.AuditEvent.model_validate(event)
        assert event["previous_hash"] == previous
        assert event["record_hash"] == canonical.hash_excluding(event, "record_hash")
        previous = event["record_hash"]
    assert "password" not in str(events).lower().replace("wrong_password", "")

    integrity = world.client.get("/v1/audit/integrity", headers=admin.auth).json()
    assert integrity == {
        "intact": True, "records_checked": len(events), "head_hash": previous,
        "first_broken_audit_id": None,
    }  # fmt: skip

    page = trail(world, admin, limit=3)
    rest = trail(world, admin, limit=500, cursor=page["next_cursor"])
    assert [e["audit_id"] for e in page["items"] + rest["items"]] == [e["audit_id"] for e in events]
    only = trail(world, admin, action="member.joined")["items"]
    assert [e["action"] for e in only] == ["member.joined"]
    assert trail(world, admin, **{"from": "2099-01-01T00:00:00Z"})["items"] == []

    published = world.admin_sql(
        "SELECT count(*) FROM outbox WHERE topic = 'audit.recorded/v1' AND tenant_id = %s",
        [admin.tenant_id],
    )
    assert published[0][0] == len(events), "every record has its event, in the same transaction"


def test_the_service_cannot_change_or_delete_audit_records(world: World) -> None:
    admin = world.new_workspace()
    with psycopg.connect(world.settings.database_url or "") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [admin.tenant_id])
        conn.commit()
        for statement in (
            "UPDATE audit_events SET action = 'nothing.happened'",
            "DELETE FROM audit_events",
            "TRUNCATE audit_events",
        ):
            with pytest.raises(psycopg.errors.RestrictViolation):
                conn.execute(statement)
            conn.rollback()


def test_tampering_by_someone_with_full_database_access_is_detected(world: World) -> None:
    admin = world.new_workspace()
    events = trail(world, admin, limit=500)["items"]
    victim = events[-2]["audit_id"]  # the second record of the chain
    world.admin_sql("ALTER TABLE audit_events DISABLE TRIGGER audit_events_append_only")
    try:
        world.admin_sql(
            "UPDATE audit_events SET record = jsonb_set(record, '{actor_id}', '\"someone-else\"') WHERE audit_id = %s",
            [victim],
        )
        changed = world.client.get("/v1/audit/integrity", headers=admin.auth).json()
        assert changed["intact"] is False and changed["first_broken_audit_id"] == victim
        assert changed["records_checked"] == 1

        world.admin_sql("DELETE FROM audit_events WHERE audit_id = %s", [victim])
        removed = world.client.get("/v1/audit/integrity", headers=admin.auth).json()
        assert removed["intact"] is False

        other = world.new_workspace()
        last = trail(world, other, limit=1)["items"][0]["audit_id"]
        world.admin_sql("DELETE FROM audit_events WHERE audit_id = %s", [last])
        truncated = world.client.get("/v1/audit/integrity", headers=other.auth).json()
        assert truncated["intact"] is False, "records removed from the end are noticed too"
    finally:
        world.admin_sql("ALTER TABLE audit_events ENABLE TRIGGER audit_events_append_only")


@pytest.mark.req("V3-06.25", "V3-13.15")
def test_a_service_proves_its_identity_and_records_only_its_own_actions(world: World) -> None:
    admin = world.new_workspace()
    grant = {"service": "risk", "service_secret": SERVICE_SECRET, "tenant_id": admin.tenant_id}
    issued = world.client.post("/internal/v1/service-tokens", json=grant)
    assert issued.status_code == 200
    token = issued.json()["access_token"]
    claims = __import__("jwt").decode(token, options={"verify_signature": False})
    assert claims["actor_type"] == "SERVICE" and claims["sub"] == tokens.service_subject("risk")
    assert claims["tenant_id"] == admin.tenant_id and claims["roles"] == []
    assert claims["scopes"] == ["service:risk"] and claims["exp"] - claims["iat"] <= 300
    service = {"Authorization": f"Bearer {token}"}

    draft = {
        "actor_id": admin.user_id, "actor_type": "USER", "action": "risk.halt.created",
        "resource_type": "halt", "resource_id": "hlt_test", "correlation_id": "trace-1",
        "after": {"scope": "ACCOUNT", "limit": "2500.00"},
    }  # fmt: skip
    idem = key()
    recorded = world.client.post("/internal/v1/audit/events", headers=service | idem, json=draft)
    assert recorded.status_code == 201 and recorded.json()["tenant_id"] == admin.tenant_id
    replay = world.client.post("/internal/v1/audit/events", headers=service | idem, json=draft)
    assert replay.json() == recorded.json()
    assert trail(world, admin, action="risk.halt.created")["items"] == [recorded.json()]
    assert world.client.get("/v1/audit/integrity", headers=admin.auth).json()["intact"] is True

    forged = world.client.post(
        "/internal/v1/audit/events", headers=service | key(), json=draft | {"action": "oms.order.sent"}
    )  # fmt: skip
    assert forged.status_code == 403, "risk cannot write another service's records"
    inexact = world.client.post(
        "/internal/v1/audit/events", headers=service | key(), json=draft | {"after": {"limit": 2500.5}}
    )  # fmt: skip
    assert inexact.status_code == 422, "a floating-point number has no canonical form"
    as_user = world.client.post("/internal/v1/audit/events", headers=admin.auth | key(), json=draft)
    assert as_user.status_code == 403
    # A service token is not a person: it opens no user endpoint.
    assert world.client.get("/v1/me", headers=service).status_code == 403
    assert world.client.get("/v1/members", headers=service).status_code == 403


@pytest.mark.req("V3-06.25")
def test_service_tokens_are_refused_without_the_right_secret_or_from_outside(world: World) -> None:
    admin = world.new_workspace()
    post = lambda body, headers=None: world.client.post(  # noqa: E731
        "/internal/v1/service-tokens", json=body, headers=headers or {}
    )
    good = {"service": "risk", "service_secret": SERVICE_SECRET, "tenant_id": admin.tenant_id}
    assert post(good | {"service": "oms"}).status_code == 401, "unknown service"
    assert post(good | {"tenant_id": "ten_" + "0" * 26}).status_code == 404, "unknown tenant"
    # A request that came through the public proxy never reaches an internal endpoint.
    assert post(good, {"X-Forwarded-For": "203.0.113.9"}).status_code == 404
    for _ in range(world.settings.max_failed_attempts):
        assert post(good | {"service_secret": "x" * 40}).status_code == 401
    assert post(good | {"service_secret": "x" * 40}).status_code == 429, "guessing is slowed down"
    assert post(good).status_code == 200, "somebody else's guesses never stop the service itself"
    world.admin_sql("DELETE FROM attempt_throttle")


@pytest.mark.req("V3-15.01")
def test_an_operator_can_reset_a_lost_second_factor_and_it_is_audited(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    assert world.run(lambda db: cli.reset_mfa(db, email=person.email)) is True
    assert world.client.get("/v1/me", headers=person.auth).status_code == 401
    assert world.password_step(person.email).json()["status"] == "MFA_ENROLMENT_REQUIRED"
    assert world.run(lambda db: cli.reset_mfa(db, email="nobody@example.com")) is False
    logged = world.admin_sql(
        "SELECT record->>'actor_type' FROM audit_events WHERE action = 'auth.mfa.reset' AND tenant_id = %s",
        [person.tenant_id],
    )
    assert logged == [("SYSTEM",)]
