"""AT-01, the portfolio manager: their accounts, their proposals, other people's approval."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id


@pytest.mark.at("AT-01")
@pytest.mark.scenario("AT-01.10")
@pytest.mark.req("V3-03.03", "V3-09.19", "V3-03.11")
async def test_a_manager_proposes_for_their_own_accounts_and_others_approve(
    platform: Any, organisation: Any
) -> None:
    """A second manager is given one of two accounts. They see and use only that one. They
    propose a budget and cannot approve it or change the limits. Once the risk officer has
    approved it, an allocation is worked out inside the budget, places nothing, and an
    order past the account's limit is refused although the manager asked for it."""
    ws, p = organisation, platform
    given, other = await ws.another_account(), ws.account
    second = await p.member(ws.admin, models.Role.PORTFOLIO_MANAGER, accounts=(given,))
    seen = {a["account_id"] for a in (await p.call("listAccounts", second))["items"]}
    assert seen == {given}
    assert (await p.ask("getPortfolio", second, account_id=other)).status_code in {403, 404}
    assert (
        await p.ask("submitOrder", second, json=await ws.order(account_id=other))
    ).status_code in {403, 404}

    strategy = new_id("strategy_version")
    budget = {
        "account_id": given, "strategy_version_ids": [strategy], "instrument_ids": [ws.instrument],
        "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": "50000", "currency": "INR"},
        "max_loss": {"amount": "1000", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(days=5)).isoformat(),
    }  # fmt: skip
    elsewhere = await p.ask("createMandate", second, json={**budget, "account_id": other})
    assert elsewhere.status_code in {403, 404}
    mandate = (await p.call("createMandate", second, json=budget))["mandate_id"]
    allocation = {
        "account_id": given, "mandate_id": mandate, "strategy_version_id": strategy,
        "targets": [{"instrument_id": ws.instrument, "weight_pct": "50"}],
    }  # fmt: skip
    early = await p.ask("proposeRebalance", second, json=allocation)
    if early.is_success:
        assert {line["action"] for line in early.json()["lines"]} == {"BLOCKED"}, early.text
    assert (await p.ask("approveMandate", second, mandate_id=mandate)).status_code == 403
    looser = await p.ask(
        "updateRiskPolicy", second, account_id=given, json=limits(max_order_notional="1000000"),
        headers={"If-Match": '"1"'},
    )  # fmt: skip
    assert looser.status_code == 403
    await p.call("approveMandate", ws.officer, mandate_id=mandate)

    proposal = await p.call("proposeRebalance", second, json=allocation)
    [line] = proposal["lines"]
    assert line["action"] == "BUY" and proposal["simulated"] is True, proposal
    assert Decimal(proposal["capital"]["amount"]) <= 50000
    quote = await p.call("getQuotes", second, params={"instrument_ids": ws.instrument})
    price = Decimal(quote["items"][0]["ask"])
    assert 0 < Decimal(line["quantity"]) * price <= 25000 * Decimal("1.02")
    orders = await p.call("listOrders", second, params={"account_id": given})
    assert orders["items"] == [], "a proposal places nothing"

    terms = await p.call("getInstrument", second, instrument_id=ws.instrument)
    lot = Decimal(terms["min_quantity"])
    too_much = str((150000 / price // lot + 1) * lot)
    refused = await p.call(
        "submitOrder", second, json=await ws.order(account_id=given, quantity=too_much)
    )
    assert refused["state"] == "RISK_REJECTED" and refused["reason_codes"] == ["RISK_LIMIT"]
