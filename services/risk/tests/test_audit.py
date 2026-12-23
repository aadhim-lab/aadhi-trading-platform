"""Changes of limits, mandates and halts reach the audit trail, with who made them and what
changed, and an outage of the audit store delays a record without losing it."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk import audit
from aadhi_risk.ports import HttpAuditTrail, Refused, Unavailable
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from .conftest import World, failed
from .test_controls import mandate_terms

R = models.Role
OK = {"approval_note": "Reconciled against the venue.", "reconciliation_confirmed": True}


def deliver(world: World) -> int:
    return asyncio.run(audit.deliver(world.h.risk))


def waiting(world: World) -> int:
    count: int = world.sql(
        "SELECT count(*) FROM audit_outbox WHERE tenant_id = %s AND delivered_at IS NULL",
        [world.tenant],
    )[0][0]
    return count


def tries(world: World) -> int:
    return world.h.audit.tried.count(world.tenant)


@pytest.mark.req("V3-15.02", "V3-06.15")
def test_a_change_of_limits_is_recorded_with_who_made_it_and_the_old_and_new_values(world: World) -> None:  # fmt: skip
    stored = world.set_policy()
    assert stored.status_code == 200
    assert world.set_policy(version=1, max_leverage="2").status_code == 200
    assert world.set_policy(version=1, max_leverage="3").status_code == 412  # changed nothing
    assert deliver(world) == 2
    first, second = world.h.audit.of(world.tenant, "risk.policy.changed")
    assert first["before"] is None and first["after"]["version"] == 1
    assert first["after"]["limits"]["max_leverage"] == "1"
    assert second["before"]["version"] == 1 and second["before"]["limits"]["max_leverage"] == "1"
    assert second["after"]["version"] == 2 and second["after"]["limits"]["max_leverage"] == "2"
    for record in (first, second):
        assert record["actor_type"] == "USER" and record["actor_id"] == stored.json()["created_by"]  # fmt: skip
        assert record["resource_type"] == "risk_policy" and record["resource_id"] == world.account
        assert record["correlation_id"]
    # Money in a record is text, exactly as it was set.
    assert second["after"]["limits"]["max_order_notional"] == {"amount": "100000", "currency": "INR"}  # fmt: skip


@pytest.mark.req("V3-15.02", "V3-06.15")
def test_a_mandate_is_recorded_when_proposed_approved_and_revoked(world: World) -> None:
    proposed = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=mandate_terms(world))  # fmt: skip
    mandate = proposed.json()
    url = f"/v1/mandates/{mandate['mandate_id']}"
    assert world.client.post(f"{url}/approve", headers=world.trader | world.key()).status_code == 403  # fmt: skip
    approved = world.client.post(f"{url}/approve", headers=world.officer | world.key())
    assert approved.status_code == 200
    revoked = world.client.post(f"{url}/revoke", headers=world.trader | world.key())
    assert revoked.status_code == 200
    assert world.client.post(f"{url}/revoke", headers=world.trader | world.key()).status_code == 200
    deliver(world)
    assert world.h.audit.actions(world.tenant) == ["risk.mandate.proposed", "risk.mandate.approved", "risk.mandate.revoked"]  # fmt: skip
    (was_proposed,) = world.h.audit.of(world.tenant, "risk.mandate.proposed")
    (was_approved,) = world.h.audit.of(world.tenant, "risk.mandate.approved")
    (was_revoked,) = world.h.audit.of(world.tenant, "risk.mandate.revoked")
    assert was_proposed["before"] is None and was_proposed["after"]["status"] == "PROPOSED"
    assert was_proposed["after"]["terms"]["max_capital"] == mandate["terms"]["max_capital"]
    assert was_proposed["after"]["terms_hash"] == mandate["terms_hash"]
    assert was_proposed["actor_id"] == mandate["proposed_by"]
    assert (was_approved["before"]["status"], was_approved["after"]["status"]) == ("PROPOSED", "APPROVED")  # fmt: skip
    assert was_approved["actor_id"] == approved.json()["approved_by"] == was_approved["after"]["approved_by"]  # fmt: skip
    assert was_approved["after"]["terms_hash"] == mandate["terms_hash"]
    assert (was_revoked["before"]["status"], was_revoked["after"]["status"]) == ("APPROVED", "REVOKED")  # fmt: skip
    assert was_revoked["actor_id"] == mandate["proposed_by"] != was_approved["actor_id"]
    assert was_revoked["after"]["revoked_by"] == was_revoked["actor_id"]
    assert {r["resource_id"] for r in (was_proposed, was_approved, was_revoked)} == {mandate["mandate_id"]}  # fmt: skip


@pytest.mark.req("V3-15.02", "V3-06.15")
def test_a_halt_and_its_resume_are_recorded(world: World) -> None:
    halt = world.halt().json()
    assert world.halt().json()["halt_id"] == halt["halt_id"]  # already halted: nothing new
    resume = f"/v1/risk/halts/{halt['halt_id']}/resume"
    lifted = world.client.post(resume, headers=world.officer | world.key(), json=OK)
    assert lifted.status_code == 200
    assert world.client.post(resume, headers=world.officer | world.key(), json=OK).status_code == 200  # fmt: skip
    deliver(world)
    assert world.h.audit.actions(world.tenant) == ["risk.halt.created", "risk.halt.resumed"]
    (created,) = world.h.audit.of(world.tenant, "risk.halt.created")
    (resumed,) = world.h.audit.of(world.tenant, "risk.halt.resumed")
    assert created["before"] is None and created["actor_id"] == halt["created_by"]
    assert created["after"] | {"kill_epoch": 0} == {
        "status": "ACTIVE", "scope": "ACCOUNT", "scope_id": world.account, "reason": "test halt",
        "kill_epoch": 0, "cancel_open_orders": True, "created_by": created["actor_id"],
        "resumed_by": None, "resume_note": None,
    }  # fmt: skip
    assert resumed["before"]["status"] == "ACTIVE" and resumed["after"]["status"] == "RESUMED"
    assert resumed["actor_id"] == lifted.json()["resumed_by"] == resumed["after"]["resumed_by"]
    assert resumed["after"]["resume_note"] == OK["approval_note"]
    assert resumed["resource_type"] == "halt" and resumed["resource_id"] == halt["halt_id"]


@pytest.mark.req("V3-15.02", "V3-13.11")
def test_an_outage_of_the_audit_store_never_delays_a_halt_and_loses_no_record(world: World) -> None:  # fmt: skip
    world.set_policy()
    deliver(world)
    world.h.audit.down = True
    halted = world.halt()
    assert halted.status_code == 201 and halted.json()["status"] == "ACTIVE"
    assert failed(world.reserve()) == {"kill_switch"}  # in force at once
    assert tries(world) == 1  # the request itself never called the audit store
    assert deliver(world) == 0 and waiting(world) == 1 and tries(world) == 2
    # It is tried again, later each time, and nothing else of the tenant overtakes it.
    assert world.set_policy(version=1, max_leverage="2").status_code == 200
    assert deliver(world) == 0 and tries(world) == 2  # not yet due, and nothing overtakes
    world.h.clock.advance(seconds=3)
    assert deliver(world) == 0 and tries(world) == 3 and waiting(world) == 2
    attempts, error = world.sql("SELECT attempts, last_error FROM audit_outbox WHERE tenant_id = %s AND delivered_at IS NULL ORDER BY audit_id LIMIT 1", [world.tenant])[0]  # fmt: skip
    assert attempts == 2 and error.startswith("unavailable")
    # A refusal is kept and tried again as well: a record is never dropped.
    world.h.audit.down, world.h.audit.refuse = False, True
    world.h.clock.advance(minutes=10)
    assert deliver(world) == 0 and waiting(world) == 2
    world.h.audit.refuse = False
    world.h.clock.advance(minutes=10)
    assert deliver(world) == 2 and waiting(world) == 0
    assert world.h.audit.actions(world.tenant) == ["risk.policy.changed", "risk.halt.created", "risk.policy.changed"]  # fmt: skip
    assert deliver(world) == 0  # delivered once


@pytest.mark.req("V3-15.02")
def test_a_record_sent_twice_is_stored_once(world: World) -> None:
    world.halt()
    assert deliver(world) == 1
    # The answer was lost after the audit store had taken the record: it is sent again.
    world.sql("UPDATE audit_outbox SET delivered_at = NULL WHERE tenant_id = %s RETURNING 1", [world.tenant])  # fmt: skip
    assert deliver(world) == 1
    assert world.h.audit.actions(world.tenant) == ["risk.halt.created"]


@pytest.mark.req("V3-15.02", "V3-06.15")
def test_a_record_belongs_to_the_callers_tenant_and_no_tenant_reads_anothers(world: World) -> None:  # fmt: skip
    other = new_id("tenant")
    account = new_id("account")
    theirs = world.h.user(other, R.TRADER_OPERATOR, account_ids=[account])
    made = world.client.post("/v1/risk/halts", headers=theirs | world.key(), json={"scope": "ACCOUNT", "scope_id": account, "reason": "theirs"})  # fmt: skip
    assert made.status_code == 201
    world.halt()
    world.h.audit.down = True
    deliver(world)
    world.h.audit.down = False
    world.h.clock.advance(minutes=1)
    deliver(world)
    assert world.h.audit.actions(world.tenant) == ["risk.halt.created"]
    assert world.h.audit.of(other, "risk.halt.created")[0]["after"]["scope_id"] == account

    async def seen(tenant: str) -> int:
        async with world.h.db.tenant(tenant) as conn:
            row = await (await conn.execute("SELECT count(*) AS n FROM audit_outbox")).fetchone()
            return int(row["n"]) if row else -1

    async def seen_without_a_tenant() -> int:
        async with world.h.db.no_tenant() as conn:
            row = await (await conn.execute("SELECT count(*) AS n FROM audit_outbox")).fetchone()
            return int(row["n"]) if row else -1

    assert asyncio.run(seen(world.tenant)) == 1 and asyncio.run(seen(other)) == 1
    assert asyncio.run(seen_without_a_tenant()) == 0
    with pytest.raises(psycopg.Error):  # nothing is written into another tenant

        async def forge() -> None:
            async with world.h.db.tenant(world.tenant) as conn:
                await conn.execute(
                    "INSERT INTO audit_outbox (tenant_id, draft, created_at) VALUES (%s, '{}', now())",
                    [other],
                )

        asyncio.run(forge())


class _Tokens:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def token_for(self, tenant_id: str) -> str:
        if self.fail:
            raise ApiError.dependency_unavailable("The control service")
        return f"token-of-{tenant_id}"


@pytest.mark.req("V3-15.02")
def test_the_client_sends_the_record_as_the_contract_asks_and_tells_refusal_from_outage() -> None:
    seen: list[httpx.Request] = []
    status = [201]

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status[0] == 0:
            raise httpx.ConnectError("no route")
        return httpx.Response(status[0], json={})

    draft: dict[str, Any] = models.AuditEventDraft.model_validate(
        {"actor_id": "usr_1", "actor_type": "USER", "action": "risk.halt.created",
         "resource_type": "halt", "resource_id": "hlt_1", "correlation_id": "req_1",
         "before": None, "after": {"status": "ACTIVE"}}
    ).to_wire()  # fmt: skip
    trail = HttpAuditTrail("http://control", _Tokens(), transport=httpx.MockTransport(answer))  # type: ignore[arg-type]
    asyncio.run(trail.record("ten_1", draft, key="risk-audit-000000000001"))
    sent = seen[0]
    assert sent.method == "POST" and sent.url.path == "/internal/v1/audit/events"
    assert sent.headers["Authorization"] == "Bearer token-of-ten_1"
    assert sent.headers["Idempotency-Key"] == "risk-audit-000000000001"
    assert "tenant" not in sent.content.decode()  # the tenant is in the token, never in the body
    for code, error in ((422, Refused), (403, Refused), (500, Unavailable), (503, Unavailable), (0, Unavailable)):  # fmt: skip
        status[0] = code
        with pytest.raises(error):
            asyncio.run(trail.record("ten_1", draft, key="risk-audit-000000000001"))
    down = HttpAuditTrail(
        "http://control", _Tokens(fail=True), transport=httpx.MockTransport(answer)
    )  # type: ignore[arg-type]
    with pytest.raises(Unavailable):
        asyncio.run(down.record("ten_1", draft, key="risk-audit-000000000001"))
