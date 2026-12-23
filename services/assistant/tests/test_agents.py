"""The five agents answering from records by their rules, through the API.

Evidence for V3-09.01 (orchestrator: plans and candidates, never an order), V3-09.04
(product specialist, capability-gated), V3-09.08 (risk assistant: warnings and escalation
only), V3-09.09 (execution monitor: read-only observations and exception tickets),
V3-09.10 (explanations with source links) and V3-09.11 (scope, permissions, timeout,
budget and output structure of every agent).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_assistant.agents import AGENTS, BETA_ASSET_CLASSES
from aadhi_assistant.evidence import READS
from aadhi_assistant.main import SERVICE
from aadhi_contracts import models, operations
from aadhi_sdk import conformance

from .conftest import ACCOUNT, DECISION, FUTURE, INSTRUMENT, NOW, World, stamp

pytestmark = [pytest.mark.at("AT-11")]


def kinds(run: dict[str, Any]) -> list[str]:
    return [statement["kind"] for statement in run["statements"]]


def texts(run: dict[str, Any]) -> str:
    return " ".join(statement["text"] for statement in run["statements"])


def cited(run: dict[str, Any]) -> None:
    """Every statement cites records of this run, and every record names where it is."""
    known = {source["source_id"] for source in run["sources"]}
    assert run["statements"]
    for statement in run["statements"]:
        assert statement["basis"] == "SOURCED" and set(statement["source_ids"]) <= known
        assert statement["source_ids"]
    for source in run["sources"]:
        assert source["link"].startswith("/v1/") and len(source["record_sha256"]) == 64


@pytest.mark.req("V3-06.06", "V3-09.11")
def test_the_service_serves_its_whole_contract_and_nothing_else(world: World) -> None:
    conformance.assert_implements(world.client.app, SERVICE)  # type: ignore[arg-type]
    assert not conformance.unexpected_routes(world.client.app, SERVICE)  # type: ignore[arg-type]
    owned = operations.owned_by(SERVICE)
    assert {o.method for o in owned if o.operation_id != "createAssistantRun"} == {"GET"}


@pytest.mark.req("V3-09.11")
def test_every_agent_states_its_scope_permissions_timeout_budget_and_structure(
    world: World,
) -> None:
    listed = world.client.get("/v1/assistant/agents", headers=world.who()).json()
    models.AssistantAgentList.model_validate(listed)
    assert {a["agent_id"] for a in listed["items"]} == {m.value for m in models.AssistantAgentId}
    by_id = {o.operation_id: o for o in operations.OPERATIONS}
    for agent in listed["items"]:
        assert agent["purpose"] and agent["statement_kinds"] and agent["can_change_state"] is False
        assert 0 < agent["timeout_seconds"] <= 30
        assert 0 < agent["max_output_tokens"] <= 4000 and 0 < agent["max_input_tokens"] <= 50_000
        assert agent["data_classification"] in {"INTERNAL", "CONFIDENTIAL"}
        for read in agent["reads"]:
            assert read in READS and by_id[read].method == "GET" and not by_id[read].internal
    assert listed["status"] == {
        "provider": "RULES", "model": "rules-v1", "external_calls_enabled": False,
        "reason": "No outside model.", "monthly_budget": None,
    }  # fmt: skip
    assert set(AGENTS) == {a["agent_id"] for a in listed["items"]}


@pytest.mark.req("V3-09.08")
def test_the_risk_assistant_warns_and_suggests_escalation_from_the_records(world: World) -> None:
    halt = world.platform.halt(unresolved_exposure=True)
    world.platform.refused("RISK_LIMIT")
    world.platform.refused("HALTED")
    run = world.run("RISK_ASSISTANT", account_id=ACCOUNT)
    cited(run)
    assert run["status"] == "COMPLETED" and run["simulated"] is True
    assert set(kinds(run)) == {"FACT", "WARNING", "ESCALATION_SUGGESTION"}
    said = texts(run)
    assert "250000.00 INR" in said and "15000.00 INR" in said and "version 3" in said
    assert f"ACCOUNT halt is active since {halt['created_at']}" in said
    assert "HALTED, RISK_LIMIT" in said and "risk officer" in said
    assert "Only a risk officer can change a limit; the assistant cannot." in said
    assert {s["operation"] for s in run["sources"]} == {
        "getAccount", "getRiskPolicy", "listHalts", "listRiskEvents",
    }  # fmt: skip


@pytest.mark.req("V3-09.08")
def test_a_halt_of_another_account_is_not_this_accounts_warning(world: World) -> None:
    world.platform.halt(scope_id="acc_someoneelse")
    world.platform.halt(status="RESUMED")
    run = world.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert "WARNING" not in kinds(run)
    assert "No active halt and no refused order check were found" in texts(run)
    world.platform.halt(scope="TENANT", scope_id=None)
    assert "TENANT halt is active" in texts(world.run("RISK_ASSISTANT", account_id=ACCOUNT))


@pytest.mark.req("V3-09.09")
def test_the_execution_monitor_tickets_an_unknown_order_and_never_asks_to_resend(
    world: World,
) -> None:
    lost = world.platform.order("UNKNOWN")
    refused = world.platform.order("RISK_REJECTED", reason_codes=["RISK_LIMIT"])
    world.platform.order("FILLED", filled_quantity="10", remaining_quantity="0")
    world.platform.portfolio["reconciliation_status"] = "EXCEPTION"
    run = world.run("EXECUTION_MONITOR", account_id=ACCOUNT)
    cited(run)
    tickets = [s["text"] for s in run["statements"] if s["kind"] == "EXCEPTION_TICKET"]
    assert len(tickets) == 2
    assert lost["order_id"] in tickets[0] and "must not be sent a second time" in tickets[0]
    assert "reconciliation status is EXCEPTION" in tickets[1]
    assert (
        f"Order {refused['order_id']} was refused (RISK_REJECTED). Reason codes: RISK_LIMIT."
        in texts(run)
    )
    assert len([s for s in run["sources"] if s["operation"] == "listOrders"]) == 2


@pytest.mark.req("V3-09.09")
def test_the_monitor_says_so_when_nothing_needs_attention_and_when_it_cannot_look(
    world: World,
) -> None:
    quiet = world.run("EXECUTION_MONITOR", account_id=ACCOUNT)
    assert "None of this account's most recent orders needs attention." in texts(quiet)
    world.platform.down.add("oms")
    blind = world.run("EXECUTION_MONITOR", account_id=ACCOUNT)
    assert blind["absences"] == [{"operation": "listOrders", "reason": "NOT_YET_AVAILABLE"}]
    assert "needs attention" not in texts(blind), "nothing is said about orders it could not read"


@pytest.mark.req("V3-09.10")
def test_a_decision_is_explained_event_by_event_with_links_to_the_record(world: World) -> None:
    run = world.run("SUPPORT_EXPLAINER", decision_id=DECISION, question="Why was nothing traded?")
    cited(run)
    assert run["question"] == "Why was nothing traded?" and run["decision_id"] == DECISION
    said = [s["text"] for s in run["statements"]]
    assert said[0].startswith("The candidate was admitted at ")
    assert "Recorded reason codes: COST_EXCEEDS_EDGE; result: REJECTED." in said[1]
    assert "decision code: NO_TRADE; decision reason: COST_EXCEEDS_EDGE" in said[2]
    assert said[-1] == "The signed record of this decision is complete."
    assert {s["link"] for s in run["sources"]} == {f"/v1/decisions/{DECISION}/timeline"}


@pytest.mark.req("V3-09.10")
def test_an_incomplete_record_is_called_incomplete(world: World) -> None:
    world.platform.timelines[DECISION]["complete"] = False
    run = world.run("SUPPORT_EXPLAINER", decision_id=DECISION)
    assert run["statements"][-1]["kind"] == "WARNING"
    assert "not complete" in run["statements"][-1]["text"]


@pytest.mark.req("V3-09.04")
def test_the_product_specialist_states_terms_and_assumptions_of_an_open_product(
    world: World,
) -> None:
    run = world.run("PRODUCT_SPECIALIST", instrument_id=INSTRUMENT)
    cited(run)
    said = texts(run)
    assert "SIMBANK is EQUITY on SIM, quoted in INR." in said
    assert "steps of 0.05 and quantities in lots of 1." in said
    assert "SYNTHETIC: made by the simulator, not taken from a market." in said
    assert set(kinds(run)) == {"FACT", "ASSUMPTION", "WARNING"}


@pytest.mark.req("V3-09.04")
def test_a_product_that_is_not_open_in_the_beta_is_refused(world: World) -> None:
    assert "FUTURE" not in BETA_ASSET_CLASSES
    refused = world.ask("PRODUCT_SPECIALIST", instrument_id=FUTURE)
    assert refused.status_code == 403 and refused.json()["code"] == "NOT_ENTITLED"
    assert world.usage()["runs"] == 0


@pytest.mark.req("V3-09.01")
def test_the_orchestrator_plans_and_lists_only_attested_candidates_without_a_size(
    world: World,
) -> None:
    good = world.platform.candidate()
    rejected = world.platform.candidate(validator_result="REJECTED", decision_code="NO_TRADE",
                                        decision_reason="LOW_CONFIDENCE")  # fmt: skip
    stale = world.platform.candidate(expiry_time=stamp(NOW - timedelta(minutes=1)))
    run = world.run("ORCHESTRATOR", account_id=ACCOUNT)
    cited(run)
    steps = [s for s in run["statements"] if s["kind"] == "PLAN_STEP"]
    assert [s["suggested_agent"] for s in steps] == ["RISK_ASSISTANT", "EXECUTION_MONITOR"]
    [suggestion] = [s for s in run["statements"] if s["kind"] == "CANDIDATE_SUGGESTION"]
    assert suggestion["candidate_id"] == good["candidate_id"]
    assert (
        "It is not an order." in suggestion["text"]
        and "the risk check decides" in suggestion["text"]
    )
    assert "quantity is yours to set" in suggestion["text"]
    said = texts(run)
    assert (
        f"Candidate {rejected['candidate_id']} stands at NO_TRADE. Recorded reason: LOW_CONFIDENCE."
        in said
    )
    assert f"Candidate {stale['candidate_id']} stands at APPROVED" in said, (
        "expired: a fact, not a suggestion"
    )


@pytest.mark.req("V3-09.01")
def test_nothing_is_suggested_while_trading_is_halted(world: World) -> None:
    world.platform.candidate()
    world.platform.halt()
    run = world.run("ORCHESTRATOR", account_id=ACCOUNT)
    assert "CANDIDATE_SUGGESTION" not in kinds(run)
    assert "No candidate can become an order while it stands." in texts(run)


@pytest.mark.req("V3-09.11")
@pytest.mark.parametrize(
    "body",
    [
        {"agent_id": "RISK_ASSISTANT"},
        {"agent_id": "RISK_ASSISTANT", "instrument_id": INSTRUMENT},
        {"agent_id": "RISK_ASSISTANT", "account_id": ACCOUNT, "decision_id": DECISION},
        {"agent_id": "SUPPORT_EXPLAINER", "account_id": ACCOUNT},
        {"agent_id": "TRADER", "account_id": ACCOUNT},
        {"agent_id": "RISK_ASSISTANT", "account_id": ACCOUNT, "tools": ["createOrder"]},
        {"agent_id": "RISK_ASSISTANT", "account_id": ACCOUNT, "question": "x" * 1001},
    ],
)
def test_an_agent_works_only_on_its_own_kind_of_subject(world: World, body: dict[str, Any]) -> None:
    response = world.client.post("/v1/assistant/runs", json=body, headers=world.who() | world.key())
    assert response.status_code == 422 and response.json()["code"] == "VALIDATION_FAILED"
    assert not world.platform.requests, "nothing is read for a request that is not valid"
