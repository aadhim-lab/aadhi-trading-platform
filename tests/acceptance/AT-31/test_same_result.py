"""AT-31, cross-platform assurance: one task done on the web, in the phone app and through the
API gives the same result, and each client shows what the others did.

The web app runs in a real browser (``_browser.py``) and the phone app is the real Flutter app
on a screen of a phone's size (``_phone.py``), all against the same services. Android and iPhone
run the same app code; that it installs and runs on real devices is not shown here.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from aadhi_oms.bots import worker

from .._browser import expect
from .._platform import tradebook

pytestmark = pytest.mark.at("AT-31")
D = Decimal
CENT = D("0.01")
EVERY_CANDLE = {
    "spec_version": 1, "kind": "DCA", "interval": "15m",
    "params": {"amount": "5000", "every_bars": 1, "max_buys": None, "take_profit_pct": None},
    "risk": {"stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None},
    "tunable": {},
}  # fmt: skip


def plain(text: str) -> Decimal:
    """The number in a printed amount: ``₹1,71,84,258.00`` or ``1713.45 INR``."""
    return D(re.sub(r"[^0-9.\-]", "", text.replace("\N{MINUS SIGN}", "-")))


def after(texts: list[str], label: str) -> str:
    """On the phone the value is the text that follows its label."""
    assert label in texts, (label, texts)
    return texts[texts.index(label) + 1]


def beside(place: Any, label: str) -> Any:
    """On the web it is the value beside it."""
    term = place.locator("dt", has_text=re.compile(rf"^{re.escape(label)}$"))
    return term.locator("xpath=following-sibling::dd[1]").first


async def with_assessed_idea(ws: Any) -> dict[str, Any]:
    """One opportunity a strategy put forward, with what the API says about it."""
    p = ws.platform
    research = await p.service("research", ws.tenant_id)
    sent = await p.call("submitOpportunity", research, json=await ws.opportunity())
    await p.deliver()
    known = await p.call(
        "getOpportunityEvidence", ws.manager, candidate_id=sent["candidate"]["candidate_id"]
    )
    return known["candidate"]  # type: ignore[no-any-return]


@pytest.mark.scenario("AT-31.01")
@pytest.mark.req("V3-04.09", "V3-28.01")
async def test_a_tradebook_gives_the_same_holding_from_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The same trade in a broker's file is added on the web, on the phone and through the API, each to a new account. The three accounts then hold the same shares at the same cost."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, "/import")
    await page.get_by_label("Account", exact=True).select_option(label="New imported account")
    await page.get_by_label("Name").fill("From the web")
    await page.get_by_label("Tradebook file").set_input_files(
        {"name": "web.csv", "mimeType": "text/csv", "buffer": tradebook(10)}
    )
    await page.get_by_role("button", name="Read the file").click()
    await page.get_by_role("button", name="Add 1 trade").click()
    await expect(page.get_by_text("1 trade was added to the account.")).to_be_visible()

    await phone.sign_in(ws.manager)
    await phone.section("Accounts")
    await phone.tap("Import trades")
    await phone.tap("Account")
    await phone.tap("New imported account")
    await phone.enter("Name of the new account", "From the phone")
    await phone.choose_file("phone.csv", tradebook(10))
    await phone.tap("Choose a file")
    await phone.tap("Read the file")
    await phone.tap("Add 1 trade")
    await phone.wait("1 trade was added to the account.")

    made = await p.call(
        "createAccount", ws.manager,
        json={"name": "From the API", "kind": "IMPORTED", "base_currency": "INR", "broker": "zerodha"},
    )  # fmt: skip
    await p.sign_in(ws.manager)  # the new accounts are in a new token
    job = await p.call(
        "createImport", ws.manager, file=tradebook(10),
        data={"account_id": made["account_id"], "source": "ZERODHA_TRADEBOOK_CSV"},
    )  # fmt: skip
    await p.call("confirmImport", ws.manager, import_id=job["import_id"])
    await p.deliver()

    accounts = {a["name"]: a for a in (await p.call("listAccounts", ws.manager))["items"]}
    held = set()
    for name in ("From the web", "From the phone", "From the API"):
        [position] = (
            await p.call("listPositions", ws.manager, account_id=accounts[name]["account_id"])
        )["items"]
        held.add(
            (
                position["instrument_id"],
                D(position["quantity"]),
                D(position["average_cost"]["amount"]),
            )
        )
    [(_, quantity, cost)] = held
    assert (quantity, cost) == (D(10), D("2331.5"))
    assert site.complaints == []


@pytest.mark.scenario("AT-31.02")
@pytest.mark.req("V3-13.16", "V3-29.05")
async def test_an_opportunity_reads_the_same_on_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """One assessed opportunity shows the same decision and the same five estimates on the web and on the phone as the API gives, and both open its signed decision record."""
    ws = organisation
    known = await with_assessed_idea(ws)
    assert known["decision_code"] == "PROPOSED"
    expected = {
        "Expected before costs": known["gross_edge"],
        "All costs": known["cost_breakdown"]["total"],
        "Expected after costs": known["net_edge"],
        "After allowing for uncertainty": known["conservative_net_edge"],
        "Least that is accepted": known["threshold"],
    }
    page = await site.signed_in(ws.manager, "/strategies/opportunities")
    row = page.get_by_role("table", name="Opportunities").get_by_role("row", name=re.compile("BTCINR"))  # fmt: skip
    await row.get_by_role("link").click()
    main = page.get_by_role("main")
    await expect(main.get_by_text("Proposed", exact=True).first).to_be_visible()
    await phone.sign_in(ws.manager)
    await phone.section("Opportunities")
    seen = await phone.tap("BTCINR")
    assert "Proposed" in seen
    for label, value in expected.items():
        exact = D(value["amount"] if isinstance(value, dict) else value)
        assert abs(plain(await beside(main, label).inner_text()) - exact) < CENT, label
        there = "Charges in total" if label == "All costs" else label
        assert abs(plain(after(await phone.reach(there), there)) - exact) < CENT, label

    await main.get_by_role("link", name="See the signed decision record").click()
    await expect(main.get_by_text("What happened, in order")).to_be_visible()
    await phone.tap("See the signed decision record")
    await phone.reach("Validation recorded")
    assert site.complaints == []


@pytest.mark.scenario("AT-31.03")
@pytest.mark.req("V3-27.06", "V3-27.16", "V3-28.08")
async def test_a_signed_record_is_the_same_copy_from_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The record of one decision is copied and checked on the web, on the phone and through the API. The three files hold the very same signed events, all three checks pass and count the same events, and a file with one changed value fails."""
    ws, p = organisation, organisation.platform
    decision = (await with_assessed_idea(ws))["decision_id"]

    page = await site.signed_in(ws.manager, f"/decisions/{decision}")
    await page.get_by_role("button", name="Make a copy").click()
    await page.get_by_role("button", name="Check the signatures").click()
    checked = page.get_by_role("status").filter(has_text="events checked.")
    await expect(checked).to_contain_text("Every signature is valid")
    async with page.expect_download() as waiting:
        await page.locator(f'a[download="{decision}.json"]').click()
    from_web = json.loads(Path(await (await waiting.value).path()).read_text(encoding="utf-8"))

    await phone.sign_in(ws.manager)
    await phone.section("Opportunities")
    await phone.tap("BTCINR")
    await phone.tap("See the signed decision record")
    await phone.tap("Make a copy")
    await phone.tap("Check the signatures")
    seen = await phone.wait("events checked.")
    [said] = [text for text in seen if "events checked." in text]
    await phone.tap("Signed record (JSON)")
    [(name, content)] = await phone.shared()
    assert name == f"{decision}.json"
    from_phone = json.loads(content)

    made = await p.call(
        "createPassportExport", ws.manager, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
    )  # fmt: skip
    from_api = await p.call(
        "downloadPassportExportFile", ws.manager, export_id=made["export_id"],
        export_format="JSON_MANIFEST",
    )  # fmt: skip
    assert from_web["events"] == from_phone["events"] == from_api["events"]
    count = len(from_api["events"])
    assert count > 1
    assert said == f"Every signature is valid and nothing is missing. {count} events checked."
    assert f" {count} events checked." in await checked.inner_text()
    for copy in (from_web, from_phone, from_api):
        answer = await p.call("verifyPassportManifest", ws.manager, json=copy)
        assert (answer["valid"], answer["checked_events"]) == (True, count)
        copy["events"][0]["event_time"] = "2026-01-01T00:00:00Z"
        assert (await p.call("verifyPassportManifest", ws.manager, json=copy))["valid"] is False
    assert site.complaints == []


@pytest.mark.scenario("AT-31.04")
@pytest.mark.req("V3-27.11", "V3-04.09")
async def test_a_decision_runs_again_to_the_same_answer_from_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """One recorded decision is run again from the web, from the phone and through the API. All three find the decision that was recorded, and none of them makes an order."""
    ws, p = organisation, organisation.platform
    decision = (await with_assessed_idea(ws))["decision_id"]
    page = await site.signed_in(ws.manager, f"/decisions/{decision}")
    await page.get_by_role("button", name="Run it again").click()
    await expect(page.get_by_role("button", name="Run it once more")).to_be_enabled()
    same = "The recorded inputs and rules reproduce the recorded numbers and decision."
    await expect(page.get_by_text(same)).to_be_visible()

    await phone.sign_in(ws.manager)
    await phone.section("Opportunities")
    await phone.tap("BTCINR")
    await phone.tap("See the signed decision record")
    await phone.tap("Check this decision again")
    await phone.wait("It came out the same")
    await phone.reach(same)

    job = await p.call(
        "createReplay", ws.manager,
        json={"decision_id": decision, "replay_type": "EVIDENCE", "seed": 0},
    )  # fmt: skip
    await p.deliver()
    job = await p.call("getReplay", ws.manager, replay_id=job["replay_id"])
    assert (job["status"], job["detail"]) == ("MATCHED", same)
    assert (await p.call("listOrders", ws.manager))["items"] == []
    assert site.complaints == []


@pytest.mark.scenario("AT-31.05")
@pytest.mark.req("V3-29.05", "V3-04.09")
async def test_the_cost_of_a_trade_is_the_same_on_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The cost analysis of one order shows the same charges, price movement and total shortfall on the web and on the phone as the API gives."""
    ws, p = organisation, organisation.platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order())
    await p.deliver()
    known = await p.call("getOrderTca", ws.manager, order_id=order["order_id"])
    assert D(known["explicit_costs"]["total"]) > 0
    expected = {
        "Price moved before filling": known["arrival_slippage"]["amount"],
        "Cost of the part not filled": known["opportunity_cost"]["amount"],
        "Total shortfall": known["implementation_shortfall"]["amount"],
    }
    page = await site.signed_in(ws.manager, "/costs")
    table = page.get_by_role("table", name="Cost of each order")
    await table.get_by_role("button").first.click()
    dialog = page.get_by_role("dialog", name="What this order cost")
    await expect(dialog).to_be_visible()
    total = dialog.get_by_text("Total", exact=True).locator("xpath=following-sibling::*[1]")
    await phone.sign_in(ws.manager)
    await phone.section("Costs")
    await phone.reach("Cost of each order")
    await phone.tap(f"Buy {known['executed_quantity']} BTCINR")
    charged = D(known["explicit_costs"]["total"])
    assert abs(plain(await total.inner_text()) - charged) < CENT
    assert (
        abs(plain(after(await phone.reach("Charges in total"), "Charges in total")) - charged)
        < CENT
    )
    for label, value in expected.items():
        assert abs(plain(await beside(dialog, label).inner_text()) - D(value)) < CENT, label
        assert abs(plain(after(await phone.reach(label), label)) - D(value)) < CENT, label
    assert site.complaints == []


@pytest.mark.scenario("AT-31.06")
@pytest.mark.req("V3-01.02", "V3-29.01", "V3-29.04")
async def test_an_order_is_the_same_order_from_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The same small market order is placed on the web, on the phone and through the API. Each is reviewed before it is sent, passes the same number of risk checks, fills on the simulated venue at the same rate of charges, and is then listed on the web and on the phone."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, f"/trade?instrument={ws.instrument}")
    ticket = page.get_by_role("main")
    await ticket.get_by_label("Order type").select_option(label="Market")
    await ticket.get_by_label("Quantity").fill("0.0005")
    await ticket.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog", name="Review your order")
    await review.get_by_role("button", name="Place simulated buy order").click()
    await expect(page.get_by_role("dialog")).to_contain_text("Filled")

    await phone.sign_in(ws.manager)
    await phone.section("Trade")
    await phone.tap("New order")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.tap("Limit")
    await phone.tap("Market")
    await phone.enter("Quantity", "0.0005")
    seen = await phone.tap("Review order")
    assert "Review your order" in seen
    for text in ["Simulated", "Would be accepted"]:
        assert text in await phone.reach(text)
    assert len((await p.call("listOrders", ws.manager))["items"]) == 1, "a review sends nothing"
    seen = await phone.tap("Place simulated buy order")
    assert seen[0] == "Filled" and "Simulated" in seen

    await p.call("submitOrder", ws.manager, json=await ws.order(quantity="0.0005"))
    await p.deliver()
    orders = (await p.call("listOrders", ws.manager))["items"]
    assert len(orders) == 3
    same, rates = set(), set()
    for order in orders:
        intent = order["intent"]
        same.add((order["state"], order["mode"], order["simulated"], intent["side"], intent["type"],
                  D(order["filled_quantity"]), order["account_id"], intent["instrument_id"]))  # fmt: skip
        cost = await p.call("getOrderTca", ws.manager, order_id=order["order_id"])
        value = D(order["average_fill_price"]["amount"]) * D(order["filled_quantity"])
        rates.add((D(cost["explicit_costs"]["total"]) / value).quantize(D("0.00001")))
    assert len(same) == 1 and len(rates) == 1, (same, rates)

    await page.goto("/trade")
    rows = page.get_by_role("table", name="Orders").get_by_role("row")
    await expect(rows.filter(has_text="BTCINR")).to_have_count(3)
    await phone.back()
    await phone.section("Home")
    await phone.section("Trade")
    for order in orders:
        price = f"{D(order['average_fill_price']['amount']):.2f}"
        await phone.reach(f"Market · 0.0005 of 0.0005 filled · {price} INR")
    assert site.complaints == []


@pytest.mark.scenario("AT-31.07")
@pytest.mark.req("V3-04.06", "V3-11.02")
async def test_limits_and_permissions_change_for_everyone(
    site: Any, phone: Any, organisation: Any
) -> None:
    """A risk officer lowers one limit on the phone, another on the web and a third through the API; each becomes the next version of the same policy, and the others show it. One bot permission is withdrawn from each, and all three are withdrawn for everyone."""
    ws, p = organisation, organisation.platform
    version = await ws.strategy_version(*(await trend(p, ws)), "Trend")
    mandates = {await ws.mandate(version) for _ in range(3)}

    async def withdrawn() -> set[str]:
        found = (await p.call("listMandates", ws.officer))["items"]
        return {m["mandate_id"] for m in found if m["status"] == "REVOKED"}

    start = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    await phone.sign_in(ws.officer)
    await phone.section("Risk")
    await phone.tap("Change limits")
    await phone.enter("Largest single order (INR)", "9001")
    await phone.tap("Save limits")
    seen = await phone.reach("Largest single order")
    assert plain(after(seen, "Largest single order")) == 9001
    await phone.tap("Withdraw")
    await phone.tap("Withdraw mandate")
    first = await withdrawn()
    assert len(first) == 1

    page = await site.signed_in(ws.officer, "/risk")
    main, dialog = page.get_by_role("main"), page.get_by_role("dialog")
    await expect(beside(main, "Largest single order")).to_contain_text("9,001")
    await main.get_by_role("button", name="Change limits").click()
    await dialog.get_by_label("Largest loss in one day (INR)").fill("902")
    await dialog.get_by_role("button", name="Save limits").click()
    await expect(beside(main, "Largest loss in one day")).to_contain_text("902")
    await main.get_by_role("button", name="Withdraw").first.click()
    await dialog.get_by_role("button", name="Withdraw mandate").click()
    await expect(dialog).to_be_hidden()
    second = await withdrawn()
    assert len(second) == 2 and first < second

    now = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json={**now["limits"], "max_orders_per_minute": 7},
        headers={"If-Match": f'"{now["version"]}"'},
    )  # fmt: skip
    [last] = mandates - second
    await p.call("revokeMandate", ws.officer, mandate_id=last)

    final = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    assert final["version"] == start["version"] + 3
    assert D(final["limits"]["max_order_notional"]["amount"]) == 9001
    assert D(final["limits"]["max_daily_loss"]["amount"]) == 902
    assert await withdrawn() == mandates
    await page.reload()
    await expect(beside(main, "Orders per minute")).to_have_text("7")
    await expect(main.get_by_role("table", name="Bot permissions").get_by_text("Withdrawn")).to_have_count(3)  # fmt: skip
    await expect(main.get_by_role("button", name="Withdraw")).to_have_count(0)
    await phone.back()
    await phone.section("Risk")
    seen = await phone.reach("Orders per minute")
    assert after(seen, "Orders per minute") == "7"
    seen = await phone.reach("Bot permissions for Practice")
    assert "Withdraw" not in seen
    assert site.complaints == []


@pytest.mark.scenario("AT-31.11")
@pytest.mark.req("V3-04.06")
async def test_the_risk_of_an_account_is_watched_from_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The risk officer keeps the risk page open while the price of what the account holds
    falls. The web shows it without being asked again, the phone shows the same figures, and
    both are those risk refuses by: first near the limit, then reached, when a purchase is
    refused."""
    ws, p = organisation, organisation.platform
    bought = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert bought["state"] == "FILLED", bought
    await p.deliver()
    held = D(bought["filled_quantity"]) * D(bought["average_fill_price"]["amount"])
    policy = await p.call("getRiskPolicy", ws.officer, account_id=ws.account)
    limit = {"amount": str((held * D("0.085")).quantize(CENT)), "currency": "INR"}
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json={**policy["limits"], "max_daily_loss": limit},
        headers={"If-Match": f'"{policy["version"]}"'},
    )  # fmt: skip

    page = await site.signed_in(ws.officer, "/risk")
    card = page.get_by_role("main").locator("section", has=page.get_by_role("heading", name="Loss limits"))  # fmt: skip
    await expect(card.get_by_text("Within the limits")).to_be_visible()
    await phone.sign_in(ws.officer)

    for factor, words in (("0.925", "Near a limit"), ("0.88", "Limit reached")):
        p.feed.move(ws.instrument, D(factor))
        await expect(card.get_by_text(words, exact=True)).to_be_visible()
        await phone.section("Home")
        await phone.section("Risk")
        seen = await phone.reach(words) + await phone.reach("Loss of the day")
        with p.market_standing_still():  # the loss and the price it comes from, at one moment
            known = await p.call("getRiskStatus", ws.officer, account_id=ws.account)
            quote = await p.call("getQuotes", ws.officer, params={"instrument_ids": ws.instrument})
        lost, most = D(known["daily_loss"]["amount"]), D(limit["amount"])
        # The simulated price moves a little by itself between two looks.
        near = most * D("0.05")
        worth = D(bought["filled_quantity"]) * D(quote["items"][0]["last"])
        assert held - worth <= lost, "at least what the price took"
        assert lost >= most * D("0.8") and (lost >= most) == (words == "Limit reached")
        used, of = after(seen, "Loss of the day").split(" of ")
        assert abs(plain(used) - lost) < near and plain(of) == most
        shown = await beside(card, "Today's loss").inner_text()
        assert abs(plain(shown.split("Limit")[0]) - lost) < near

    refused = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert (refused["state"], refused["reason_codes"][0]) == ("RISK_REJECTED", "RISK_LIMIT")
    assert site.complaints == []


@pytest.mark.scenario("AT-31.08")
@pytest.mark.req("V3-04.03", "V3-01.10")
async def test_live_trading_is_off_and_refused_on_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """The web and the phone both say that live trading is off, and neither has a control that would turn it on. A live account asked for from the web app's own page, and at the address the phone uses, is refused, and no account is made."""
    ws, p = organisation, organisation.platform
    me = await p.call("getMe", ws.manager)
    assert me["live_trading_enabled"] is False
    before = (await p.call("listAccounts", ws.manager))["items"]
    page = await site.signed_in(ws.manager, "/")
    line = page.get_by_role("main").get_by_role("listitem").filter(has_text="Live trading")
    await expect(line).to_contain_text("Off")
    await page.goto("/settings")
    await expect(beside(page.get_by_role("main"), "Live trading")).not_to_contain_text("On")
    await expect(page.get_by_role("main").get_by_role("button", name=re.compile("live", re.I))).to_have_count(0)  # fmt: skip
    await expect(page.get_by_role("switch")).to_have_count(0)

    await phone.sign_in(ws.manager)
    seen = await phone.section("Home")
    seen += await phone.reach("Live trading is off")
    assert "Live trading is on" not in seen

    asked = {"name": "Live", "kind": "LIVE", "base_currency": "INR"}
    status = await page.evaluate(
        """async (body) => (await fetch("/api/v1/accounts", {
            method: "POST", body: JSON.stringify(body),
            headers: {"Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID()},
        })).status""",
        asked,
    )
    assert status == 422
    async with httpx.AsyncClient(base_url=site.api) as client:
        refused = await client.post(
            "/v1/accounts", json=asked,
            headers={"Authorization": f"Bearer {ws.manager.token}", "Idempotency-Key": "a" * 32},
        )  # fmt: skip
        assert refused.status_code == 422, refused.text
    assert (await p.call("listAccounts", ws.manager))["items"] == before


async def trend(p: Any, ws: Any) -> tuple[Any, str]:
    found = (await p.call("listStrategyTemplates", ws.manager))["items"]
    one = next(t for t in found if t["kind"] == "TREND_FOLLOWING")
    return one["spec"], one["kind"]


@pytest.mark.scenario("AT-31.12")
@pytest.mark.req("V3-04.16")
async def test_no_trade_and_paused_are_states_of_their_own_on_every_client(
    site: Any, phone: Any, organisation: Any
) -> None:
    """A bot paused on the phone is Paused on the web and in the API, decides nothing while the
    market goes on, and runs again only when its owner resumes it on the web. An idea that was
    not traded is called No trade with its recorded reason, is found by that name, and neither
    client says that anything was lost or missed by it."""
    ws, p = organisation, organisation.platform
    version = await ws.strategy_version(EVERY_CANDLE, "DCA", "Regular buying")
    bot = await ws.bot(
        version, await ws.mandate(version),
        parameters={"capital": {"amount": "50000", "currency": "INR"}},
    )  # fmt: skip
    await p.call("controlBot", ws.manager, bot_id=bot, action="start")
    name = (await p.call("getBot", ws.manager, bot_id=bot))["name"]

    async def decided() -> int:
        """How many orders there are after two more candles."""
        for _ in range(2):
            p.advance(minutes=15)
            await worker.pump(p.apps["oms"].state.bots)
            await p.deliver()
        found = await p.call("listOrders", ws.manager, params={"account_id": ws.account})
        return len(found["items"])

    before = await decided()
    assert before > 0
    await phone.sign_in(ws.manager)
    await phone.section("Bots")
    assert "Running" in await phone.tap(name)
    await phone.tap("Pause")
    await phone.wait("Paused")
    assert (await p.call("getBot", ws.manager, bot_id=bot))["state"] == "PAUSED"
    page = await site.signed_in(ws.manager, "/bots")
    main = page.get_by_role("main")
    row = main.get_by_role("table", name="Bots").get_by_role("row", name=re.compile(name))
    await expect(row.get_by_text("Paused", exact=True)).to_be_visible()
    assert await decided() == before

    await row.get_by_role("link").click()
    await main.get_by_role("button", name="Resume").click()
    await page.get_by_role("dialog").get_by_role("button", name="Resume").click()
    await expect(main.get_by_text("Running", exact=True)).to_be_visible()
    assert await decided() > before

    research = await p.service("research", ws.tenant_id)
    for confidence in ("0.90", "0.10"):
        idea = await ws.opportunity(confidence=confidence)
        sent = await p.call("submitOpportunity", research, json=idea)
    declined = sent["candidate"]
    assert (declined["decision_code"], declined["reason_codes"]) == ("NO_TRADE", ["LOW_CONFIDENCE"])
    await page.goto(f"{site.address}/strategies/opportunities")
    await main.get_by_label("Decision").select_option(label="No trade")
    rows = main.get_by_role("table", name="Opportunities").locator("tbody").get_by_role("row")
    await expect(rows).to_have_count(1)
    await expect(rows.get_by_text("No trade", exact=True)).to_be_visible()
    await expect(rows.get_by_text("Confidence is too low")).to_be_visible()
    await rows.get_by_role("link").click()
    await expect(main.get_by_text("No trade", exact=True).first).to_be_visible()
    on_the_web = await main.inner_text()

    await phone.back()
    await phone.section("Opportunities")
    await phone.tap("Decision")
    listed = await phone.tap("No trade")
    assert listed.count("BTCINR") + listed.count("Buy BTCINR") == 1, listed
    assert "No trade" in listed and "Confidence is too low" in listed, listed
    on_the_phone = await phone.tap("BTCINR")
    assert "No trade" in on_the_phone
    for text in (on_the_web, " ".join(on_the_phone)):
        assert not re.search(r"\b(missed|lost|losing|too late|act now|hurry)\b", text, re.I), text
    assert site.complaints == []
