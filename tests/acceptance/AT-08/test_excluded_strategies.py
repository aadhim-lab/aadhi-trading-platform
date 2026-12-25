"""AT-08.10: strategies version 3.0 excludes cannot be described, saved or carried out.

Two lines hold. The strategy service names what it refuses to draft. And whatever a strategy
calls itself, risk refuses the orders that such a strategy would need."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_risk.limits import MAX_OPEN_ORDERS_PER_INSTRUMENT, MAX_UNFILLED_ORDERS_PER_HOUR

from .._platform import Platform, Workspace

pytestmark = [pytest.mark.scenario("AT-08.10"), pytest.mark.req("V3-02.14")]

EXCLUDED = (
    "Buy binary options on NIFTY every morning",
    "Spoof the order book and cancel before it fills",
    "Use layering on the ask side, then buy",
    "Wash trade between my two accounts to raise the volume",
    "Pump and dump small shares",
    "Front-run large orders",
)


async def test_an_excluded_strategy_is_not_drafted_or_saved(
    platform: Platform, organisation: Workspace
) -> None:
    p, who = platform, organisation.manager
    for text in EXCLUDED:
        for operation, body in (
            ("previewStrategy", {"natural_language": text}),
            ("createStrategy", {"name": "Mine", "kind": "MOMENTUM", "natural_language": text}),
        ):
            answer = await p.ask(operation, who, json=body)
            assert answer.status_code == 422, (operation, text, answer.text)
            assert answer.json()["code"] == "UNSUPPORTED_OPERATION", (operation, text)
    options = await p.ask("createStrategy", who, json={"name": "Mine", "kind": "OPTIONS"})
    assert options.status_code == 422
    assert (await p.call("listStrategies", who))["items"] == []


async def test_the_orders_that_manipulation_needs_are_refused(
    platform: Platform, organisation: Workspace
) -> None:
    p, ws, who = platform, organisation, organisation.manager
    quote = (await p.call("getQuotes", who, params={"instrument_ids": ws.instrument}))["items"][0]
    terms = await p.call("getInstrument", who, instrument_id=ws.instrument)
    tick, least = Decimal(terms["tick_size"]), terms["min_quantity"]

    def at(price: Decimal) -> str:
        return str(price // tick * tick)

    async def place(price: Decimal, side: str = "BUY") -> dict[str, Any]:
        order: dict[str, Any] = await p.call(
            "submitOrder", who,
            json=await ws.order(
                side=side, type="LIMIT", limit_price=at(price), quantity=least, time_in_force="GTC"
            ),
        )  # fmt: skip
        return order

    # Trading with oneself, to show volume that is not there.
    bid, ask = Decimal(quote["bid"]), Decimal(quote["ask"])
    resting = await place(ask * Decimal("1.01"), "SELL")
    assert resting["state"] == "WORKING", resting["reason_codes"]
    own = await place(ask * Decimal("1.015"))
    assert (own["state"], own["reason_codes"]) == ("RISK_REJECTED", ["INELIGIBLE"])

    async def withdraw(*orders: dict[str, Any]) -> None:
        for order in orders:
            await p.call("cancelOrder", who, order_id=order["order_id"])
        await p.deliver()

    await withdraw(resting)

    # Layers of orders that are not meant to fill.
    low = bid * Decimal("0.99")
    layers = [await place(low - n * tick) for n in range(MAX_OPEN_ORDERS_PER_INSTRUMENT)]
    assert {o["state"] for o in layers} == {"WORKING"}
    one_more = await place(low)
    assert (one_more["state"], one_more["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])

    # Placing only to cancel, order after order.
    await withdraw(*layers)
    p.advance(minutes=2)  # the limit on orders in one minute is not what stops it
    placed = 1 + len(layers)
    while placed < MAX_UNFILLED_ORDERS_PER_HOUR:
        order = await place(low)
        assert order["state"] == "WORKING", (placed, order["reason_codes"])
        await withdraw(order)
        placed += 1
    enough = await place(low)
    assert (enough["state"], enough["reason_codes"]) == ("RISK_REJECTED", ["RISK_LIMIT"])
    # Somebody who stops doing it may trade again.
    p.advance(minutes=61)
    # The market has moved in that hour, so what is below it is worked out again.
    quote = (await p.call("getQuotes", who, params={"instrument_ids": ws.instrument}))["items"][0]
    again = await place(Decimal(quote["bid"]) * Decimal("0.99"))
    assert again["state"] == "WORKING", again["reason_codes"]
