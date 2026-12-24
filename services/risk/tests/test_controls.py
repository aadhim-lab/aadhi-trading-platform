"""Risk policies, mandates and the kill switch over the API, against a real database."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk.signing import verify_halt
from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .conftest import World, failed

R = models.Role


# Policies ------------------------------------------------------------------------------


@pytest.mark.req("V3-11.01")
def test_limits_are_versioned_and_need_the_version_they_replace(world: World) -> None:
    url = f"/v1/risk/policies/{world.account}"
    assert world.client.get(url, headers=world.trader).status_code == 404
    first = world.set_policy()
    assert (
        first.status_code == 200 and first.json()["version"] == 1 and first.headers["ETag"] == '"1"'
    )
    assert first.json()["limits"]["max_leverage"] == "1"
    assert world.set_policy().status_code == 412  # still says version 0
    second = world.set_policy(version=1, max_leverage="2")
    assert second.json()["version"] == 2 and second.json()["policy_id"] != first.json()["policy_id"]
    read = world.client.get(url, headers=world.trader)
    assert read.headers["ETag"] == '"2"' and read.json()["limits"]["max_leverage"] == "2"
    assert world.sql("SELECT count(*) FROM risk_policies WHERE account_id = %s", [world.account])[0][0] == 2  # fmt: skip
    # No If-Match at all is a validation error, and the currency of an account is fixed.
    bare = world.client.put(url, headers=world.officer | world.key(), json=limits())
    assert bare.status_code == 422
    dollars = world.client.put(url, headers=world.officer | world.key() | {"If-Match": '"2"'}, json=limits("USD"))  # fmt: skip
    assert dollars.status_code == 422
    # A repeated request with the same key answers the same and writes nothing new.
    headers = world.officer | world.key() | {"If-Match": '"2"'}
    third = world.client.put(url, headers=headers, json=limits(max_leverage="3"))
    again = world.client.put(url, headers=headers, json=limits(max_leverage="3"))
    assert third.json() == again.json() and again.json()["version"] == 3


@pytest.mark.req("V3-11.01")
def test_no_service_trader_or_ai_can_set_or_raise_a_limit(world: World) -> None:
    """Only a person holding the administrator or risk officer role changes limits, and even
    they cannot pass the platform ceilings."""
    url = f"/v1/risk/policies/{world.account}"
    match = {"If-Match": '"0"'}
    for headers in (
        world.trader,
        world.oms,
        world.h.service(world.tenant, "research"),
        world.h.user(world.tenant, R.RESEARCHER, R.PORTFOLIO_MANAGER, R.COMPLIANCE_OFFICER),
    ):
        refused = world.client.put(url, headers=headers | world.key() | match, json=limits())
        assert refused.status_code == 403
    no_mfa = world.h.user(world.tenant, R.RISK_OFFICER, mfa=False)
    assert world.client.put(url, headers=no_mfa | world.key() | match, json=limits()).status_code == 401  # fmt: skip
    for change in ({"max_leverage": "6"}, {"max_drawdown_pct": "51"}, {"price_collar_pct": "25"}, {"max_daily_loss": "0"}):  # fmt: skip
        too_loose = world.client.put(url, headers=world.officer | world.key() | match, json=limits(**change))  # fmt: skip
        assert too_loose.status_code == 422, change
    floaty: dict[str, Any] = limits()
    floaty["max_leverage"] = 1.5
    assert world.client.put(url, headers=world.officer | world.key() | match, json=floaty).status_code == 422  # fmt: skip
    assert world.sql("SELECT count(*) FROM risk_policies WHERE tenant_id = %s", [world.tenant])[0][0] == 0  # fmt: skip
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    world.set_policy()
    assert world.client.get(url, headers=stranger).status_code == 404


# Mandates ------------------------------------------------------------------------------


def mandate_terms(world: World, **changes: Any) -> dict[str, Any]:
    terms: dict[str, Any] = {
        "account_id": world.account,
        "strategy_version_ids": [new_id("strategy_version")],
        "instrument_ids": [world.instrument],
        "venue_ids": ["PAPER"],
        "mode": "PAPER",
        "max_capital": {"amount": "50000", "currency": "INR"},
        "max_loss": {"amount": "5000", "currency": "INR"},
        "time_windows": ["Mon-Fri 09:15-15:30 Asia/Kolkata"],
        "expires_at": (world.h.clock() + timedelta(days=30)).isoformat(),
    }
    return terms | changes


@pytest.mark.req("V3-13.07", "V3-11.02")
def test_a_mandate_is_proposed_approved_by_someone_else_and_revocable(world: World) -> None:
    proposed = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=mandate_terms(world))  # fmt: skip
    assert proposed.status_code == 201, proposed.text
    mandate = proposed.json()
    assert mandate["status"] == "PROPOSED" and mandate["approved_by"] is None
    assert len(mandate["terms_hash"]) == 64 and mandate["terms"]["venue_ids"] == ["PAPER"]
    url = f"/v1/mandates/{mandate['mandate_id']}"

    # In an organisation: not the trader, not a service, and not the proposer themselves.
    assert world.client.post(f"{url}/approve", headers=world.trader | world.key()).status_code == 403  # fmt: skip
    assert world.client.post(f"{url}/approve", headers=world.oms | world.key()).status_code == 403
    admin = world.h.user(world.tenant, R.TENANT_ADMIN, subject=new_id("user"))
    own = world.client.post("/v1/mandates", headers=admin | world.key(), json=mandate_terms(world))
    assert own.status_code == 201
    self_approval = world.client.post(f"/v1/mandates/{own.json()['mandate_id']}/approve", headers=admin | world.key())  # fmt: skip
    assert self_approval.status_code == 403

    approved = world.client.post(f"{url}/approve", headers=world.officer | world.key())
    assert approved.status_code == 200 and approved.json()["status"] == "APPROVED"
    assert approved.json()["approved_by"] and approved.json()["terms"] == mandate["terms"]
    assert world.client.post(f"{url}/approve", headers=world.officer | world.key()).status_code == 409  # fmt: skip

    listed = world.client.get("/v1/mandates", headers=world.trader, params={"account_id": world.account, "limit": 1}).json()  # fmt: skip
    assert len(listed["items"]) == 1 and listed["next_cursor"]
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    assert world.client.get("/v1/mandates", headers=stranger).json()["items"] == []
    assert world.client.post(f"{url}/revoke", headers=stranger | world.key()).status_code == 404

    revoked = world.client.post(f"{url}/revoke", headers=world.trader | world.key())
    assert revoked.status_code == 200 and revoked.json()["status"] == "REVOKED"
    assert world.client.post(f"{url}/revoke", headers=world.oms | world.key()).json()["status"] == "REVOKED"  # fmt: skip
    assert world.client.post(f"{url}/approve", headers=world.officer | world.key()).status_code == 409  # fmt: skip


@pytest.mark.req("V3-13.07")
def test_a_person_alone_in_a_personal_workspace_approves_their_own_mandate(world: World) -> None:
    owner = world.h.user(world.tenant, R.RETAIL_TRADER, R.RESEARCHER, R.TENANT_ADMIN,
                         account_ids=[world.account], subject=new_id("user"))  # fmt: skip
    proposed = world.client.post("/v1/mandates", headers=owner | world.key(), json=mandate_terms(world))  # fmt: skip
    approved = world.client.post(f"/v1/mandates/{proposed.json()['mandate_id']}/approve", headers=owner | world.key())  # fmt: skip
    assert approved.status_code == 200 and approved.json()["status"] == "APPROVED"


@pytest.mark.req("V3-13.07", "V3-11.02")
def test_a_mandate_cannot_be_live_unbounded_or_for_someone_elses_account(world: World) -> None:
    def propose(headers: dict[str, str] | None = None, **changes: Any) -> Any:
        return world.client.post("/v1/mandates", headers=(headers or world.trader) | world.key(),
                                 json=mandate_terms(world, **changes))  # fmt: skip

    for mode in ("ASSISTED", "AUTONOMOUS"):
        live = propose(mode=mode)
        assert live.status_code == 403 and live.json()["code"] == "LIVE_TRADING_DISABLED"
    assert propose(venue_ids=["ZERODHA"]).json()["code"] == "LIVE_TRADING_DISABLED"
    now = world.h.clock()
    for change in (
        {"expires_at": (now - timedelta(days=1)).isoformat()},
        {"expires_at": (now + timedelta(days=800)).isoformat()},
        {"max_loss": {"amount": "60000", "currency": "INR"}},
        {"max_loss": {"amount": "5000", "currency": "USD"}},
        {"max_capital": {"amount": "0", "currency": "INR"}},
        {"max_leverage": "9"},
        {"time_windows": ["whenever"]},
        {"instrument_ids": []},
        {"instrument_ids": [world.instrument, world.instrument]},
    ):
        assert propose(**change).status_code == 422, change
    assert propose(account_id=new_id("account")).status_code == 403
    assert propose(headers=world.oms).status_code == 403
    assert world.sql("SELECT count(*) FROM mandates WHERE tenant_id = %s", [world.tenant])[0][0] == 0  # fmt: skip


@pytest.mark.req("V3-11.02")
def test_an_expired_mandate_reads_as_expired_and_cannot_be_approved(world: World) -> None:
    proposed = world.client.post("/v1/mandates", headers=world.trader | world.key(),
                                 json=mandate_terms(world, expires_at=(world.h.clock() + timedelta(hours=1)).isoformat()))  # fmt: skip
    world.h.clock.advance(hours=2)
    listed = world.client.get("/v1/mandates", headers=world.officer).json()["items"]
    assert [m["status"] for m in listed] == ["EXPIRED"]
    late = world.client.post(f"/v1/mandates/{proposed.json()['mandate_id']}/approve", headers=world.officer | world.key())  # fmt: skip
    assert late.status_code == 409


# Halts ---------------------------------------------------------------------------------


@pytest.mark.req("V3-11.12", "V3-13.11")
def test_a_halt_is_signed_idempotent_and_refuses_new_orders_at_once(world: World) -> None:
    world.set_policy()
    resting = world.reserve()
    world.step(resting["reservation"]["reservation_id"], "confirm", intent_hash=resting["intent_hash"])  # fmt: skip
    key = world.key()
    body = {"scope": "ACCOUNT", "scope_id": world.account, "reason": "fat finger"}
    created = world.client.post("/v1/risk/halts", headers=world.trader | key, json=body)
    assert created.status_code == 201, created.text
    halt = created.json()
    assert halt["status"] == "ACTIVE" and halt["open_orders_at_halt"] == 1
    assert halt["unresolved_exposure"] is True and halt["cancel_requests_sent"] == 0
    assert halt["kill_epoch"] >= 1 and halt["tenant_id"] == world.tenant
    # Signed by the risk service: genuine verifies, altered or signed by another key does not.
    assert halt["signing_key_id"] == world.h.signer.key_id
    assert verify_halt(halt, world.h.signer.public_key)
    assert not verify_halt(halt | {"reason": "nothing to see"}, world.h.signer.public_key)
    assert not verify_halt(halt, Ed25519PrivateKey.generate().public_key())
    # Asked again, with the same key or a new one: the same halt, one event.
    assert world.client.post("/v1/risk/halts", headers=world.trader | key, json=body).json() == halt
    assert world.halt().json()["halt_id"] == halt["halt_id"]
    events = world.sql("SELECT envelope FROM outbox WHERE topic = 'risk.halt/v1' AND tenant_id = %s", [world.tenant])  # fmt: skip
    assert len(events) == 1 and events[0][0]["payload"]["halt_id"] == halt["halt_id"]

    refused = world.reserve()
    assert refused["outcome"] == "REJECTED" and refused["reason_codes"] == ["HALTED"]
    assert refused["kill_epoch"] == halt["kill_epoch"]
    # Another account of the same workspace trades on.
    other = new_id("account")
    world.h.portfolio.set(other, "1000000")
    world.set_policy(account=other)
    assert world.reserve(account_id=other)["outcome"] == "APPROVED"

    # The order manager cancels the resting order; cancels are never blocked by a halt.
    canceled = world.step(resting["reservation"]["reservation_id"], "release", reason="CANCELED")
    assert canceled.status_code == 200 and canceled.json()["status"] == "RELEASED"
    seen = world.client.get("/v1/risk/halts", headers=world.trader).json()["items"][0]
    assert seen["cancel_requests_sent"] == 1 and seen["unresolved_exposure"] is False


@pytest.mark.req("V3-10.01", "V3-11.12")
def test_an_approval_given_before_a_halt_is_refused_at_the_recheck(world: World) -> None:
    world.set_policy()
    decision = world.reserve()
    halt = world.halt().json()
    assert halt["kill_epoch"] > decision["kill_epoch"]
    recheck = world.step(decision["reservation"]["reservation_id"], "confirm", intent_hash=decision["intent_hash"])  # fmt: skip
    assert recheck.status_code == 423 and recheck.json()["code"] == "HALTED"
    status = world.sql("SELECT status FROM reservations WHERE reservation_id = %s", [decision["reservation"]["reservation_id"]])  # fmt: skip
    assert status == [("RELEASED",)]


@pytest.mark.req("V3-11.12", "V3-13.11")
def test_resume_needs_a_person_with_authority_a_note_and_reconciliation(world: World) -> None:
    world.set_policy()
    lost = world.reserve()
    rid = lost["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=lost["intent_hash"])
    world.step(rid, "unknown", evidence_ref="ord_timeout")
    halt = world.halt().json()
    url = f"/v1/risk/halts/{halt['halt_id']}/resume"
    ok = {"approval_note": "Reconciled against the venue.", "reconciliation_confirmed": True}

    assert world.client.post(url, headers=world.trader | world.key(), json=ok).status_code == 403
    assert world.client.post(url, headers=world.oms | world.key(), json=ok).status_code == 403
    unconfirmed = world.client.post(url, headers=world.officer | world.key(), json=ok | {"reconciliation_confirmed": False})  # fmt: skip
    assert unconfirmed.status_code == 422
    assert world.client.post(url, headers=world.officer | world.key(), json={"reconciliation_confirmed": True}).status_code == 422  # fmt: skip
    # An order whose outcome is unknown must be settled first.
    blocked = world.client.post(url, headers=world.officer | world.key(), json=ok)
    assert blocked.status_code == 409 and blocked.json()["reason_codes"] == ["UNKNOWN_ORDER"]
    world.step(rid, "release", reason="REJECTED", evidence_ref="venue: no such order")

    resumed = world.client.post(url, headers=world.officer | world.key(), json=ok)
    assert resumed.status_code == 200, resumed.text
    assert (
        resumed.json()["status"] == "RESUMED"
        and resumed.json()["resume_note"] == ok["approval_note"]
    )
    assert resumed.json()["resumed_by"] and resumed.json()["unresolved_exposure"] is False
    assert world.client.post(url, headers=world.officer | world.key(), json=ok).json()["status"] == "RESUMED"  # fmt: skip
    assert world.reserve()["outcome"] == "APPROVED"
    sequences = world.sql("SELECT envelope->'sequence' FROM outbox WHERE topic = 'risk.halt/v1' AND tenant_id = %s ORDER BY outbox_id", [world.tenant])  # fmt: skip
    assert sequences == [(0,), (1,)]
    assert world.client.post(f"/v1/risk/halts/{new_id('halt')}/resume", headers=world.officer | world.key(), json=ok).status_code == 404  # fmt: skip


@pytest.mark.req("V3-11.10")
def test_who_may_halt_which_scope(world: World) -> None:
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    assert world.halt(headers=stranger).status_code == 403
    assert world.halt("TENANT", headers=world.trader).status_code == 403
    assert world.halt("PLATFORM", headers=world.officer).status_code == 403
    assert world.halt("PLATFORM", headers=world.oms).status_code == 403
    for scope, scope_id in (("TENANT", world.account), ("ACCOUNT", None), ("STRATEGY", world.account), ("BOT", "bot_1")):  # fmt: skip
        body = {"scope": scope, "scope_id": scope_id, "reason": "x"}
        if scope == "ACCOUNT":
            body["scope_id"] = new_id("bot")
        assert world.client.post("/v1/risk/halts", headers=world.officer | world.key(), json=body).status_code == 422, scope  # fmt: skip
    assert world.client.post("/v1/risk/halts", headers=world.key(), json={"scope": "TENANT", "reason": "x"}).status_code == 401  # fmt: skip

    world.set_policy()
    strategy, bot = new_id("strategy_version"), new_id("bot")
    # A service may halt (an automatic safety stop); a strategy or bot halt stops only that.
    assert world.halt("STRATEGY", strategy, headers=world.oms).status_code == 201
    assert world.halt("BOT", bot, headers=world.trader).status_code == 201
    assert "kill_switch" in failed(world.reserve(strategy_version_id=strategy))
    assert "kill_switch" in failed(world.reserve(bot_id=bot))
    assert "kill_switch" not in failed(world.reserve(bot_id=new_id("bot")))
    assert world.reserve()["outcome"] == "APPROVED"
    assert world.halt("TENANT", headers=world.officer).status_code == 201
    assert world.reserve()["reason_codes"] == ["HALTED"]


@pytest.mark.req("V3-11.10", "V3-11.12")
def test_a_platform_halt_stops_every_tenant_and_only_platform_support_lifts_it(
    world: World,
) -> None:
    world.set_policy()
    support = world.h.user(new_id("tenant"), R.PLATFORM_SUPPORT)
    created = world.halt("PLATFORM", headers=support)
    assert created.status_code == 201, created.text
    halt = created.json()
    try:
        assert halt["tenant_id"] is None and halt["scope_id"] is None
        assert world.reserve()["reason_codes"] == ["HALTED"]
        seen = world.client.get("/v1/risk/halts", headers=world.trader).json()["items"]
        assert halt["halt_id"] in [h["halt_id"] for h in seen]
        ok = {"approval_note": "Incident closed.", "reconciliation_confirmed": True}
        url = f"/v1/risk/halts/{halt['halt_id']}/resume"
        assert (
            world.client.post(url, headers=world.officer | world.key(), json=ok).status_code == 403
        )
    finally:
        lifted = world.client.post(url, headers=support | world.key(), json=ok)
    assert lifted.status_code == 200 and lifted.json()["status"] == "RESUMED"
    assert world.reserve()["outcome"] == "APPROVED"


@pytest.mark.req("V3-11.12")
def test_an_account_halt_is_listed_only_to_those_with_the_account_or_oversight(
    world: World,
) -> None:
    assert world.halt().status_code in (200, 201)
    assert world.halt("TENANT", None, headers=world.officer).status_code in (200, 201)

    def scopes(headers: dict[str, str]) -> list[str]:
        page = world.client.get("/v1/risk/halts", headers=headers)
        assert page.status_code == 200, page.text
        # Platform halts left by other tests are everyone's to see; they are not the point here.
        return sorted(h["scope"] for h in page.json()["items"] if h["scope"] != "PLATFORM")

    colleague = world.h.user(world.tenant, R.PORTFOLIO_MANAGER, account_ids=[new_id("account")])
    assert scopes(colleague) == ["TENANT"]  # why orders stop, without another account's halt
    assert (
        scopes(world.trader) == scopes(world.officer) == scopes(world.oms) == ["ACCOUNT", "TENANT"]
    )
    assert scopes(world.h.user(new_id("tenant"), R.TENANT_ADMIN)) == []


@pytest.mark.req("V3-11.12", "V3-13.11")
def test_the_halt_list_can_be_asked_for_one_state_only(world: World) -> None:
    world.set_policy()
    ok = {"approval_note": "Reconciled against the venue.", "reconciliation_confirmed": True}
    lifted = world.halt().json()
    resumed = world.client.post(
        f"/v1/risk/halts/{lifted['halt_id']}/resume", headers=world.officer | world.key(), json=ok
    )
    assert resumed.status_code == 200, resumed.text
    active = world.halt().json()

    def listed(**params: str) -> list[tuple[str, str]]:
        response = world.client.get("/v1/risk/halts", headers=world.oms, params=params)
        assert response.status_code == 200, response.text
        return [(h["halt_id"], h["status"]) for h in response.json()["items"]]

    # Halts of the whole platform, made by other tests, are listed for every workspace too.
    assert (active["halt_id"], "ACTIVE") in listed(status="ACTIVE")
    assert (lifted["halt_id"], "RESUMED") in listed(status="RESUMED")
    assert {state for _, state in listed(status="ACTIVE")} == {"ACTIVE"}
    assert {state for _, state in listed(status="RESUMED")} == {"RESUMED"}
    assert sorted(listed()) == sorted(listed(status="ACTIVE") + listed(status="RESUMED"))
    wrong = world.client.get("/v1/risk/halts", headers=world.oms, params={"status": "PAUSED"})
    assert wrong.status_code == 422
