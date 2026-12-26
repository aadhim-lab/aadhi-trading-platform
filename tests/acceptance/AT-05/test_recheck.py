"""AT-05.12: an approval is good for one order and for a short time.

All services run together. The order manager asks risk twice, once for the approval and once
just before it sends. Each test changes one thing between the two.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots import worker

from .._platform import Platform, Workspace

pytestmark = [pytest.mark.scenario("AT-05.12"), pytest.mark.req("V3-10.01")]

Between = Callable[[], Awaitable[None]]
BUY_EVERY_CANDLE = {
    "spec_version": 1, "kind": "DCA", "interval": "15m",
    "params": {"amount": "1500", "every_bars": 1}, "risk": {},
}  # fmt: skip


class Wire:
    """Watches what leaves for the venue, and does one thing after the next approval."""

    def __init__(self, platform: Platform, account: str, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent: list[models.Order] = []
        self.stored: list[tuple[Any, ...]] = []
        self.decisions: list[models.RiskDecision] = []
        self.between: Between | None = None
        risk = platform.apps["oms"].state.bots.oms.risk
        reserve, submit = risk.reserve, platform.venue.submit

        async def approved(intent: models.OrderIntent, key: str) -> models.RiskDecision:
            decision: models.RiskDecision = await reserve(intent, key)
            if decision.account_id != account:
                return decision  # a bot of another workspace, on the same scheduler
            self.decisions.append(decision)
            if self.between is not None:
                act, self.between = self.between, None
                await act()
            return decision

        async def leaving(order: models.Order) -> models.Order:
            if order.intent.account_id != account:
                elsewhere: models.Order = await submit(order)
                return elsewhere
            # What is on record at the moment the order leaves, seen from outside.
            self.stored += platform.sql(
                "SELECT o.state, (SELECT count(*) FROM oms.outbox b "
                "WHERE b.envelope::text LIKE '%%' || o.order_id || '%%') > 0 "
                "FROM oms.orders o WHERE o.order_id = %s",
                [order.order_id],
            )
            self.sent.append(order)
            seen: models.Order = await submit(order)
            return seen

        monkeypatch.setattr(risk, "reserve", approved)
        monkeypatch.setattr(platform.venue, "submit", leaving)


@pytest.fixture
def wire(platform: Platform, organisation: Workspace, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(platform, organisation.account, monkeypatch)


def held(p: Platform, ws: Workspace) -> int:
    [(count,)] = p.sql(
        "SELECT count(*) FROM risk.reservations WHERE account_id = %s "
        "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
        [ws.account],
    )
    return int(count)


async def test_an_approval_covers_one_order_for_a_short_time(
    platform: Platform, organisation: Workspace, wire: Wire
) -> None:
    """The approval names the exact order, the account, the version of the limits and when it
    ends. Used at once, the order goes, and is on record before it does. Half a minute later,
    or after a halt, it does not go and nothing stays held."""
    p, ws = platform, organisation

    async def place() -> dict[str, Any]:
        order: dict[str, Any] = await p.call("submitOrder", ws.manager, json=await ws.order())
        return order

    order = await place()
    assert order["state"] == "FILLED", order
    [decision] = wire.decisions
    limits = await p.call("getRiskPolicy", ws.manager, account_id=ws.account)
    assert decision.outcome.value == "APPROVED" and decision.reservation is not None
    assert decision.intent_hash == order["intent"]["intent_hash"]
    assert decision.reservation.account_id == ws.account
    assert decision.policy_version == limits["version"]
    lasts = decision.reservation.expires_at - decision.decided_at
    assert timedelta(0) < lasts <= timedelta(seconds=30)
    assert wire.stored == [("SUBMITTING", True)], "sent before it was stored"

    async def half_a_minute() -> None:
        p.advance(seconds=31)

    async def halt() -> None:
        await ws.halt(ws.officer)

    for between, why in ((half_a_minute, "EXPIRED"), (halt, "HALTED")):
        wire.between = between
        order = await place()
        assert wire.decisions[-1].outcome.value == "APPROVED"
        assert (order["state"], order["reason_codes"]) == ("REJECTED", [why])
        await p.deliver()
        assert len(wire.sent) == 1 and held(p, ws) == 0


async def test_an_approval_is_not_good_for_another_order(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws = platform, organisation
    oms = await p.service("oms", ws.tenant_id)
    small = await ws.reserve()
    size = Decimal(small["reservation"]["reserved_quantity"])
    large = await ws.reserve(quantity=str(2 * size))
    assert small["outcome"] == large["outcome"] == "APPROVED"
    assert small["intent_hash"] != large["intent_hash"]

    async def confirm(decision: dict[str, Any], intent_hash: str) -> int:
        answer = await p.ask(
            "confirmRiskReservation", oms, json={"intent_hash": intent_hash},
            reservation_id=decision["reservation"]["reservation_id"],
        )  # fmt: skip
        return int(answer.status_code)

    assert await confirm(small, large["intent_hash"]) == 409
    assert await confirm(small, small["intent_hash"]) == 200


@pytest.mark.parametrize("ends", ["withdrawn", "expired"])
async def test_an_order_of_a_bot_does_not_go_once_its_mandate_has_ended(
    platform: Platform, organisation: Workspace, wire: Wire, ends: str
) -> None:
    """The mandate stood when risk approved the order and has ended when it is to be sent."""
    p, ws = platform, organisation
    now = p.market_clock()
    noon = now.replace(hour=12, minute=0, second=1, microsecond=0)
    p.advance(seconds=((noon - now) % timedelta(days=1)).total_seconds())
    until: datetime = p.market_clock() + timedelta(minutes=15, seconds=20)
    version = await ws.strategy_version(BUY_EVERY_CANDLE, "DCA", "Regular buying")
    mandate = await ws.mandate(
        version, **({"expires_at": until.isoformat()} if ends == "expired" else {})
    )
    bot = await ws.bot(version, mandate)
    await p.call("controlBot", ws.manager, bot_id=bot, action="start")

    async def end() -> None:
        if ends == "withdrawn":
            await p.call("revokeMandate", ws.manager, mandate_id=mandate)
        else:
            p.advance(seconds=25)  # well inside the approval's own half minute

    p.advance(minutes=15)
    wire.between = end
    await worker.pump(p.apps["oms"].state.bots)
    await p.deliver()
    assert [d.outcome.value for d in wire.decisions[:1]] == ["APPROVED"]
    orders = (await p.call("listOrders", ws.manager, params={"account_id": ws.account}))["items"]
    first = orders[-1]
    why = "INELIGIBLE" if ends == "withdrawn" else "EXPIRED"
    assert (first["state"], first["reason_codes"]) == ("REJECTED", [why])
    assert wire.sent == [] and held(p, ws) == 0
