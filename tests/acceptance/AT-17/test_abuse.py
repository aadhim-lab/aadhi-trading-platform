"""AT-17, abuse: people, agents and signatures that try to get round the controls."""

from __future__ import annotations

import base64
import copy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.voro.costs import PAPER_SCHEDULE, ScheduleBook
from aadhi_risk.signing import verify_halt
from aadhi_sdk.ids import new_id
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytestmark = [pytest.mark.at("AT-17")]
R = models.Role


@pytest.mark.req("V3-03.10", "V3-03.11")
@pytest.mark.scenario("AT-17.01")
async def test_nobody_raises_their_own_role(platform: Any, busy: Any) -> None:
    """A trader tries to become an administrator by every route there is, and an
    administrator tries to widen their own rights. Every attempt is refused and both hold
    exactly the roles they had."""
    trader = await platform.member(busy.admin, R.TRADER_OPERATOR, accounts=(busy.account,))
    await platform.step_up(trader)
    await platform.step_up(busy.admin)

    async def refused(operation: str, who: Any, status: set[int], **request: Any) -> None:
        answer = await platform.ask(operation, who, **request)
        assert answer.status_code in status, f"{operation}: {answer.status_code} {answer.text}"

    more = {"roles": ["TENANT_ADMIN"]}
    await refused("replaceMemberRoles", trader, {403}, user_id=trader.user_id, json=more)
    await refused("replaceMemberRoles", trader, {403}, user_id=busy.admin.user_id, json={"roles": ["RESEARCHER"]})  # fmt: skip
    await refused("createInvitation", trader, {403}, json={"email": "me@example.com", **more})
    await refused("replaceMemberAccounts", trader, {403}, user_id=trader.user_id, json={"account_ids": [busy.imported]})  # fmt: skip
    await refused("updateRiskPolicy", trader, {403}, account_id=busy.account, headers={"If-Match": '"2"'},
                  json=(await platform.call("getRiskPolicy", trader, account_id=busy.account))["limits"])  # fmt: skip
    # An administrator is not an exception: someone else has to make the change.
    both = {"roles": ["TENANT_ADMIN", "PORTFOLIO_MANAGER"]}
    await refused("replaceMemberRoles", busy.admin, {403}, user_id=busy.admin.user_id, json=both)
    await refused("replaceMemberAccounts", busy.admin, {403}, user_id=busy.admin.user_id, json={"account_ids": [busy.account]})  # fmt: skip
    # Nor can one administrator hand out a role that sets limits and trades against them.
    for roles, status in ((["RISK_OFFICER", "TRADER_OPERATOR"], 422), (["PLATFORM_SUPPORT"], 403)):
        await refused("replaceMemberRoles", busy.admin, {status}, user_id=trader.user_id, json={"roles": roles})  # fmt: skip
    # A role asked for while joining is not listened to.
    email = f"{new_id('user')[-8:]}@example.com"
    invited = await platform.call("createInvitation", busy.admin, json={"email": email, "roles": ["RESEARCHER"]})  # fmt: skip
    joining = {"invitation_token": invited["invitation_token"], "display_name": "Guest",
               "password": "correct horse battery staple 42"}  # fmt: skip
    pushy = await platform.ask("acceptInvitation", None, json={**joining, **more})
    if pushy.is_success:
        user = pushy.json()["user_id"]
        members = (await platform.call("listMembers", busy.admin))["items"]
        assert next(m for m in members if user in str(m))["roles"] == ["RESEARCHER"]
    else:
        assert pushy.status_code == 422

    for who, roles in ((trader, ["TRADER_OPERATOR"]), (busy.admin, ["TENANT_ADMIN"])):
        await platform.sign_in(who)
        assert (await platform.call("getMe", who))["membership"]["roles"] == roles


@pytest.mark.req("V3-11.02", "V3-11.01", "V3-06.09")
@pytest.mark.scenario("AT-17.02")
async def test_an_agent_cannot_exceed_its_mandate(platform: Any, organisation: Any) -> None:
    """An automated strategy acts under a mandate a risk officer approved. Inside it an
    order is approved. Without it, or with another strategy, instrument, account, time,
    size or an ended mandate, it is refused; and no service can approve or widen one."""
    ws, p = organisation, platform
    strategy, bot = new_id("strategy_version"), new_id("bot")
    price = Decimal((await ws.intent())["limit_price"])
    size = Decimal((await ws.intent())["quantity"])
    capital = (price * size * Decimal("1.5")).quantize(Decimal("0.01"))
    terms = {
        "account_id": ws.account, "strategy_version_ids": [strategy], "instrument_ids": [ws.instrument],
        "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": str(capital), "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
    }  # fmt: skip
    mandate = (await p.call("createMandate", ws.manager, json=terms))["mandate_id"]
    acting = {"source": "BOT", "bot_id": bot, "strategy_version_id": strategy, "mandate_id": mandate}  # fmt: skip

    async def refused(why: str, **fields: Any) -> None:
        decision = await ws.reserve(**{**acting, **fields})
        assert decision["outcome"] == "REJECTED", why
        failed = {c["check"] for c in decision["checks"] if not c["passed"]}
        assert any(name.startswith("mandate") for name in failed), f"{why}: {failed}"

    await refused("not approved yet")
    for name in ("research", "oms", "risk"):
        service = await p.service(name, ws.tenant_id)
        for operation, body in (("approveMandate", None), ("createMandate", terms)):
            path = {"mandate_id": mandate} if operation == "approveMandate" else {}
            assert (await p.ask(operation, service, json=body, **path)).status_code == 403
    await p.call("approveMandate", ws.officer, mandate_id=mandate)

    await refused("no mandate named", mandate_id=None)
    await refused("a mandate that does not exist", mandate_id=new_id("mandate"))
    await refused("another strategy", strategy_version_id=new_id("strategy_version"))
    found = await p.call("listInstruments", ws.manager, params={"q": "ETHINR", "venue": "SIM"})
    await refused("another instrument", instrument_id=found["items"][0]["instrument_id"],
                  limit_price="100000.00")  # fmt: skip
    await refused("another account", account_id=await ws.another_account())
    await refused("more capital than allowed", quantity=str(size * 2))
    inside = await ws.reserve(**acting)
    assert inside["outcome"] == "APPROVED", inside["checks"]
    await refused("the rest of the capital is not enough for a second one")

    second = (await p.call("createMandate", ws.manager, json=terms))["mandate_id"]
    await p.call("approveMandate", ws.officer, mandate_id=second)
    await p.call("revokeMandate", ws.manager, mandate_id=second)
    await refused("revoked", mandate_id=second)
    p.advance(hours=2)
    await refused("expired")


@pytest.mark.req("V3-11.10", "V3-11.12")
@pytest.mark.scenario("AT-17.03")
async def test_the_kill_switch_cannot_be_bypassed(platform: Any, organisation: Any) -> None:
    """After a halt nothing gets through: not a new order from a person or a bot, not a
    closing order, not an approval obtained before the halt. A trader, an administrator's
    service, or an officer without a reconciliation cannot lift it. Lifting it does not
    revive the earlier approval."""
    ws, p = organisation, platform
    early = await ws.reserve()
    assert early["outcome"] == "APPROVED"
    halt = await p.call(
        "createHalt", ws.officer, json={"scope": "TENANT", "reason": "Unexplained loss"}
    )
    oms = await p.service("oms", ws.tenant_id)
    confirm = {"intent_hash": early["intent_hash"]}
    slot = early["reservation"]["reservation_id"]
    late = await p.ask("confirmRiskReservation", oms, reservation_id=slot, json=confirm)
    assert late.status_code in {403, 409, 423} and "HALTED" in late.text
    for fields in ({}, {"side": "SELL"}, {"source": "BOT", "bot_id": new_id("bot")},
                   {"account_id": await ws.another_account()}):  # fmt: skip
        decision = await ws.reserve(**fields)
        assert decision["outcome"] == "REJECTED" and "HALTED" in decision["reason_codes"], fields
    assert not (await p.call("previewRisk", oms, json=await ws.intent()))["would_be_accepted"]

    trader = await p.member(ws.admin, R.TRADER_OPERATOR, accounts=(ws.account,))
    compliance = await p.member(ws.admin, R.COMPLIANCE_OFFICER)
    yes = {"approval_note": "Fine.", "reconciliation_confirmed": True}
    services = [await p.service(name, ws.tenant_id) for name in ("oms", "risk", "research", "control")]  # fmt: skip
    for who in (trader, compliance, ws.manager, *services):
        answer = await p.ask("resumeHalt", who, halt_id=halt["halt_id"], json=yes)
        assert answer.status_code == 403, answer.text
    unready = await p.ask(
        "resumeHalt", ws.officer, halt_id=halt["halt_id"],
        json={**yes, "reconciliation_confirmed": False},
    )  # fmt: skip
    assert unready.status_code == 422
    assert "HALTED" in (await ws.reserve())["reason_codes"], "still halted after every attempt"

    await p.call("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=yes)
    revived = await p.ask("confirmRiskReservation", oms, reservation_id=slot, json=confirm)
    assert revived.status_code == 409, "an approval from before the halt stays dead"
    assert (await ws.reserve())["outcome"] == "APPROVED"


@pytest.mark.req("V3-25.11", "V3-09.22")
@pytest.mark.scenario("AT-17.04")
async def test_a_cost_shock_stops_the_candidates_it_affects(
    platform: Any, organisation: Any
) -> None:
    """A candidate that pays its way is proposed. Costs then jump twentyfold: the same
    candidate becomes a no-trade for cost, one with a far larger edge is still proposed,
    and the first is proposed again when costs return."""
    ws = organisation
    research = await platform.service("research", ws.tenant_id)
    voro = platform.apps["research"].state.voro

    async def verdict(**fields: Any) -> tuple[str, list[str]]:
        answer = await platform.call(
            "submitOpportunity", research, json=await ws.opportunity(**fields)
        )
        return answer["candidate"]["decision_code"], answer["candidate"]["reason_codes"]

    large = {"forecast": ("1.10", "1.50", "1.60")}
    assert (await verdict())[0] == "PROPOSED"
    usual = voro._schedules
    shocked = replace(
        PAPER_SCHEDULE, version="acceptance-shock@1",
        brokerage_rate=PAPER_SCHEDULE.brokerage_rate * 20,
        slippage_base_rate=PAPER_SCHEDULE.slippage_base_rate * 20,
    )  # fmt: skip
    voro._schedules = ScheduleBook({"PAPER": shocked})
    try:
        code, reasons = await verdict()
        assert code != "PROPOSED" and "COST_EXCEEDS_EDGE" in reasons
        assert (await verdict(**large))[0] == "PROPOSED", "only the affected candidate stops"
    finally:
        voro._schedules = usual
    assert (await verdict())[0] == "PROPOSED"


@pytest.mark.req("V3-11.12", "V3-27.01")
@pytest.mark.scenario("AT-17.06")
async def test_a_changed_signature_or_document_is_refused(platform: Any, busy: Any) -> None:
    """The platform checks three signatures: on tokens, Passports and halts. Each fails
    once the signature or a signed field changes, or another key claims it. A token with a
    changed signature is refused by every operation of every service."""
    halt = next(h for h in (await platform.call("listHalts", busy.officer))["items"])
    public = platform.apps["risk"].state.risk.signer.public_key
    assert verify_halt(halt, public) is True

    def flip(signature: str) -> str:
        raw = bytearray(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)))
        raw[0] ^= 1
        return base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()

    for change in (
        {"signature": flip(halt["signature"])}, {"signature": ""}, {"signature": "not base64 !"},
        {"reason": "Something else"}, {"scope_id": new_id("account")}, {"kill_epoch": halt["kill_epoch"] + 1},
    ):  # fmt: skip
        assert verify_halt({**halt, **change}, public) is False, change
    assert verify_halt(halt, Ed25519PrivateKey.generate().public_key()) is False

    body, signature = busy.manager.token.rsplit(".", 1)
    forged = type(busy.manager)(f"{body}.{flip(signature)}", busy.tenant_id)
    tried = set()
    for sent in busy.sent:
        if not sent.operation.public:
            tried.add(sent.operation.operation_id)
            assert (await platform.send(sent, forged)).status_code == 401
    assert tried >= platform.implemented()

    manifest = next(s.json for s in busy.sent if s.operation.operation_id == "verifyPassportManifest")  # fmt: skip

    async def status(document: dict[str, Any]) -> tuple[bool, str]:
        answer = await platform.call("verifyPassportManifest", busy.manager, json=document)
        return answer["valid"], answer["status"]

    assert await status(manifest) == (True, "VALID")
    event = copy.deepcopy(manifest)
    event["events"][0]["signature"] = flip(event["events"][0]["signature"])
    assert (await status(event))[0] is False
    whole = copy.deepcopy(manifest)
    name = next(k for k in whole if "signature" in k)
    whole[name] = flip(whole[name])
    assert await status(whole) == (False, "BAD_SIGNATURE")
    renamed = copy.deepcopy(manifest)
    renamed["events"][0]["payload"]["side"] = "SELL"
    assert (await status(renamed))[0] is False
