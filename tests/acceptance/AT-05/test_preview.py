"""AT-05.13: what an order would cost and tie up, before it is placed."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest

from .._browser import expect

pytestmark = [
    pytest.mark.at("AT-05"),
    pytest.mark.scenario("AT-05.13"),
    pytest.mark.req("V3-13.08"),
]
D = Decimal


def amount(money: dict[str, Any]) -> Decimal:
    assert money["currency"] == "INR"
    return D(money["amount"])


async def kept(ws: Any) -> tuple[Any, ...]:
    """Everything an order leaves behind in the order, risk and decision records."""
    return tuple(
        ws.platform.sql(f"SELECT count(*) FROM {table} WHERE tenant_id = %s", [ws.tenant_id])[0][0]
        for table in [
            "oms.orders",
            "risk.reservations",
            "risk.risk_decisions",
            "passport.passport_events",
        ]
    )


async def order_worth(ws: Any, value: Decimal, **fields: Any) -> dict[str, Any]:
    """A limit order at the market's price for about ``value``."""
    p = ws.platform
    quote = await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument})
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    price, lot = D(quote["items"][0]["ask"]), D(terms["lot_size"])
    quantity = value / price // lot * lot
    order: dict[str, Any] = await ws.order(
        type="LIMIT", limit_price=str(price), quantity=format(quantity, "f"), **fields
    )
    return order


async def test_a_preview_says_what_an_order_costs_and_ties_up_and_placing_it_agrees(
    organisation: Any,
) -> None:
    """With a leverage limit of 2, an order ties up half its value. The figures add up with
    what is held and ordered already, asking leaves no trace, the order then placed has the
    value that was shown, and an order the account has too little money for is refused in
    the preview and again when it is placed anyway."""
    ws, p = organisation, organisation.platform
    wide = {
        "max_order_notional": "5000000", "max_position_notional": "5000000",
        "max_gross_exposure": "5000000", "max_concentration_pct": "100",
    }  # fmt: skip
    ws.account = await ws.another_account()
    policy = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    limits = policy["limits"] | {
        name: {"amount": v, "currency": "INR"} if "pct" not in name else v
        for name, v in wide.items()
    }
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account, json=limits | {"max_leverage": "2"},
        headers={"If-Match": f'"{policy["version"]}"'},
    )  # fmt: skip

    async def preview(order: dict[str, Any]) -> dict[str, Any]:
        seen: dict[str, Any] = await p.call("previewOrder", ws.manager, json=order)
        assert seen["simulated"] is True and seen["mode"] == "PAPER"
        assert seen["margin"]["simulated"] is True and D(seen["margin"]["max_leverage"]) == 2
        return seen

    before = await kept(ws)
    order = await order_worth(ws, D(40000))
    seen = await preview(order)
    value, margin = amount(seen["estimated_notional"]), seen["margin"]
    exact = D(order["quantity"]) * D(order["limit_price"])
    assert 0 <= value - exact < D("0.01"), "rounded up to the paisa"
    parts = {k: D(v) for k, v in seen["estimated_costs"].items() if k not in {"currency", "fee_schedule_version", "total"} and v}  # fmt: skip
    assert D(seen["estimated_costs"]["total"]) == sum(parts.values()) > 0
    assert seen["would_be_accepted"] is True
    assert amount(margin["equity"]) == 500000
    assert 0 <= amount(margin["required_by_order"]) - value / 2 < D("0.01")
    assert amount(margin["required_in_total"]) == amount(margin["required_by_order"])
    assert amount(margin["left"]) == 500000 - amount(margin["required_in_total"])
    assert await kept(ws) == before, "asking keeps nothing"

    placed = await p.ask("submitOrder", ws.manager, json=order)
    assert placed.status_code == 202 and placed.json()["order_id"].startswith("ord_")
    [(reserved,)] = p.sql(
        "SELECT reserved_notional FROM risk.reservations WHERE intent_id = %s",
        [placed.json()["intent"]["intent_id"]],
    )
    assert reserved == value, "risk held what the preview had shown"

    more = await preview(await order_worth(ws, D(60000)))
    assert amount(more["margin"]["required_in_total"]) > amount(more["margin"]["required_by_order"])
    out = await preview(await order_worth(ws, D(10000), side="SELL"))
    assert amount(out["margin"]["required_by_order"]) == 0, "it only reduces what is held"

    # The account is worth 500,000 and may hold twice that.
    too_much = await order_worth(ws, D(1200000))
    seen = await preview(too_much)
    assert seen["would_be_accepted"] is False and amount(seen["margin"]["left"]) < 0
    assert "max_leverage" in {c["check"] for c in seen["risk_checks"] if not c["passed"]}
    refused = await p.call("submitOrder", ws.manager, json=too_much)
    assert refused["state"] == "RISK_REJECTED" and refused["reason_codes"] == ["RISK_LIMIT"]


def plain(text: str) -> Decimal:
    """The number in a printed amount: ``₹1,71,84,258.00`` or ``1713.45 INR``."""
    return D(re.sub(r"[^0-9.\-]", "", text.replace("\N{MINUS SIGN}", "-")))


async def test_the_web_and_the_phone_show_the_same_answer_before_an_order_is_sent(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The same limit order is reviewed in the web app and in the phone app. Both show the
    value, the charges, the own money it ties up and what stays free, as the API gives them,
    and neither has sent anything."""
    ws, p = organisation, organisation.platform
    order = await order_worth(ws, D(20000))
    known = await p.call("previewOrder", ws.manager, json=order)
    expected = {
        "Order value": amount(known["estimated_notional"]),
        "Charges in total": D(known["estimated_costs"]["total"]),
        "Own money this order ties up": amount(known["margin"]["required_by_order"]),
        "Own money still free after it": amount(known["margin"]["left"]),
    }
    assert len(set(expected.values())) >= 3 and min(expected.values()) > 0

    page = await site.signed_in(ws.manager, f"/trade?instrument={ws.instrument}")
    ticket = page.get_by_role("main")
    await ticket.get_by_label("Quantity").fill(order["quantity"])
    await ticket.get_by_label("Limit price (INR)").fill(order["limit_price"])
    await ticket.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog", name="Review your order")
    await expect(review.get_by_text("Would be accepted")).to_be_visible()

    await phone.sign_in(ws.manager)
    await phone.section("Trade")
    await phone.tap("New order")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.enter("Quantity", order["quantity"])
    await phone.enter("Limit price (INR)", order["limit_price"])
    await phone.tap("Review order")
    for label, value in expected.items():
        term = review.locator("dt", has_text=re.compile(rf"^{re.escape(label)}$"))
        shown = await term.locator("xpath=following-sibling::dd[1]").first.inner_text()
        assert abs(plain(shown) - value) <= D("0.01"), (label, shown, value)
        seen = await phone.reach(label)
        assert abs(plain(seen[seen.index(label) + 1]) - value) <= D("0.01"), (label, seen, value)
    assert (await p.call("listOrders", ws.manager))["items"] == []
    assert site.complaints == []
