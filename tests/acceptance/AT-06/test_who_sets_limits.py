"""AT-06.25: who can raise a hard limit, and what cannot (V3-11.01). Everything is simulated."""

from __future__ import annotations

import asyncio
import importlib
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id

pytestmark = [
    pytest.mark.at("AT-06"), pytest.mark.req("V3-11.01"), pytest.mark.scenario("AT-06.25"),
]  # fmt: skip
R = models.Role
SETTERS = {R.TENANT_ADMIN, R.RISK_OFFICER}
WIDE = limits(max_order_notional="90000000", max_position_notional="90000000", max_gross_exposure="90000000")  # fmt: skip


def policies(p: Any, account: str) -> list[tuple[Any, ...]]:
    return list(
        p.sql(
            "SELECT version, limits::text, created_by FROM risk.risk_policies "
            "WHERE account_id = %s ORDER BY version", [account],
        )
    )  # fmt: skip


async def test_no_service_role_or_mandate_raises_a_hard_limit(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    before = policies(p, ws.account)
    assert [row[2] for row in before] == [ws.officer.user_id]

    # Every service there is: the ones that run models, strategies and bots among them.
    callers = {name: await p.service(name, ws.tenant_id) for name in p.service_secrets}
    assert {"assistant", "research", "oms", "risk"} <= set(callers)
    # Every role an organisation can give a person but the two that set limits. Support and
    # strategy publishers are named by the platform's operator, and a retail trader is the
    # owner of a workspace of their own.
    for role in set(R) - SETTERS - {R.PLATFORM_SUPPORT, R.STRATEGY_PUBLISHER, R.RETAIL_TRADER}:
        callers[role.value] = await p.member(ws.admin, role)
    for name, caller in callers.items():
        for version in ("0", "1"):
            answer = await p.ask(
                "updateRiskPolicy", caller, account_id=ws.account, json=WIDE,
                headers={"If-Match": f'"{version}"'},
            )  # fmt: skip
            assert answer.status_code == 403, (name, answer.text)
    assert policies(p, ws.account) == before

    # An approved mandate may name far more capital than the limits. It is a second limit and
    # never a way round the first.
    strategy = new_id("strategy_version")
    mandate = await p.call("createMandate", ws.manager, json={
        "account_id": ws.account, "strategy_version_ids": [strategy],
        "instrument_ids": [ws.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": "90000000", "currency": "INR"},
        "max_loss": {"amount": "90000000", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
    })  # fmt: skip
    await p.call("approveMandate", ws.officer, mandate_id=mandate["mandate_id"])
    acting = {
        "source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy,
        "mandate_id": mandate["mandate_id"],
    }  # fmt: skip
    small = await ws.intent()
    most = Decimal(limits()["max_order_notional"]["amount"])
    times = most // (Decimal(small["limit_price"]) * Decimal(small["quantity"])) + 2
    beyond = str(times * Decimal(small["quantity"]))
    # The same facts get the same answer, however often and by whomever they are asked.
    with p.market_standing_still():
        answers = await asyncio.gather(
            *(ws.reserve(**acting, quantity=beyond) for _ in range(5)), ws.reserve(quantity=beyond)
        )
    for answer in answers:
        assert answer["outcome"] == "REJECTED" and "RISK_LIMIT" in answer["reason_codes"]
        [check] = [c for c in answer["checks"] if c["check"] == "max_order_notional"]
        assert not check["passed"] and Decimal(check["limit"]) == most
    assert len({tuple(a["reason_codes"]) for a in answers}) == 1
    inside = await ws.reserve(**acting)
    assert inside["outcome"] == "APPROVED", inside["checks"]
    assert policies(p, ws.account) == before


async def test_a_guided_plan_and_its_autopilot_raise_no_hard_limit(platform: Any) -> None:
    autopilot = importlib.import_module("tests.acceptance.AT-17.test_autopilot")
    away = await autopilot.Away.start(platform)
    set_ = policies(platform, away.account)
    # What limits the account has were set by the person, in their own name.
    assert {row[2] for row in set_} == {away.person.user_id}
    await away.day()
    assert policies(platform, away.account) == set_
