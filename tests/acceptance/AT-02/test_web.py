"""AT-02, client parity: the nine journeys on the web, in a real browser against the real
services (``_browser.py``). What the screen says is compared with what the services hold."""

from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

import pytest

from .._browser import expect
from .._platform import PASSWORD, R, tradebook

pytestmark = pytest.mark.at("AT-02")
D = Decimal


def plain(text: str) -> Decimal:
    """The number in a printed amount such as ``₹1,71,84,258.00``."""
    return D(re.sub(r"[^0-9.\-]", "", text))


def definition(place: Any, term: str) -> Any:
    """The value printed beside a label."""
    return place.locator("dt", has_text=re.compile(rf"^{re.escape(term)}$")).locator("xpath=following-sibling::dd[1]")  # fmt: skip


def card(page: Any, title: str) -> Any:
    heading = page.get_by_role("heading", name=title, exact=True, level=2)
    return page.locator("section, article, div").filter(has=heading).last


async def _password(page: Any, person: Any) -> None:
    await page.get_by_label("Email").fill(person.email)
    await page.get_by_label("Password").fill(PASSWORD)
    await page.get_by_role("button", name="Sign in").click()


async def price(ws: Any) -> Decimal:
    found = await ws.platform.call(
        "getQuotes", ws.manager, params={"instrument_ids": ws.instrument}
    )
    return D(found["items"][0]["last"])


@pytest.mark.scenario("AT-02.01")
@pytest.mark.req("V3-04.01", "V3-04.10", "V3-05.01", "V3-05.02")
async def test_signing_in_takes_a_password_and_a_second_factor(
    site: Any, organisation: Any
) -> None:
    """The password alone opens nothing, a wrong code is refused, and the right one signs in.
    No token is within reach of a script on the page, and signing out ends the session on the
    server."""
    ws = organisation
    page = await site.open("/portfolio")
    await page.wait_for_url(re.compile(r"/sign-in"))
    await page.goto("/sign-in?next=/portfolio")
    await _password(page, ws.manager)
    code = page.get_by_label("Six-digit code")
    await expect(code).to_be_visible()
    before = await page.request.get("/api/v1/me")
    assert before.status == 401, "the password is only the first step"

    right = site.platform.code(ws.manager.totp_secret)
    await code.fill(f"{(int(right) + 1) % 1_000_000:06d}")
    await page.get_by_role("button", name="Continue").click()
    await expect(page.get_by_text("Those details were not accepted.")).to_be_visible()
    assert (await page.request.get("/api/v1/me")).status == 401

    if not await code.is_visible():
        await _password(page, ws.manager)
    await code.fill(right)
    await page.get_by_role("button", name="Continue").click()
    await expect(page.get_by_role("heading", name="Portfolio", level=1)).to_be_visible()
    me = await (await page.request.get("/api/v1/me")).json()
    assert me["user"]["user_id"] == ws.manager.user_id

    cookies = {c["name"]: c for c in await page.context.cookies()}
    held = [c for name, c in cookies.items() if name.startswith("__Host-aq_")]
    assert held, sorted(cookies)
    assert all(c["httpOnly"] and c["secure"] and c["sameSite"] == "Strict" for c in held)
    seen = await page.evaluate(
        "() => document.cookie + JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage})"
    )
    assert not any(c["value"] and c["value"] in seen for c in held)

    kept = "; ".join(f"{c['name']}={c['value']}" for c in held)
    await page.get_by_role("button", name="Sign out").click()
    await page.wait_for_url(re.compile(r"/sign-in"))
    stolen = await (await site.open()).request.get("/api/v1/me", headers={"cookie": kept})
    assert stolen.status == 401, "a copy of the cookies is worthless after signing out"
    assert site.complaints == []


@pytest.mark.scenario("AT-02.02")
@pytest.mark.req("V3-04.02", "V3-01.01")
async def test_a_chart_shows_the_candles_the_data_service_has(site: Any, organisation: Any) -> None:
    """The chart draws the candles the data service holds, says that they are simulated, can
    be read candle by candle with the keyboard, and changes with the candle length."""
    ws = organisation
    page = await site.signed_in(ws.manager, "/markets")
    await page.get_by_label(re.compile("Search|Find|Symbol", re.I)).first.fill("BTCINR")
    await page.get_by_role("link", name="BTCINR").first.click()
    await expect(page.get_by_role("heading", name="BTCINR · SIM", level=1)).to_be_visible()
    await expect(page.locator("main").get_by_text("Simulated", exact=True).first).to_be_visible()
    await page.get_by_text("1 day", exact=True).click()
    chart = page.get_by_role("img", name=re.compile("Price history of BTCINR"))
    figure = page.locator("figure", has=chart)
    today = ws.platform.market_clock().date()
    held = await ws.platform.call(
        "getCandles", ws.manager,
        params={"instrument_id": ws.instrument, "interval": "1d", "from": f"{today - timedelta(days=30)}T00:00:00Z",
                "to": f"{today}T00:00:00Z"},
    )  # fmt: skip
    past = {c["start"][:10]: c for c in held["items"]}
    await chart.focus()
    read = 0
    for _ in range(4):
        await page.keyboard.press("ArrowLeft")
        text = await figure.inner_text()
        found = re.search(r"(\d{1,2} \w{3} \d{4}).*?Open\s+([\d,.]+).*?High\s+([\d,.]+).*?Low\s+([\d,.]+).*?Close\s+([\d,.]+)", text, re.S)  # fmt: skip
        assert found, text
        day = datetime.strptime(found[1].replace("Sept", "Sep"), "%d %b %Y").date().isoformat()  # noqa: DTZ007
        candle = past.get(day)
        if candle is None:
            continue  # today's, which still moves
        shown = [plain(found[n]) for n in (2, 3, 4, 5)]
        assert shown == [D(candle[k]) for k in ("open", "high", "low", "close")], day
        read += 1
    assert read >= 2
    assert site.complaints == []


@pytest.mark.scenario("AT-02.03")
@pytest.mark.req("V3-01.02", "V3-03.14", "V3-04.05", "V3-29.04")
async def test_a_paper_order_is_reviewed_confirmed_placed_once_and_marked_simulated(
    site: Any, organisation: Any
) -> None:
    """Nothing is sent before the review is confirmed. The review shows the account, the
    estimated charges and the risk check. A double press places one order, and the order and
    its fill are shown as simulated with the figures the order manager holds."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, f"/trade?instrument={ws.instrument}")
    ticket = page.get_by_role("main")
    await ticket.get_by_label("Order type").select_option(label="Market")
    await ticket.get_by_label("Quantity").fill("0.0005")
    await ticket.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog", name="Review your order")
    await expect(review.get_by_text("Would be accepted")).to_be_visible()
    await expect(review.get_by_text("Simulated", exact=True).first).to_be_visible()
    await expect(review.get_by_text("Practice", exact=True)).to_be_visible()
    await expect(review.get_by_text("Charges in total")).to_be_visible()
    assert (await p.call("listOrders", ws.manager))["items"] == [], "a review sends nothing"

    await review.get_by_role("button", name="Place simulated buy order").dblclick()
    opened = page.get_by_role("dialog")
    await expect(definition(opened, "Average price")).to_contain_text("₹")
    await expect(opened.get_by_text("Simulated", exact=True).first).to_be_visible()
    [order] = (await p.call("listOrders", ws.manager))["items"]
    assert order["state"] == "FILLED" and order["simulated"] is True
    assert D(order["intent"]["quantity"]) == D("0.0005")
    await expect(opened).to_contain_text("0.0005")
    average = order["average_fill_price"]
    average = D(average["amount"] if isinstance(average, dict) else average)
    printed = plain(await definition(opened, "Average price").inner_text())
    assert abs(printed - average) < 1
    assert site.complaints == []


async def state_the_goal(page: Any) -> None:
    """What the strategy is for. What it should do is filled in from the template."""
    await page.get_by_label("Market", exact=True).select_option(label="Crypto coins")
    await page.get_by_label("Currency", exact=True).select_option(label="INR")
    await page.get_by_label("Most money to use (INR)").fill("1,00,000")
    await page.get_by_label("Largest loss to allow (INR)").fill("5000")


@pytest.mark.scenario("AT-02.04")
@pytest.mark.req("V3-01.04", "V3-04.04", "V3-01.03")
async def test_a_strategy_is_made_and_backtested_and_the_result_is_the_services(
    site: Any, organisation: Any
) -> None:
    """From a template to a tested strategy without leaving the site. The result shown is the
    one the research service recorded, it is marked simulated and it says what it proves."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, "/strategies/new")
    templates = (await p.call("listStrategyTemplates", ws.manager))["items"]
    title = next(t["title"] for t in templates if t["kind"] == "TREND_FOLLOWING")
    await page.get_by_role("button", name=f"Use this: {title}").click()
    await page.get_by_label("Name").fill("Trend from the browser")
    await state_the_goal(page)
    await page.get_by_role("button", name="Check the rules").click()
    await page.get_by_role("button", name="Save strategy").click()
    await expect(page.get_by_role("heading", name="Trend from the browser", level=1)).to_be_visible()  # fmt: skip
    await page.get_by_role("textbox", name="Instrument").fill("BTCINR")
    await page.get_by_role("list", name="Matching instruments").get_by_role("button", name=re.compile("BTCINR SIM ")).click()  # fmt: skip
    await page.get_by_label("Kind of test").select_option(label="Single run")
    await page.get_by_role("button", name="Run the test").click()
    await page.wait_for_url(re.compile(r"/strategies/backtests/"))
    await expect(page.get_by_role("heading", name="What the evidence supports")).to_be_visible(timeout=60_000)  # fmt: skip
    test_id = page.url.rsplit("/", 1)[1]
    result = await p.call("getBacktest", ws.manager, backtest_id=test_id)
    assert result["status"] == "SUCCEEDED" and result["simulated"] is True
    main = page.get_by_role("main")
    await expect(main.get_by_text("Simulated", exact=True).first).to_be_visible()
    await expect(main.get_by_text(result["assessment"]["plain_reason"])).to_be_visible()
    await expect(main.get_by_text(result["fingerprint"])).to_be_visible()
    await expect(main).to_contain_text("The result says nothing about a real market.")
    assert site.complaints == []


@pytest.mark.scenario("AT-02.05")
@pytest.mark.req("V3-04.06", "V3-03.05", "V3-03.11")
async def test_a_risk_officer_approves_one_mandate_and_declines_another(
    site: Any, organisation: Any
) -> None:
    """The manager who asked for a bot's mandate is offered no approval. The risk officer
    sees its bounds, approves one and declines the other, and the risk service records
    both."""
    ws, p = organisation, organisation.platform
    spec = next(
        t for t in (await p.call("listStrategyTemplates", ws.manager))["items"]
        if t["kind"] == "TREND_FOLLOWING"
    )  # fmt: skip
    version = await ws.strategy_version(spec["spec"], spec["kind"], "Trend")
    asked = []
    for capital in ("50000", "60000"):
        terms = {
            "account_id": ws.account, "strategy_version_ids": [version],
            "instrument_ids": [ws.instrument], "mode": "PAPER",
            "max_capital": {"amount": capital, "currency": "INR"},
            "max_loss": {"amount": "5000", "currency": "INR"},
            "expires_at": (p.market_clock() + timedelta(days=5)).isoformat(),
        }  # fmt: skip
        asked.append((await p.call("createMandate", ws.manager, json=terms))["mandate_id"])

    own = await site.signed_in(ws.manager, "/risk")
    await expect(own.get_by_role("button", name="Withdraw")).to_have_count(2)
    await expect(own.get_by_role("button", name="Review")).to_have_count(0)

    page = await site.signed_in(ws.officer, "/risk")
    permissions = page.get_by_role("table", name="Bot permissions")
    await permissions.get_by_role("row", name=re.compile("50,000")).get_by_role("button", name="Review").click()  # fmt: skip
    asks = page.get_by_role("dialog", name="Approve this mandate")
    await expect(asks).to_contain_text("₹50,000.00")
    await expect(asks).to_contain_text("₹5,000.00")
    await asks.get_by_role("button", name="Approve mandate").click()
    await expect(permissions.get_by_text("Approved")).to_be_visible()
    await permissions.get_by_role("row", name=re.compile("60,000")).get_by_role("button", name="Withdraw").click()  # fmt: skip
    await page.get_by_role("dialog").get_by_role("button", name="Withdraw mandate").click()
    await expect(permissions.get_by_text("Withdrawn")).to_be_visible()
    held = {m["mandate_id"]: m for m in (await p.call("listMandates", ws.manager))["items"]}
    assert [held[m]["status"] for m in asked] == ["APPROVED", "REVOKED"]
    assert site.complaints == []


@pytest.mark.scenario("AT-02.06")
@pytest.mark.req("V3-01.06", "V3-04.05", "V3-05.06")
async def test_the_portfolio_shows_what_the_ledger_holds_and_follows_a_new_fill(
    site: Any, organisation: Any
) -> None:
    """The open page is told when an order placed elsewhere fills, and shows the position,
    the cash and the fees the ledger booked, to the paisa and marked simulated."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, "/portfolio")
    await expect(page.get_by_text("No open position")).to_be_visible()
    order = await p.call("submitOrder", ws.manager, json=await ws.order(quantity="0.001"))
    assert order["state"] == "FILLED"
    row = page.get_by_role("table", name="Positions").get_by_role("row").nth(1)
    await expect(row).to_contain_text("BTCINR")
    await expect(row).to_contain_text("0.001")
    held = await p.call("getPortfolio", ws.manager, account_id=ws.account)
    main = page.get_by_role("main")
    await expect(main.get_by_text("Simulated", exact=True).first).to_be_visible()

    def amount(value: Any) -> Decimal:
        one = value[0] if isinstance(value, list) else value
        return D(one["amount"]).quantize(D("0.01"), ROUND_DOWN)

    fees = D("0")
    for fill in order["fills"]:
        fees += D(fill["fees"]["total"])
    cash = (
        D("500000") - sum(D(f["quantity"]) * D(f["price"]["amount"]) for f in order["fills"]) - fees
    )
    assert abs(plain(await definition(main, "Cash").first.inner_text()) - cash) <= D("0.01")
    assert abs(plain(await definition(main, "Fees paid").first.inner_text()) - fees) <= D("0.01")
    assert abs(amount(held["cash"]) - cash) <= D("0.01")
    assert site.complaints == []


@pytest.mark.scenario("AT-02.07")
@pytest.mark.req("V3-04.02", "V3-01.01", "V3-04.12")
async def test_a_price_alert_set_on_the_web_arrives_and_is_marked_seen(
    site: Any, organisation: Any
) -> None:
    """The alert is watched on the server while its page is closed. When the price is
    reached the bell of another open page counts it, only for the person who set it."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, f"/markets/{ws.instrument}")
    level = (await price(ws) * D("1.2")).quantize(D(1))
    await page.get_by_label("Price (INR)").fill(str(level))
    await page.get_by_label("Note to yourself (optional)").fill("Sell half here")
    await page.get_by_role("button", name="Set the alert").click()
    await expect(page.get_by_text("Alert set.")).to_be_visible()
    await page.goto("/portfolio")
    await expect(page.get_by_role("link", name="Alerts", exact=True).first).to_be_visible()

    p.feed.move(ws.instrument, D("1.25"))
    bell = page.get_by_role("link", name="Alerts, 1 not seen yet")
    await expect(bell).to_be_visible()
    await bell.click()
    notice = page.get_by_role("list", name="Reached prices").get_by_role("listitem")
    await expect(notice).to_contain_text("BTCINR")
    await expect(notice).to_contain_text("Simulated")
    await notice.get_by_role("button", name=re.compile("Mark as seen")).click()
    await expect(page.get_by_role("list", name="Reached prices")).to_have_count(0)
    await expect(page.get_by_role("link", name="Alerts", exact=True).first).to_be_visible()

    others = await site.signed_in(ws.admin, "/alerts")
    await expect(others.get_by_role("heading", name="Alerts", level=1)).to_be_visible()
    await expect(others.get_by_text("BTCINR")).to_have_count(0)
    assert site.complaints == []


@pytest.mark.scenario("AT-02.08")
@pytest.mark.req("V3-04.06", "V3-04.16", "V3-01.05")
async def test_the_emergency_stop_refuses_orders_until_somebody_else_resumes(
    site: Any, organisation: Any
) -> None:
    """One button on every screen. Resting orders are cancelled, the open page of a colleague
    says that trading is stopped, new orders are refused, and trading goes on only when a risk
    officer resumes it with a reason."""
    ws, p = organisation, organisation.platform
    resting = await ws.resting_order()
    officer = await site.signed_in(ws.officer, "/risk")
    page = await site.signed_in(ws.manager, "/")
    banner = page.get_by_text(re.compile("Trading is stopped:"))
    await expect(banner).to_have_count(0)
    await page.get_by_role("banner").get_by_role("button", name="Emergency stop").click()
    ask = page.get_by_role("dialog", name="Emergency stop")
    await expect(ask.get_by_role("button", name="Stop trading now")).to_be_disabled()
    await ask.get_by_label("Reason").fill("Prices look wrong")
    await ask.get_by_role("button", name="Stop trading now").click()
    await expect(ask.get_by_text("Stopped.")).to_be_visible()
    await ask.get_by_role("button", name="Done").click()
    await expect(banner).to_be_visible()
    await expect(officer.get_by_text(re.compile("Trading is stopped:"))).to_be_visible()
    refused = await p.ask("submitOrder", ws.manager, json=await ws.order())
    if refused.is_success:
        assert refused.json()["state"] == "RISK_REJECTED"
    after = await p.call("getOrder", ws.manager, order_id=resting["order_id"])
    assert after["state"] == "CANCELED"

    await officer.get_by_role("button", name="Resume").first.click()
    form = officer.get_by_role("dialog", name="Resume trading")
    await form.get_by_label("Approval note").fill("The feed was checked")
    await form.get_by_label(re.compile("I have checked")).check()
    await form.get_by_role("button", name="Resume trading").click()
    await expect(form).to_have_count(0)
    await expect(banner).to_have_count(0)
    placed = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert placed["state"] == "FILLED"
    assert site.complaints == []


@pytest.mark.scenario("AT-02.09")
@pytest.mark.req("V3-04.05", "V3-01.06")
async def test_an_export_carries_the_trades_and_the_simulated_mark(
    site: Any, organisation: Any, tmp_path: Path
) -> None:
    """A report made and downloaded on the web holds the trades of the account and says in
    the file itself that they are simulated. A colleague without the account is offered
    nothing."""
    ws, p = organisation, organisation.platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order())
    await p.deliver()
    page = await site.signed_in(ws.manager, "/reports")
    await page.get_by_label("Report", exact=True).select_option(label="Trades")
    await page.get_by_role("button", name="Make the report").click()
    row = page.get_by_role("table", name="Your reports").get_by_role("row").nth(1)
    await expect(row).to_contain_text("Simulated")
    async with page.expect_download() as waiting:
        await row.get_by_role("link", name=re.compile("Download")).click()
    file = tmp_path / "trades.csv"
    await (await waiting.value).save_as(file)
    text = file.read_text(encoding="utf-8")
    assert "simulated" in text.lower(), text[:400]
    lines = list(csv.reader(text.splitlines()))
    assert any(order["fills"][0]["fill_id"] in cell or order["order_id"] in cell for line in lines for cell in line), text[:800]  # fmt: skip

    other = await p.member(ws.admin, R.PORTFOLIO_MANAGER)
    seen = await site.signed_in(other, "/reports")
    await expect(seen.get_by_text("You have no account yet")).to_be_visible()
    assert site.complaints == []


@pytest.mark.scenario("AT-02.21")
@pytest.mark.req("V3-00.02", "V3-27.16")
async def test_one_person_goes_the_whole_way_on_the_web(
    site: Any, organisation: Any, tmp_path: Path
) -> None:
    """One browser, one sign-in, only links, buttons and addresses of the site. A broker's
    file becomes a holding; a market is inspected; a strategy is made and tested; a
    simulated order fills; its signed record is checked and the books agree with it; an assessed
    idea is opened and its decision run again; the stop refuses the next order; and the report has the trade. The risk officer is needed once,
    to resume."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, "/import")
    main, dialog = page.get_by_role("main"), page.get_by_role("dialog")
    await page.get_by_label("Tradebook file").set_input_files(
        {"name": "tradebook.csv", "mimeType": "text/csv", "buffer": tradebook(10)}
    )
    await page.get_by_role("button", name="Read the file").click()
    await page.get_by_role("button", name="Add 1 trade").click()
    await expect(page.get_by_text("1 trade was added to the account.")).to_be_visible()
    await main.get_by_role("link", name=re.compile("See the portfolio")).click()
    holding = page.get_by_role("table", name="Positions").get_by_role("row").nth(1)
    await expect(holding).to_contain_text("RELIANCE")

    await page.goto(f"/markets/{ws.instrument}")
    await expect(page.get_by_role("img", name=re.compile("Price history of BTCINR"))).to_be_visible()  # fmt: skip

    await page.goto("/strategies/new")
    await page.get_by_role("button", name=re.compile("^Use this:")).first.click()
    await page.get_by_label("Name").fill("My first idea")
    await state_the_goal(page)
    await page.get_by_role("button", name="Check the rules").click()
    await page.get_by_role("button", name="Save strategy").click()
    await expect(page.get_by_role("heading", name="My first idea", level=1)).to_be_visible()
    await page.get_by_role("textbox", name="Instrument").fill("BTCINR")
    await page.get_by_role("list", name="Matching instruments").get_by_role("button", name=re.compile("BTCINR SIM ")).click()  # fmt: skip
    await page.get_by_label("Kind of test").select_option(label="Single run")
    await page.get_by_role("button", name="Run the test").click()
    await expect(page.get_by_role("heading", name="What the evidence supports")).to_be_visible(timeout=60_000)  # fmt: skip

    async def review(quantity: str) -> Any:
        await page.goto(f"/trade?instrument={ws.instrument}")
        await expect(main.get_by_text("so it cannot place orders")).to_be_visible()
        await page.get_by_role("combobox", name="Account").first.select_option(label="Practice")
        await main.get_by_label("Order type").select_option(label="Market")
        await main.get_by_label("Quantity").fill(quantity)
        await main.get_by_role("button", name="Review order").click()
        return page.get_by_role("dialog", name="Review your order")

    asked = await review("0.0005")
    await asked.get_by_role("button", name="Place simulated buy order").click()
    await expect(definition(dialog, "Average price")).to_contain_text("₹")
    await expect(dialog.get_by_text("They agree")).to_be_visible(timeout=30_000)
    [order] = (await p.call("listOrders", ws.manager))["items"]
    assert order["state"] == "FILLED" and order["simulated"] is True

    await dialog.get_by_role("link", name=re.compile("decision|record", re.I)).first.click()
    await page.wait_for_url(re.compile(rf"/decisions/{order['intent']['decision_id']}"))
    await page.get_by_role("button", name="Make a copy").click()
    await page.get_by_role("button", name="Check the signatures").click()
    await expect(page.get_by_text(re.compile(r"\d+ events checked\."))).to_be_visible()

    research = await p.service("research", ws.tenant_id)
    await p.call("submitOpportunity", research, json=await ws.opportunity())
    await page.goto("/strategies/opportunities")
    ideas = page.get_by_role("table", name="Opportunities")
    await ideas.get_by_role("row", name=re.compile("BTCINR")).get_by_role("link").click()
    await main.get_by_role("link", name="See the signed decision record").click()
    await page.wait_for_url(re.compile("/decisions/"))
    await page.get_by_role("button", name="Run it again").click()
    await expect(page.get_by_role("button", name="Run it once more")).to_be_enabled()
    await expect(main.get_by_text("Did not match")).to_have_count(0)

    await page.get_by_role("banner").get_by_role("button", name="Emergency stop").click()
    stop = page.get_by_role("dialog", name="Emergency stop")
    await stop.get_by_label("Reason").fill("Enough for today")
    await stop.get_by_role("button", name="Stop trading now").click()
    await expect(stop.get_by_text("Stopped.")).to_be_visible()
    await stop.get_by_role("button", name="Done").click()
    await expect(page.get_by_text(re.compile("Trading is stopped:"))).to_be_visible()
    [halt] = (await p.call("listHalts", ws.manager))["items"]
    refused = await p.ask("submitOrder", ws.manager, json=await ws.order())
    assert not refused.is_success or refused.json()["state"] == "RISK_REJECTED"
    await p.call(
        "resumeHalt", ws.officer, halt_id=halt["halt_id"],
        json={"approval_note": "Checked.", "reconciliation_confirmed": True},
    )  # fmt: skip
    await expect(page.get_by_text(re.compile("Trading is stopped:"))).to_have_count(0)

    await page.goto("/reports")
    await page.get_by_label("Report", exact=True).select_option(label="Trades")
    await page.get_by_role("button", name="Make the report").click()
    row = page.get_by_role("table", name="Your reports").get_by_role("row").nth(1)
    async with page.expect_download() as waiting:
        await row.get_by_role("link", name=re.compile("Download")).click()
    file = tmp_path / "trades.csv"
    await (await waiting.value).save_as(file)
    text = file.read_text(encoding="utf-8")
    assert order["order_id"] in text or order["fills"][0]["fill_id"] in text, text[:400]
    assert site.complaints == []
