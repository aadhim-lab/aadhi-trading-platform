"""Who may ask the assistant, and about what.

Evidence for V3-06.06 (tool authorization: the agent reads as the caller) and V3-09.11
(tenant scope and permissions of every agent).
"""

from __future__ import annotations

import pytest
from aadhi_contracts import models

from .conftest import ACCOUNT, DECISION, INSTRUMENT, OTHER_ACCOUNT, TENANT_B, World, external

pytestmark = [pytest.mark.at("AT-11"), pytest.mark.req("V3-06.06", "V3-09.11")]

R = models.Role


def test_without_a_valid_token_nothing_is_served(world: World) -> None:
    for path in ("/v1/assistant/agents", "/v1/assistant/usage", "/v1/assistant/runs/run_x"):
        assert world.client.get(path).status_code == 401
    assert world.client.post("/v1/assistant/runs", json={}, headers=world.key()).status_code == 401
    assert world.client.post("/v1/assistant/runs", json={}, headers=world.who()).status_code == 400


def test_a_person_asks_only_about_accounts_that_are_theirs(world: World) -> None:
    stranger = world.who("stranger", accounts=(OTHER_ACCOUNT,))
    for agent in ("RISK_ASSISTANT", "EXECUTION_MONITOR", "ORCHESTRATOR"):
        refused = world.ask(agent, stranger, account_id=ACCOUNT)
        assert refused.status_code == 403 and refused.json()["code"] == "FORBIDDEN"
    assert not world.platform.requests, "refused before anything was read"
    officer = world.who("officer", roles=(R.RISK_OFFICER,), accounts=())
    assert world.ask("RISK_ASSISTANT", officer, account_id=ACCOUNT).status_code == 201


def test_the_records_are_read_with_the_askers_own_token(world: World) -> None:
    mine = world.who()
    assert world.ask("RISK_ASSISTANT", mine, account_id=ACCOUNT).status_code == 201
    assert {r.headers["authorization"] for r in world.platform.requests} == {mine["Authorization"]}


def test_an_account_the_platform_does_not_show_the_asker_is_not_found(world: World) -> None:
    """An administrator of another workspace types this workspace's account ID."""
    del world.platform.accounts[ACCOUNT]
    outsider = world.who("outsider", roles=(R.TENANT_ADMIN,), tenant=TENANT_B, accounts=())
    refused = world.ask("RISK_ASSISTANT", outsider, account_id=ACCOUNT)
    assert refused.status_code == 404 and refused.json()["code"] == "NOT_FOUND"
    assert len(world.platform.requests) == 1


def test_a_decision_of_an_account_that_is_not_the_askers_is_refused(world: World) -> None:
    stranger = world.who("stranger", accounts=(OTHER_ACCOUNT,))
    assert world.ask("SUPPORT_EXPLAINER", stranger, decision_id=DECISION).status_code == 403
    unknown = world.ask("SUPPORT_EXPLAINER", decision_id="dec_00000000000000000000000000")
    assert unknown.status_code == 404


def test_a_service_cannot_ask(world: World) -> None:
    """Whatever service asked would lend the assistant its own reach into every account."""
    for name in ("oms", "risk", "research", "assistant"):
        caller = world.who(
            name, roles=(), accounts=(), actor_type="SERVICE", scopes=[f"service:{name}"]
        )
        assert world.ask("RISK_ASSISTANT", caller, account_id=ACCOUNT).status_code == 403
        assert world.client.get("/v1/assistant/agents", headers=caller).status_code == 403
        assert world.client.get("/v1/assistant/usage", headers=caller).status_code == 403
    assert not world.platform.requests


def test_a_stored_run_is_shown_to_those_who_may_see_its_account_and_to_no_other_tenant(
    world: World,
) -> None:
    run = world.run("RISK_ASSISTANT", account_id=ACCOUNT)
    path = f"/v1/assistant/runs/{run['run_id']}"
    assert world.client.get(path, headers=world.who()).json() == run
    assert "account_scope" not in run and run["requested_by"] == world.people["trader"]
    colleague = world.who("colleague", accounts=(ACCOUNT,))
    assert world.client.get(path, headers=colleague).status_code == 200
    officer = world.who("officer", roles=(R.COMPLIANCE_OFFICER,), accounts=())
    assert world.client.get(path, headers=officer).status_code == 200
    assert (
        world.client.get(path, headers=world.who("stranger", accounts=(OTHER_ACCOUNT,))).status_code
        == 403
    )
    outsider = world.who("outsider", roles=(R.TENANT_ADMIN,), tenant=TENANT_B, accounts=(ACCOUNT,))
    assert world.client.get(path, headers=outsider).status_code == 404
    assert (
        world.client.get(
            "/v1/assistant/runs/run_00000000000000000000000000", headers=world.who()
        ).status_code
        == 404
    )


def test_a_run_about_no_account_belongs_to_the_person_who_asked(world: World) -> None:
    run = world.run("PRODUCT_SPECIALIST", instrument_id=INSTRUMENT)
    path = f"/v1/assistant/runs/{run['run_id']}"
    assert world.client.get(path, headers=world.who()).status_code == 200
    assert world.client.get(path, headers=world.who("colleague")).status_code == 403


def test_usage_is_for_administrators_and_oversight_and_is_per_workspace(world: World) -> None:
    world.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert world.client.get("/v1/assistant/usage", headers=world.who()).status_code == 403
    assert world.usage()["runs"] == 1
    theirs = world.client.get(
        "/v1/assistant/usage",
        headers=world.who("outsider", roles=(R.TENANT_ADMIN,), tenant=TENANT_B),
    )
    assert theirs.json()["runs"] == 0


def test_the_same_key_returns_the_same_run_and_a_different_request_is_a_conflict(
    world: World,
) -> None:
    headers = world.who() | world.key()
    body = {"agent_id": "RISK_ASSISTANT", "account_id": ACCOUNT}
    first = world.client.post("/v1/assistant/runs", json=body, headers=headers)
    read = len(world.platform.requests)
    again = world.client.post("/v1/assistant/runs", json=body, headers=headers)
    assert first.status_code == again.status_code == 201 and again.json() == first.json()
    assert len(world.platform.requests) == read and world.usage()["runs"] == 1
    other = world.client.post(
        "/v1/assistant/runs", json=body | {"agent_id": "EXECUTION_MONITOR"}, headers=headers
    )
    assert other.status_code == 409 and other.json()["code"] == "IDEMPOTENCY_CONFLICT"
    stranger = world.who("stranger", roles=(R.RETAIL_TRADER,), accounts=(ACCOUNT, OTHER_ACCOUNT))
    theirs = world.client.post("/v1/assistant/runs", json=body, headers=stranger | world.key())
    assert theirs.status_code == 201 and theirs.json()["run_id"] != first.json()["run_id"]


def test_a_person_is_limited_to_a_number_of_runs_a_minute(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(world.client.app.state.assistant, "_settings", external(runs_per_minute=3))  # type: ignore[attr-defined]
    for _ in range(3):
        world.run("PRODUCT_SPECIALIST", instrument_id=INSTRUMENT)
    limited = world.ask("PRODUCT_SPECIALIST", instrument_id=INSTRUMENT)
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    assert (
        world.ask(
            "PRODUCT_SPECIALIST", world.who("colleague"), instrument_id=INSTRUMENT
        ).status_code
        == 201
    )


def test_the_platform_being_down_is_an_error_and_not_an_empty_answer(world: World) -> None:
    world.platform.down.add("control")
    down = world.ask("RISK_ASSISTANT", account_id=ACCOUNT)
    assert down.status_code == 503 and down.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert world.usage()["runs"] == 0
