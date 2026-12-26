"""AT-01.18: access is decided by role and by attribute, one difference at a time.

The same request is allowed first, so each refusal has exactly one cause."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from aadhi_risk import cli as risk_cli
from aadhi_sdk.ids import new_id

from .._platform import Platform, R, Workspace, limits

pytestmark = [
    pytest.mark.scenario("AT-01.18"), pytest.mark.req("V3-03.10"), pytest.mark.at("AT-01"),
]  # fmt: skip
DCA = {
    "spec_version": 1, "kind": "DCA", "interval": "1h",
    "params": {"amount": "1500", "every_bars": 1}, "risk": {},
}  # fmt: skip
WHO = ("--reason", "Acceptance test", "--by", "acceptance")


@pytest.fixture
def register(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """The operator's command on the server, and the register as it was afterwards."""
    monkeypatch.setenv("AADHI_DATABASE_URL", platform.database.service_dsn("risk"))

    async def permits(action: str, *args: str) -> None:
        assert await asyncio.to_thread(risk_cli.main, ["permits", action, *args, *WHO]) == 0

    yield permits
    platform.sql("DELETE FROM risk.permits WHERE decided_by = 'acceptance'")


async def test_a_request_is_held_to_every_attribute(
    platform: Platform, organisation: Workspace, register: Callable[..., Any]
) -> None:
    p, ws = platform, organisation

    async def placed(who: Any, **fields: Any) -> int:
        order = await p.ask("submitOrder", who, json=await ws.order(**fields))
        assert not order.is_success or order.json()["state"] == "FILLED", order.text
        return int(order.status_code)

    assert await placed(ws.manager) == 202
    # Role: without a trading role nobody trades, and nobody can give them an account to trade.
    trader = await p.member(ws.admin, R.TRADER_OPERATOR, accounts=(ws.account,))
    researcher = await p.member(ws.admin, R.RESEARCHER)
    given = await p.ask(
        "replaceMemberAccounts", await p.step_up(ws.admin), user_id=researcher.user_id,
        json={"account_ids": [ws.account]},
    )  # fmt: skip
    assert given.status_code == 422, given.text
    assert await placed(trader) == 202
    assert await placed(researcher) == 403
    # Account: the same role, in the same workspace, without the account.
    colleague = await p.member(ws.admin, R.TRADER_OPERATOR, accounts=(await ws.another_account(),))
    assert await placed(colleague) in {403, 404}
    # Workspace: the same role in another one.
    stranger = await Workspace.create(p)
    await stranger.open_accounts()
    assert await placed(stranger.manager) in {403, 404}

    # Mode, venue and strategy version are those of the mandate a bot trades under.
    strategy, other = [await ws.strategy_version(DCA, "DCA", name) for name in ("One", "Two")]
    here = await ws.mandate(strategy, venue_ids=["PAPER"])
    bot = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy,
           "mandate_id": here}  # fmt: skip

    async def failed(**fields: Any) -> set[str]:
        decision = await ws.reserve(**(bot | fields))
        assert (decision["outcome"] == "APPROVED") == all(c["passed"] for c in decision["checks"])
        return {c["check"] for c in decision["checks"] if not c["passed"]}

    assert await failed() == set()
    assert await failed(strategy_version_id=other) == {"mandate_scope"}
    assert "mandate_scope" in await failed(mode="ASSISTED")
    terms = {"account_id": ws.account, "strategy_version_ids": [strategy], "mode": "PAPER",
             "instrument_ids": [ws.instrument], "venue_ids": ["NSE"],
             "max_capital": {"amount": "50000", "currency": "INR"},
             "max_loss": {"amount": "5000", "currency": "INR"},
             "expires_at": "2099-01-01T00:00:00Z"}  # fmt: skip
    elsewhere = await p.ask("createMandate", ws.manager, json=terms)
    assert elsewhere.json()["code"] == "LIVE_TRADING_DISABLED", elsewhere.text

    # Venue and product, for everybody: what the register no longer allows opens nothing.
    await register("suspend", "--legal-rule", "CRYPTO_SPOT:GENERATED")
    assert await failed() == {"legal_rule_in_force"}
    await register(
        "allow", "--legal-rule", "CRYPTO_SPOT:GENERATED", "--no-end-date", "--evidence", "test"
    )
    assert await failed() == set()
    await register("suspend", "--connector", "SIM")
    assert await failed() == {"connector_in_force"}


async def test_a_decision_is_for_the_version_somebody_read(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    policy = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    old = {"If-Match": f'"{policy["version"]}"'}
    await p.call("updateRiskPolicy", ws.officer, account_id=ws.account, json=limits(), headers=old)
    late = await p.ask(
        "updateRiskPolicy", ws.officer, account_id=ws.account, json=limits(), headers=old
    )
    assert late.status_code in {409, 412}, late.text

    made = await p.call(
        "createStrategy", ws.manager, json={"name": "New", "kind": "DCA", "spec": DCA}
    )
    version = await p.call(
        "createStrategyVersion", ws.manager, strategy_id=made["strategy_id"], json={"spec": DCA}
    )
    another = await p.ask(
        "decideStrategyVersion", ws.officer, strategy_version_id=version["strategy_version_id"],
        json={"spec_hash": "0" * 64, "decision": "APPROVE"},
    )  # fmt: skip
    assert another.status_code in {409, 422}, another.text


async def test_an_event_is_held_to_its_attributes(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    await p.call("submitOrder", ws.manager, json=await ws.order())
    await p.deliver()
    [fill, *_] = [
        event
        for _, body in p.deliveries["ledger"]
        for event in body["events"]
        if event["event_type"] == "trade.fill/v1" and event["tenant_id"] == ws.tenant_id
    ]
    stranger = await Workspace.create(p)
    oms = await p.service("oms", ws.tenant_id)

    async def answer(who: Any, **changes: Any) -> int:
        body = {"events": [{**fill, "event_id": new_id("event"), **changes}]}
        return int((await p.ask("applyLedgerEvents", who, json=body)).status_code)

    before = p.everything_of(ws.tenant_id)
    again = await p.call("applyLedgerEvents", oms, json={"events": [fill]})
    assert (again["applied"], again["duplicates"]) == (0, 1), "it is taken, and was known"
    assert await answer(ws.manager) == 403, "a person sends no events"
    assert await answer(await p.service("research", ws.tenant_id)) == 403, "nor another service"
    assert await answer(await p.service("oms", stranger.tenant_id)) in {403, 422}
    assert await answer(oms, tenant_id=stranger.tenant_id) in {403, 422}
    assert await answer(oms, simulated=False) in {403, 422}, "nothing but simulated results"
    assert await answer(oms, partition_key=await ws.another_account()) in {403, 422}
    before = p.everything_of(ws.tenant_id)
    assert await answer(oms, producer="research") in {403, 422}
    assert p.everything_of(ws.tenant_id) == before
