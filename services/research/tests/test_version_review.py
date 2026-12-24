"""Step 7 of a strategy's way to running: one fixed version is approved, in an organisation
by a second person, and only an approved version can be rolled back to."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy.service import NEEDS_SECOND_PERSON
from aadhi_sdk.ids import new_id

from .conftest import TREND_SPEC, World

R = models.Role
pytestmark = [pytest.mark.req("V3-08.07"), pytest.mark.at("AT-14")]


def stop_at(pct: str) -> dict[str, Any]:
    spec = copy.deepcopy(TREND_SPEC)
    spec["risk"] = {"stop_loss_pct": pct}
    return spec


def decide(world: World, version: dict[str, Any], decision: str = "APPROVE", *, role: models.Role = R.RISK_OFFICER, expect: int = 200, **changes: Any) -> dict[str, Any]:  # fmt: skip
    subject = changes.pop("subject", None)
    body = {"spec_hash": version["spec_hash"], "decision": decision} | changes
    response = world.client.post(
        f"/v1/strategy-versions/{version['strategy_version_id']}/decision",
        json=body, headers=world.headers(role, subject=subject),
    )  # fmt: skip
    assert response.status_code == expect, response.text
    return response.json()  # type: ignore[no-any-return]


def roll_back(world: World, strategy_id: str, version: dict[str, Any], *, expect: int = 200, headers: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    response = world.client.post(
        f"/v1/strategies/{strategy_id}/rollback", headers=headers or world.headers(),
        json={"strategy_version_id": version["strategy_version_id"], "spec_hash": version["spec_hash"]},
    )  # fmt: skip
    assert response.status_code == expect, response.text
    return response.json()  # type: ignore[no-any-return]


def held(strategy: dict[str, Any], version: dict[str, Any]) -> dict[str, Any]:
    return next(v for v in strategy["versions"] if v["strategy_version_id"] == version["strategy_version_id"])  # fmt: skip


def test_a_new_version_is_not_approved_and_a_second_person_approves_it(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    version = world.version(strategy_id)
    assert version.get("review") is None
    officer = new_id("user")
    strategy = decide(
        world, version, subject=officer, note="Read the rules and the walk-forward test."
    )
    review = held(strategy, version)["review"]
    assert review["status"] == "APPROVED" and review["independent"] is True
    assert review["decided_by"] == officer != version["created_by"]
    assert review["spec_hash"] == version["spec_hash"] and review["decided_at"]
    assert review["note"] == "Read the rules and the walk-forward test."
    assert strategy["current_version_id"] == version["strategy_version_id"]
    # What the bot runtime reads carries the approval.
    detail = world.client.get(
        f"/v1/strategy-versions/{version['strategy_version_id']}", headers=world.headers(key=None)
    ).json()
    assert detail["version"]["review"]["status"] == "APPROVED"


@pytest.mark.parametrize("role", [R.RESEARCHER, R.TENANT_ADMIN])
def test_in_an_organisation_the_author_cannot_approve_their_own_version(world: World, role: models.Role) -> None:  # fmt: skip
    strategy_id = world.strategy()["strategy_id"]
    version = world.version(strategy_id)
    refused = decide(world, version, role=role, subject=world.author, expect=403)
    # The refusal says who can do it and how to get there.
    assert refused["detail"] == NEEDS_SECOND_PERSON and "second person" in refused["detail"]
    assert world.client.get(f"/v1/strategies/{strategy_id}", headers=world.headers(key=None)).json()["versions"][0].get("review") is None  # fmt: skip


@pytest.mark.parametrize("role", [R.RESEARCHER, R.PORTFOLIO_MANAGER, R.COMPLIANCE_OFFICER])
def test_a_second_person_without_the_reviewing_role_cannot_approve(world: World, role: models.Role) -> None:  # fmt: skip
    version = world.version(world.strategy()["strategy_id"])
    assert decide(world, version, role=role, subject=new_id("user"), expect=403)["detail"] == NEEDS_SECOND_PERSON  # fmt: skip


def test_a_personal_workspace_is_not_locked_out_and_its_review_is_never_called_independent(world: World) -> None:  # fmt: skip
    """One person, so nobody else can review. Their own review is recorded as their own."""
    alone = world.headers(R.RETAIL_TRADER, subject=world.author)
    made = world.client.post("/v1/strategies", headers=alone, json={"name": "Mine", "kind": "TREND_FOLLOWING", "spec": TREND_SPEC})  # fmt: skip
    assert made.status_code == 201, made.text
    made = world.client.post(f"/v1/strategies/{made.json()['strategy_id']}/versions", headers=world.headers(R.RETAIL_TRADER, subject=world.author), json={"spec": TREND_SPEC})  # fmt: skip
    assert made.status_code == 201, made.text
    version = made.json()
    strategy = decide(world, version, role=R.RETAIL_TRADER, subject=world.author)
    review = held(strategy, version)["review"]
    assert review["status"] == "APPROVED" and review["independent"] is False
    assert review["decided_by"] == version["created_by"]


def test_the_decision_names_the_hash_and_is_made_once(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    version = world.version(strategy_id)
    decide(world, version, spec_hash="0" * 64, expect=409)
    officer = new_id("user")
    decide(world, version, "REJECT", subject=officer)
    decide(world, version, "REJECT", subject=officer)  # the same decision sent again
    again = decide(world, version, "APPROVE", subject=officer, expect=409)
    assert "already rejected" in again["detail"] and "new version" in again["detail"]
    decide(world, version, "APPROVE", subject=new_id("user"), expect=409)
    strategy = world.client.get(f"/v1/strategies/{strategy_id}", headers=world.headers(key=None)).json()  # fmt: skip
    assert strategy["versions"][0]["review"]["status"] == "REJECTED"
    assert strategy.get("current_version_id") is None  # a rejected version is never in force


def test_a_changed_strategy_is_a_new_version_that_needs_its_own_approval(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)
    decide(world, first)
    second = world.version(strategy_id, stop_at("12"))
    assert second.get("review") is None and second["spec_hash"] != first["spec_hash"]
    strategy = world.client.get(f"/v1/strategies/{strategy_id}", headers=world.headers(key=None)).json()  # fmt: skip
    # The earlier approval still covers the earlier version only, and it stays in force.
    assert [v.get("review") is not None for v in strategy["versions"]] == [True, False]
    assert strategy["current_version_id"] == first["strategy_version_id"]
    # The approval of one version cannot be spent on the other.
    decide(world, second, spec_hash=first["spec_hash"], expect=409)


def test_rollback_goes_only_to_an_approved_version(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id)
    second = world.version(strategy_id, stop_at("12"))
    third = world.version(strategy_id, stop_at("15"))
    fourth = world.version(strategy_id, stop_at("18"))
    decide(world, first)
    decide(world, second, "REJECT")
    assert decide(world, third)["current_version_id"] == third["strategy_version_id"]
    for unapproved in (second, fourth):  # one rejected, one never reviewed
        refused = roll_back(world, strategy_id, unapproved, expect=409)
        assert "Only an approved version" in refused["detail"]
    roll_back(world, strategy_id, first | {"spec_hash": third["spec_hash"]}, expect=409)
    assert (
        roll_back(world, strategy_id, first)["current_version_id"] == first["strategy_version_id"]
    )
    # Rolling back approved nothing and changed no version.
    strategy = world.client.get(f"/v1/strategies/{strategy_id}", headers=world.headers(key=None)).json()  # fmt: skip
    assert [(v.get("review") or {}).get("status") for v in strategy["versions"]] == ["APPROVED", "REJECTED", "APPROVED", None]  # fmt: skip
    # A version of another strategy is not found here, and a stranger rolls nothing back.
    other = world.version(world.strategy()["strategy_id"], stop_at("9"))
    roll_back(world, strategy_id, other, expect=404)
    roll_back(world, strategy_id, third, expect=403, headers=world.headers(R.RESEARCHER, subject=new_id("user")))  # fmt: skip
    roll_back(world, strategy_id, third, headers=world.headers(R.RISK_OFFICER))


def test_a_suspended_strategy_has_no_version_approved_and_other_tenants_see_nothing(world: World) -> None:  # fmt: skip
    strategy_id = world.strategy()["strategy_id"]
    version = world.version(strategy_id)
    response = world.client.post(
        f"/v1/strategy-versions/{version['strategy_version_id']}/decision",
        json={"spec_hash": version["spec_hash"], "decision": "APPROVE"},
        headers=world.headers(R.RISK_OFFICER, tenant=new_id("tenant")),
    )  # fmt: skip
    assert response.status_code == 404
    assert world.client.post(f"/v1/strategies/{strategy_id}/suspend", headers=world.headers()).status_code == 200  # fmt: skip
    assert "suspended" in decide(world, version, expect=409)["detail"]
    decide(world, version, "REJECT")  # refusing it is still possible


def test_the_reviewer_reads_the_version_itself_in_words_not_the_later_draft(world: World) -> None:
    strategy_id = world.strategy()["strategy_id"]
    first = world.version(strategy_id, stop_at("9"))
    world.version(strategy_id, stop_at("12"))  # the draft has moved on
    officer = world.headers(R.RISK_OFFICER, key=None)
    detail = world.client.get(f"/v1/strategy-versions/{first['strategy_version_id']}", headers=officer).json()  # fmt: skip
    draft = world.client.get(f"/v1/strategies/{strategy_id}", headers=officer).json()["summary"]
    assert "9" in detail["summary"] and "12" not in detail["summary"]
    assert "12" in draft and detail["summary"] != draft


def test_saving_my_rules_again_under_a_colleagues_name_does_not_let_me_approve_them(world: World) -> None:  # fmt: skip
    strategy_id = world.strategy()["strategy_id"]
    writer, colleague = new_id("user"), new_id("user")

    def save(spec: dict[str, Any], who: str) -> dict[str, Any]:
        made = world.client.post(f"/v1/strategies/{strategy_id}/versions", json={"spec": spec}, headers=world.headers(R.TENANT_ADMIN, subject=who))  # fmt: skip
        assert made.status_code == 201, made.text
        return made.json()  # type: ignore[no-any-return]

    save(stop_at("9"), writer)
    save(stop_at("12"), writer)
    again = save(stop_at("9"), colleague)  # the same rules, saved by somebody else
    assert again["created_by"] == colleague
    assert decide(world, again, role=R.TENANT_ADMIN, subject=writer, expect=403)["detail"] == NEEDS_SECOND_PERSON  # fmt: skip
    decide(world, again, role=R.TENANT_ADMIN, subject=colleague, expect=403)
    review = held(decide(world, again, subject=new_id("user")), again)["review"]
    assert review["independent"] is True
