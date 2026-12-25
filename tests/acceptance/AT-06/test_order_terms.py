"""AT-06.16: what an order asks for is checked before anything is held or sent.

Each refusal is checked against the whole platform where the platform can produce it. No
simulated instrument has a smallest order value or is suspended, so those two are put to the
order manager and risk service with instruments of the test's own.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_oms.testing import OmsHarness, migrated_database
from aadhi_risk.limits import DEFAULTS

from .._platform import Platform, Workspace

pytestmark = [pytest.mark.scenario("AT-06.16"), pytest.mark.req("V3-11.03", "V3-10.01")]


@pytest.mark.req("V3-09.20")
async def test_terms_a_venue_or_a_policy_would_not_take_are_refused(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    quote = (await p.call("getQuotes", who, params={"instrument_ids": ws.instrument}))["items"][0]
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    tick, lot = Decimal(terms["tick_size"]), Decimal(terms["lot_size"])
    ask, bid = Decimal(quote["ask"]), Decimal(quote["bid"])
    policy = await p.call("getRiskPolicy", who, account_id=ws.account)
    collar = DEFAULTS["price_collar_pct"] / 100  # this policy names none of its own

    def at(price: Decimal) -> str:
        return str(price // tick * tick)

    async def failed(**fields: Any) -> tuple[set[str], list[str]]:
        """The checks an order failed, from its record, and the reasons it was given."""
        order = await p.call("submitOrder", who, json=await ws.order(**fields))
        assert order["state"] == "RISK_REJECTED" and order["fills"] == [], order
        await p.deliver()
        record = await p.call(
            "getDecisionTimeline", who, decision_id=order["intent"]["decision_id"]
        )
        [checks] = [
            e["payload"]["checks"] for e in record["events"] if e["event_type"] == "RISK_DECIDED"
        ]
        return {c["check"] for c in checks if not c["passed"]}, order["reason_codes"]

    limit = {"type": "LIMIT", "time_in_force": "GTC"}
    size = Decimal((await ws.order())["quantity"])
    # A price between two ticks, and a size between two lots.
    assert await failed(**limit, limit_price=str(Decimal(at(bid)) + tick / 2)) == (
        {"tick_size"}, ["INELIGIBLE"],
    )  # fmt: skip
    assert (await failed(quantity=str(size + lot / 2)))[0] == {"lot_size"}
    # A price far from the market, on the side that would lose money by mistake.
    for side, price in (("BUY", ask * (1 + 2 * collar)), ("SELL", bid * (1 - 2 * collar))):
        checks, reasons = await failed(**limit, side=side, limit_price=at(price))
        assert "price_collar" in checks and "RISK_LIMIT" in reasons, (side, checks)
    # More than an order may be worth.
    most = Decimal(policy["limits"]["max_order_notional"]["amount"])
    too_many = (most / bid) // lot * lot + 2 * lot
    assert "max_order_notional" in (await failed(quantity=str(too_many)))[0]

    # What is not an order at all is not even stored.
    before = len((await p.call("listOrders", who, params={"account_id": ws.account}))["items"])
    for nonsense in (
        {"side": "HOLD"}, {"side": None}, {"time_in_force": "WHENEVER"}, {"quantity": "0"},
        {"quantity": "-1"}, {"type": "LIMIT"}, {"type": "STOP"}, {"limit_price": at(bid)},
        {**limit, "limit_price": "0"},
    ):  # fmt: skip
        answer = await p.ask("submitOrder", who, json=await ws.order(**nonsense))
        assert answer.status_code == 422, (nonsense, answer.text)
    after = len((await p.call("listOrders", who, params={"account_id": ws.account}))["items"])
    assert after == before

    # The same order twice is one order; its name on another order is refused.
    body = await ws.order()
    first = await p.call("submitOrder", who, json=body)
    assert first["state"] == "FILLED"
    assert (await p.call("submitOrder", who, json=body))["order_id"] == first["order_id"]
    other = await p.ask("submitOrder", who, json={**body, "quantity": str(size * 2)})
    assert other.status_code == 409, other.text
    # Risk knows the name as well: another intent that carries it is not a second approval.
    twice = await ws.reserve(client_order_id=body["client_order_id"])
    assert twice["outcome"] == "REJECTED"
    assert {c["check"] for c in twice["checks"] if not c["passed"]} == {"duplicate_order"}

    # A halt refuses what every other check would let through.
    await ws.halt(ws.officer)
    assert await failed() == ({"kill_switch"}, ["HALTED"])


async def test_a_closed_market_takes_no_order(platform: Platform, organisation: Workspace) -> None:
    """A share trades in its session and not on the Sunday before it."""
    p, ws = platform, organisation
    found = await p.call("listInstruments", ws.manager, params={"q": "SIMBANK", "venue": "SIM"})
    ws.instrument = found["items"][0]["instrument_id"]
    midnight = p.market_clock().replace(hour=0, minute=0, second=0, microsecond=0)
    sunday = midnight + timedelta(days=(6 - midnight.weekday()) or 7, hours=5)
    p.advance(seconds=(sunday - p.market_clock()).total_seconds())
    closed = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert (closed["state"], closed["reason_codes"]) == ("RISK_REJECTED", ["STALE_DATA"])
    p.advance(days=1)  # Monday, 10:30 in India
    assert (await p.call("submitOrder", ws.manager, json=await ws.order()))["state"] == "FILLED"


@pytest.fixture
def harness() -> Iterator[OmsHarness]:
    h = OmsHarness(migrated_database())
    yield h
    h.close()


def test_an_order_too_small_or_in_a_stopped_share_is_refused(harness: OmsHarness) -> None:
    h = harness
    tenant, account, _ = h.open()
    instrument = h.market.add("SMALLEST", min_notional="1000")

    def place(quantity: str) -> dict[str, Any]:
        answer = h.client.post(
            "/v1/orders", headers=h.user(tenant, account=account) | h.key(),
            json=h.request(account, instrument, quantity=quantity, limit_price="100.05"),
        )  # fmt: skip
        assert answer.status_code == 202, answer.text
        order: dict[str, Any] = answer.json()
        return order

    small, enough = place("9"), place("10")
    assert (small["state"], small["reason_codes"]) == ("RISK_REJECTED", ["INELIGIBLE"])
    assert enough["state"] == "FILLED"
    for status in ("SUSPENDED", "DELISTED"):  # trading in the share itself is stopped
        instrument = h.market.add(status, status=status)
        stopped = place("10")
        assert (stopped["state"], stopped["reason_codes"]) == ("RISK_REJECTED", ["INELIGIBLE"])
