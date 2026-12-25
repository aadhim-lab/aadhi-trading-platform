"""AT-06.05 on the whole platform: a loss in the real books stops new exposure.

Nothing tells risk what the account is worth. The order fills on the simulated venue, the
ledger books it and values it at the market's price, and risk reads the ledger."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .._platform import Platform, Workspace

pytestmark = [pytest.mark.scenario("AT-06.05"), pytest.mark.req("V3-11.07")]
D = Decimal


class Account:
    """The organisation's account, holding something it has just bought."""

    def __init__(self, ws: Workspace, bought: dict[str, Any]) -> None:
        self.ws, self.p, self.bought = ws, ws.platform, bought
        self.spent = D(bought["filled_quantity"]) * D(bought["average_fill_price"]["amount"])

    @classmethod
    async def holding(cls, ws: Workspace) -> Account:
        bought = await ws.platform.call("submitOrder", ws.manager, json=await ws.order())
        assert bought["state"] == "FILLED", bought
        await ws.platform.deliver()
        return cls(ws, bought)

    async def limit(self, **changes: Any) -> None:
        policy = await self.p.call("getRiskPolicy", self.ws.officer, account_id=self.ws.account)
        await self.p.call(
            "updateRiskPolicy", self.ws.officer, account_id=self.ws.account,
            json={**policy["limits"], **changes}, headers={"If-Match": f'"{policy["version"]}"'},
        )  # fmt: skip

    async def price(self, factor: str) -> None:
        """A large move counts once the feed has repeated it a few times."""
        self.p.feed.move(self.ws.instrument, D(factor))
        for _ in range(4):
            self.p.advance(seconds=5)
            await self.p.call(
                "getQuotes", self.ws.manager, params={"instrument_ids": self.ws.instrument}
            )
            await self.p.deliver()

    async def order(self, side: str = "BUY") -> dict[str, Any]:
        order: dict[str, Any] = await self.p.call(
            "submitOrder", self.ws.manager, json=await self.ws.order(side=side)
        )
        await self.p.deliver()
        return order

    async def refused_by(self) -> set[str]:
        """Which checks refuse a further purchase now; the order itself is refused too."""
        seen = await self.p.call("previewOrder", self.ws.manager, json=await self.ws.order())
        failed = {c["check"] for c in seen["risk_checks"] if not c["passed"]}
        if failed:
            order = await self.order()
            assert (order["state"], order["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])
        return failed

    async def lost(self) -> Decimal:
        """What the ledger says the account has lost since it was opened."""
        books = await self.p.call("getPortfolio", self.ws.manager, account_id=self.ws.account)
        return -D(books["realized_pnl"]["amount"]) - D(books["unrealized_pnl"]["amount"]) + D(books["fees_paid"]["amount"])  # fmt: skip


async def test_a_fall_of_what_is_held_reaches_the_daily_limit_and_a_recovery_ends_it(
    platform: Platform, organisation: Workspace
) -> None:
    """Nothing is sold: the price of the holding falls. A purchase is refused while a sale
    still goes through, and when the price is back purchases go on."""
    a = await Account.holding(organisation)
    await a.limit(max_daily_loss={"amount": f"{a.spent * D('0.05'):.2f}", "currency": "INR"})
    await a.price("0.98")
    assert await a.refused_by() == set() and D(0) < await a.lost() < a.spent * D("0.05")
    await a.price("0.9")
    assert await a.lost() > a.spent * D("0.05")
    assert await a.refused_by() == {"max_daily_loss"}
    await a.price("1")
    assert await a.refused_by() == set()
    await a.price("0.9")
    assert await a.refused_by() == {"max_daily_loss"}
    assert (await a.order("SELL"))["state"] == "FILLED"


async def test_a_loss_taken_by_selling_counts_all_day_and_against_the_peak_afterwards(
    platform: Platform, organisation: Workspace
) -> None:
    """The holding is sold a tenth lower. The price comes back, the loss does not: purchases
    are refused for the rest of the day. The next day starts from what is left, and only the
    fall from the highest value still counts, once that limit is reached."""
    a = await Account.holding(organisation)
    p, ws = platform, organisation
    await a.limit(max_daily_loss={"amount": f"{a.spent * D('0.05'):.2f}", "currency": "INR"})
    await a.price("0.9")
    assert (await a.order("SELL"))["state"] == "FILLED"
    await a.price("1")
    held = (await p.call("listPositions", ws.manager, account_id=ws.account))["items"]
    assert all(D(position["quantity"]) == 0 for position in held)
    lost = await a.lost()
    assert lost > a.spent * D("0.09")
    assert await a.refused_by() == {"max_daily_loss"}

    p.advance(days=1)
    await p.sign_in(ws.manager)
    await p.sign_in(ws.officer)
    assert await a.refused_by() == set(), "the loss was yesterday's"
    status = await p.call("getRiskStatus", ws.officer, account_id=ws.account)
    fallen = D(status["drawdown_pct"])
    assert fallen > 0 and D(status["daily_loss"]["amount"]) < lost / 10
    await a.limit(max_drawdown_pct=f"{fallen / 2:.6f}")
    assert await a.refused_by() == {"max_drawdown_pct"}
