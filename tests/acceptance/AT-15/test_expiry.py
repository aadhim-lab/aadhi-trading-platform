"""AT-15, partner and policy expiry: while a connector or a legal rule is suspended or past its
end date, nobody takes on new exposure that depends on it, whichever client they use, and
everything that leads out stays open. The operator's own command changes the register, as on
the server. No partner contract is behind it yet (AT-15.05). Everything here is simulated."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk import cli
from aadhi_sdk.money import Rounding, quantize_to_step

from .._browser import expect

pytestmark = [pytest.mark.at("AT-15"), pytest.mark.req("V3-02.01")]
D = Decimal
SIM = ("--connector", "SIM")
CRYPTO = ("--legal-rule", "CRYPTO_SPOT:GENERATED")
WHO = ("--reason", "Acceptance test", "--by", "acceptance")
RESTS_ON = ("--evidence", "none, a test")
Operator = Callable[..., Awaitable[None]]


@pytest.fixture
async def operator(platform: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Operator]:
    """The operator's command. The register is the platform's, so it is put back afterwards."""
    monkeypatch.setenv("AADHI_DATABASE_URL", platform.database.service_dsn("risk"))

    async def run(action: str, *args: str) -> None:
        extra = RESTS_ON if action == "allow" else ()
        assert await asyncio.to_thread(cli.main, ["permits", action, *args, *extra, *WHO]) == 0

    yield run
    platform.sql("DELETE FROM risk.permits WHERE decided_by = 'acceptance'")


async def place(ws: Any, **fields: Any) -> dict[str, Any]:
    order: dict[str, Any] = await ws.platform.call("submitOrder", ws.manager, json=await ws.order(**fields))  # fmt: skip
    ws.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
    return order


async def state(ws: Any, order: dict[str, Any]) -> str:
    seen = await ws.platform.call("getOrder", ws.manager, order_id=order["order_id"])
    return str(seen["state"])


async def held(ws: Any) -> Decimal:
    found = await ws.platform.call("listPositions", ws.manager, account_id=ws.account)
    return sum((D(p["quantity"]) for p in found["items"]), D(0))


def why(decision: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c["check"], c["observed"]) for c in decision["checks"] if not c["passed"]]


async def only_the_way_out_is_open(ws: Any, bought: dict[str, Any], reason: tuple[str, str]) -> None:  # fmt: skip
    """A purchase is refused for this reason alone and never reaches the venue; half of what
    is held is sold."""
    refused = await place(ws)
    assert refused["state"] == "RISK_REJECTED" and refused["venue_order_id"] is None
    assert refused["reason_codes"] == ["INELIGIBLE"] and refused["simulated"] is True
    assert why(await ws.reserve()) == [reason]
    sold = await place(ws, side="SELL", quantity=str(D(bought["filled_quantity"]) / 2))
    assert sold["state"] == "FILLED", sold["reason_codes"]


async def stopped_and_ended(
    ws: Any, operator: Operator, which: tuple[str, str], check: str
) -> None:
    """Suspended by the operator, allowed until a time, and then ended by the clock alone."""
    p, name = ws.platform, which[1]
    bought = await place(ws)
    assert bought["state"] == "FILLED", bought
    resting = await ws.resting_order()
    early = await ws.reserve()
    assert early["outcome"] == "APPROVED"

    await operator("suspend", *which)
    # The price falls through the resting order in the same moment: it must not fill.
    p.feed.move(ws.instrument, D("0.97"))
    # An approval obtained before is not a way round it.
    late = await p.ask(
        "confirmRiskReservation", await p.service("oms", ws.tenant_id),
        reservation_id=early["reservation"]["reservation_id"], json={"intent_hash": early["intent_hash"]},
    )  # fmt: skip
    assert late.status_code == 409 and late.json()["reason_codes"] == ["INELIGIBLE"]
    await p.deliver()
    p.feed.moved.clear()
    assert await state(ws, resting) == "CANCELED", "it would have added exposure"
    await only_the_way_out_is_open(ws, bought, (check, f"{name} SUSPENDED"))

    until = p.market_clock() + timedelta(hours=1)
    await operator("allow", *which, "--until", until.isoformat())
    again = await place(ws)
    assert again["state"] == "FILLED", again["reason_codes"]
    resting = await ws.resting_order()
    p.advance(minutes=61)  # nobody does anything: the date passes
    p.feed.move(ws.instrument, D("0.97"))  # whatever the price did by itself in that hour
    await p.deliver()
    p.feed.moved.clear()
    assert await state(ws, resting) == "CANCELED"
    await only_the_way_out_is_open(ws, again, (check, f"{name} EXPIRED"))


@pytest.mark.scenario("AT-15.01")
async def test_a_connector_that_is_suspended_or_has_ended_takes_no_new_exposure(
    organisation: Any, operator: Operator
) -> None:
    """The connector is suspended, allowed until a time, and that time passes. While it is not in force a purchase is refused, an approval not yet sent is withdrawn and a resting purchase is cancelled; a sale of what is held still fills. Another connector's suspension changes nothing."""
    await operator("suspend", "--connector", "COINDCX")
    await stopped_and_ended(organisation, operator, SIM, "connector_in_force")


@pytest.mark.scenario("AT-15.02")
async def test_a_legal_rule_that_is_suspended_or_has_ended_takes_no_new_exposure(
    organisation: Any, operator: Operator
) -> None:
    """The rule that allows a kind of market is suspended, allowed until a date, and that date passes. New exposure in that kind of market stops each time and the way out stays open. The rule for another kind of market changes nothing."""
    await operator("suspend", "--legal-rule", "EQUITY:GENERATED")
    await stopped_and_ended(organisation, operator, CRYPTO, "legal_rule_in_force")


async def review_on(phone: Any, answer: str) -> None:
    """A small market order, typed on the phone and sent for review only, gets this answer."""
    await phone.tap("New order")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.tap("Limit")
    await phone.tap("Market")
    await phone.enter("Quantity", "0.0005")
    await phone.tap("Review order")
    assert answer in await phone.reach(answer)


@pytest.mark.scenario("AT-15.03")
@pytest.mark.req("V3-01.02")
async def test_every_client_is_refused_by_the_server_and_says_why(
    site: Any, phone: Any, organisation: Any, operator: Operator
) -> None:
    """The web app and the phone app have an order reviewed and ready when the connector is suspended. Both still send it, and the server refuses it, as it refuses the same order through the API and one from a bot. Both apps say why. Nothing reaches the venue."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, f"/trade?instrument={ws.instrument}")
    ticket = page.get_by_role("main")
    await ticket.get_by_label("Order type").select_option(label="Market")
    await ticket.get_by_label("Quantity").fill("0.0005")
    await ticket.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog", name="Review your order")
    await expect(review.get_by_role("button", name="Place simulated buy order")).to_be_enabled()

    await phone.sign_in(ws.manager)
    await phone.section("Trade")
    await review_on(phone, "Would be accepted")

    await operator("suspend", *SIM)
    await review.get_by_role("button", name="Place simulated buy order").click()
    refusal = page.get_by_role("dialog")
    await expect(refusal).to_contain_text("The connection to this market is suspended or has ended")
    await expect(refusal).to_contain_text("You can still cancel orders and reduce a position")
    seen = await phone.tap("Place simulated buy order")
    assert seen[0] == "Rejected by risk" and "Simulated" in seen
    await phone.back()
    await review_on(phone, "Would be refused")
    await phone.reach("Connection to the market is in force")
    await phone.reach(
        "The connection to this market is suspended or has ended. You can still cancel orders and reduce a position."
    )
    assert (await place(ws, quantity="0.0005"))["state"] == "RISK_REJECTED"

    orders = (await p.call("listOrders", ws.manager))["items"]
    assert len(orders) == 3
    for order in orders:
        assert order["state"] == "RISK_REJECTED" and order["venue_order_id"] is None
        assert order["reason_codes"] == ["INELIGIBLE"] and order["fills"] == []

    automated = await ws.reserve(source="BOT")
    assert ("connector_in_force", "SIM SUSPENDED") in why(automated)
    assert await held(ws) == 0
    assert site.complaints == []


@pytest.mark.scenario("AT-15.04")
@pytest.mark.req("V3-10.06", "V3-12.02")
async def test_cancelling_and_reconciliation_go_on_while_new_exposure_is_blocked(
    organisation: Any, operator: Operator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three things are open when the connector and the legal rule are both suspended: a resting sale, an order whose outcome is unknown, and a fill not yet compared with the venue. The person cancels the first, the venue's answer settles the second and its fill is booked once, and the venue's statement agrees with the books. A purchase is refused throughout."""
    ws, p = organisation, organisation.platform
    bought = await place(ws)
    assert bought["state"] == "FILLED", bought
    quote = (await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument}))["items"][0]  # fmt: skip
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    above = quantize_to_step(D(quote["ask"]) * D("1.02"), D(terms["tick_size"]), Rounding.CEILING)
    sale = await place(ws, side="SELL", type="LIMIT", limit_price=str(above))
    assert sale["state"] == "WORKING", sale["reason_codes"]

    take = p.venue.submit

    async def lost(*_: Any, **__: Any) -> Any:
        raise ConnectionError("the venue does not answer")

    async def takes_and_is_gone(order: models.Order) -> models.Order:
        await take(order)
        raise ConnectionError("the venue does not answer")

    with monkeypatch.context() as outage:
        for name in ("query", "cancel", "advance"):
            outage.setattr(p.venue, name, lost)
        outage.setattr(p.venue, "submit", takes_and_is_gone)
        unknown = await place(ws)
        assert unknown["state"] == "UNKNOWN"
        await operator("suspend", *SIM)
        await operator("suspend", *CRYPTO)
        await p.work()
        assert await state(ws, unknown) == "UNKNOWN", "not known, and not guessed"

    for _ in range(3):
        await p.deliver()
    assert await state(ws, unknown) == "FILLED"
    assert await state(ws, sale) == "WORKING", "it only reduces, so nobody cancels it"
    await p.call("cancelOrder", ws.manager, order_id=sale["order_id"])
    assert await state(ws, sale) == "CANCELED"
    refused = await ws.reserve()
    assert [check for check, _ in why(refused)] == ["connector_in_force", "legal_rule_in_force"]

    fills = [
        fill
        for order in (bought, unknown)
        for fill in (await p.call("getOrder", ws.manager, order_id=order["order_id"]))["fills"]
    ]
    assert await held(ws) == sum(D(f["quantity"]) for f in fills)
    statement = ws.venue_statement(fills, D("500000"))
    finding = await p.call("reconcileVenueStatement", ws.manager, account_id=ws.account, json=statement)  # fmt: skip
    assert finding["status"] == "RECONCILED", finding["breaks"]
    checked = (await p.call("listOrderReconciliations", ws.manager, account_id=ws.account))["items"]
    assert {c["order_id"]: c["status"] for c in checked if c["order_id"] != sale["order_id"]} == {
        bought["order_id"]: "RECONCILED", unknown["order_id"]: "RECONCILED",
    }  # fmt: skip
    assert (await place(ws))["state"] == "RISK_REJECTED"
