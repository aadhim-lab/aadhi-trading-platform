"""AT-06.18: what no mandate covers is refused, one difference at a time.

The same order is approved first, so each refusal has exactly one cause. The leverage of the
account's own policy is tested in ``test_risk_invariants.py``; here it is the mandate's cap."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_sdk.ids import new_id

from .._platform import Platform, Workspace

pytestmark = [pytest.mark.scenario("AT-06.18"), pytest.mark.req("V3-11.02", "V3-10.01")]
DCA = {
    "spec_version": 1, "kind": "DCA", "interval": "1h",
    "params": {"amount": "1500", "every_bars": 1}, "risk": {},
}  # fmt: skip


async def test_an_automated_order_outside_its_mandate_is_refused(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    strategy = await ws.strategy_version(DCA, "DCA", "Every hour")
    mandate = await ws.mandate(strategy)
    bot = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy}

    async def refused(**fields: Any) -> tuple[set[str], list[str]]:
        decision = await ws.reserve(**{**bot, "mandate_id": mandate, **fields})
        assert decision["outcome"] == "REJECTED" and decision.get("reservation") is None
        return {c["check"] for c in decision["checks"] if not c["passed"]}, decision["reason_codes"]

    covered = await ws.reserve(**bot, mandate_id=mandate)
    assert covered["outcome"] == "APPROVED", covered["checks"]
    scope = ({"mandate_scope"}, ["INELIGIBLE"])
    nobody = ({"mandate_approved"}, ["INELIGIBLE"])

    # Another instrument, another account, a strategy the mandate does not name.
    found = await p.call("listInstruments", ws.manager, params={"q": "ETHINR", "venue": "SIM"})
    other = found["items"][0]["instrument_id"]
    quote = (await p.call("getQuotes", ws.manager, params={"instrument_ids": other}))["items"][0]
    terms = await p.call("getInstrument", ws.manager, instrument_id=other)
    assert scope == await refused(
        instrument_id=other, limit_price=quote["ask"], quantity=terms["min_quantity"]
    )
    assert await refused(account_id=await ws.another_account()) == scope
    assert await refused(strategy_version_id=new_id("strategy_version")) == scope

    # A mandate for other hours, or with less leverage than the order takes.
    tomorrow = (p.market_clock() + timedelta(days=1, hours=12)).strftime("%a")
    hours = await ws.mandate(strategy, time_windows=[f"{tomorrow}-{tomorrow} 00:00-00:01 UTC"])
    assert (await refused(mandate_id=hours))[0] == {"mandate_time_window"}
    careful = await ws.mandate(strategy, max_leverage="0.000001")
    assert await refused(mandate_id=careful) == ({"mandate_max_leverage"}, ["RISK_LIMIT"])

    # No mandate, one nobody has heard of, one not approved, one withdrawn.
    assert await refused(mandate_id=None) == nobody
    assert await refused(mandate_id=new_id("mandate")) == nobody
    given = next(m for m in (await p.call("listMandates", ws.manager))["items"] if m["mandate_id"] == mandate)["terms"]  # fmt: skip
    proposed = (await p.call("createMandate", ws.manager, json=given))["mandate_id"]
    assert await refused(mandate_id=proposed) == nobody
    withdrawn = await ws.mandate(strategy)
    await p.call("revokeMandate", ws.manager, mandate_id=withdrawn)
    assert await refused(mandate_id=withdrawn) == nobody

    # Mode and venue are part of the mandate. None can be proposed for real money or for a
    # venue that would take it, and no order can ask for it.
    for change in ({"mode": "ASSISTED"}, {"mode": "AUTONOMOUS"}, {"venue_ids": ["NSE"]}):
        answer = await p.ask("createMandate", ws.manager, json={**given, **change})
        assert answer.json()["code"] == "LIVE_TRADING_DISABLED", (change, answer.text)
    for mode in ("ASSISTED", "AUTONOMOUS"):
        assert "LIVE_TRADING_DISABLED" in (await refused(mode=mode))[1]

    # The permission ends by itself.
    # Day by day, as a price is seen in life: after six days in one step the generated price
    # can be more than a fifth away, and the data service holds such a jump back at first.
    for _ in range(6):
        p.advance(days=1)
        await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument})
    checks, reasons = await refused()
    assert "mandate_not_expired" in checks and "EXPIRED" in reasons


@pytest.mark.req("V3-06.07")
async def test_a_bot_needs_a_registered_and_approved_strategy_version(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    made = await p.call(
        "createStrategy", ws.manager, json={"name": "New", "kind": "DCA", "spec": DCA}
    )
    version = await p.call(
        "createStrategyVersion", ws.manager, strategy_id=made["strategy_id"], json={"spec": DCA}
    )

    async def ask_for_bot(name: str) -> Any:
        return await p.ask(
            "createBot", ws.manager,
            json={"name": "Bot", "account_id": ws.account, "strategy_version_id": name,
                  "mandate_id": await ws.mandate(name), "instrument_ids": [ws.instrument],
                  "schedule": {"kind": "CONTINUOUS"},
                  "parameters": {"capital": {"amount": "20000", "currency": "INR"}}},
        )  # fmt: skip

    assert (await ask_for_bot(new_id("strategy_version"))).status_code == 404
    bot = (await ask_for_bot(version["strategy_version_id"])).json()
    start = await p.ask("controlBot", ws.manager, bot_id=bot["bot_id"], action="start")
    assert start.status_code == 409 and "approved" in start.json()["detail"], start.text
    assert (await p.call("getBot", ws.manager, bot_id=bot["bot_id"]))["state"] == "STOPPED"
