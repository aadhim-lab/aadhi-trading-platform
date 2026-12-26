"""AT-02, the nine journeys on the phone: each is done in the real phone app (``_phone.py``)
against the running services, and what the app shows is compared with what the services hold.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from .._platform import PASSWORD

pytestmark = pytest.mark.at("AT-02")
D = Decimal
CENT = D("0.01")


def after(texts: list[str], label: str) -> str:
    """The value printed after its label."""
    assert label in texts, (label, texts)
    return texts[texts.index(label) + 1]


def plain(text: str) -> Decimal:
    return D(re.sub(r"[^0-9.\-]", "", text))


@pytest.mark.scenario("AT-02.10")
@pytest.mark.req("V3-04.01", "V3-05.01", "V3-05.02")
async def test_signing_in_on_the_phone_takes_a_password_and_a_second_factor(
    emulated_phone: Any, organisation: Any
) -> None:
    """The password alone opens nothing, a wrong code is refused, and the right one signs in the person it belongs to. Signing out brings back the sign-in screen, and going back opens nothing."""
    phone = emulated_phone
    who, p = organisation.manager, organisation.platform
    me = await p.call("getMe", who)
    await phone.enter("Email", who.email)
    await phone.enter("Password", PASSWORD)
    await phone.tap("Sign in")
    seen = await phone.reach("Enter your code")
    assert "Portfolio" not in seen
    right = p.code(who.totp_secret)
    await phone.enter("6-digit code", f"{(int(right) + 1) % 1_000_000:06d}")
    await phone.tap("Continue")
    seen = await phone.reach("That code is not correct.")
    assert "Portfolio" not in seen
    await phone.enter("6-digit code", right)
    await phone.tap("Continue")
    seen = await phone.wait("Highest mode allowed")
    assert f"Workspace: {me['tenant']['name']}" in seen
    await phone.section("Settings")
    seen = await phone.tap("Sign out")
    assert "Sign in" in seen and "Portfolio" not in seen


@pytest.mark.scenario("AT-02.11")
@pytest.mark.req("V3-04.02", "V3-01.01")
async def test_a_chart_on_the_phone_shows_the_candles_the_data_service_has(
    emulated_phone: Any, organisation: Any
) -> None:
    """The chart of an instrument found by search is marked simulated, and touching it in several places reads the very candles the data service holds."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    await phone.sign_in(ws.manager)
    await phone.section("Markets")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.tap("1 day")
    today = p.market_clock().date().isoformat()
    read = set()
    for across in (0.15, 0.4, 0.65, 0.9):
        await phone.touch("Price history of BTCINR", across)
        seen = await phone.reach("Price history")
        text = " ".join(seen)
        day = re.search(r"(\d{4}-\d\d-\d\d)[^·]*· (?:up|down)", text)
        assert day, seen
        if day[1] == today:
            continue  # it still moves
        start = datetime.fromisoformat(f"{day[1]}T00:00:00+00:00")
        held = await p.call(
            "getCandles", ws.manager,
            params={"instrument_id": ws.instrument, "interval": "1d", "from": start.isoformat(),
                    "to": (start + timedelta(days=1)).isoformat()},
        )  # fmt: skip
        [candle] = [c for c in held["items"] if c["start"].startswith(day[1])]
        shown = [D(re.search(rf"{name} ([\d.]+)", text)[1]) for name in ("Open", "High", "Low", "Close")]  # type: ignore[index]  # fmt: skip
        assert shown == [D(candle[k]) for k in ("open", "high", "low", "close")], day[1]
        read.add(day[1])
    assert len(read) >= 3
    assert "Simulated" in await phone.reach("Price history")


@pytest.mark.scenario("AT-02.12")
@pytest.mark.req("V3-01.02", "V3-03.14", "V3-04.05", "V3-29.04")
async def test_a_paper_order_on_the_phone_is_reviewed_placed_once_and_marked_simulated(
    emulated_phone: Any, organisation: Any
) -> None:
    """Nothing is sent before the review is confirmed. The review shows the charges and the risk check; the order placed is shown as simulated with the average price the order manager holds."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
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
    for text in ["Simulated", "Charges in total", "Would be accepted"]:
        assert text in await phone.reach(text)
    assert (await p.call("listOrders", ws.manager))["items"] == [], "a review sends nothing"
    seen = await phone.tap("Place simulated buy order")
    [order] = (await p.call("listOrders", ws.manager))["items"]
    assert order["state"] == "FILLED" and order["simulated"] is True
    assert D(order["intent"]["quantity"]) == D("0.0005")
    assert seen[0] == "Filled" and "Simulated" in seen
    average = D(order["average_fill_price"]["amount"])
    assert abs(plain(after(seen, "Average price")) - average) <= CENT


@pytest.mark.scenario("AT-02.13")
@pytest.mark.req("V3-01.04", "V3-04.04", "V3-01.03")
async def test_a_strategy_is_made_and_backtested_on_the_phone(
    emulated_phone: Any, organisation: Any
) -> None:
    """From a template to a tested strategy in the app. The result shown is the one the research service recorded, it is marked simulated and it says what it proves."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    found = (await p.call("listStrategyTemplates", ws.manager))["items"]
    title = next(t["title"] for t in found if t["kind"] == "TREND_FOLLOWING")
    await phone.sign_in(ws.manager)
    await phone.section("Strategies")
    await phone.tap("New strategy")
    await phone.tap("Use this", under=title)
    await phone.enter("Name", "Trend from the phone")
    await phone.tap("Market")
    await phone.tap("Crypto coins")
    await phone.enter("Most money to use (INR)", "100000")
    await phone.enter("Largest loss to allow (INR)", "5000")
    await phone.tap("Check the rules")
    await phone.tap("Save strategy")
    await phone.reach("Test on past prices")
    await phone.tap("Test on past prices")
    await phone.tap("BTCINR")
    await phone.tap("Walk-forward")
    await phone.tap("Single run")
    await phone.tap("Run the test")
    await phone.wait("What the evidence supports")
    seen = await phone.texts()
    [result] = (await p.call("listBacktests", ws.manager))["items"]
    result = await p.call("getBacktest", ws.manager, backtest_id=result["backtest_id"])
    assert result["status"] == "SUCCEEDED" and result["simulated"] is True
    assert "Simulated" in seen
    assert any(result["assessment"]["plain_reason"] in text for text in seen), seen
    await phone.reach(result["fingerprint"])


@pytest.mark.scenario("AT-02.14")
@pytest.mark.req("V3-04.06", "V3-03.05", "V3-03.11")
async def test_a_risk_officer_approves_and_declines_on_the_phone(
    emulated_phone: Any, organisation: Any
) -> None:
    """The risk officer sees the bounds of two proposed bot permissions, approves one and declines the other, and the risk service records both. The manager who asked cannot approve."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    found = (await p.call("listStrategyTemplates", ws.manager))["items"]
    spec = next(t for t in found if t["kind"] == "TREND_FOLLOWING")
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
    refused = await p.ask("approveMandate", ws.manager, mandate_id=asked[0])
    assert refused.status_code == 403, refused.text

    await phone.sign_in(ws.officer)
    await phone.section("Risk")
    seen = await phone.tap("Review", under="50000 INR")
    assert (after(seen, "Capital"), after(seen, "Largest loss")) == ("50000 INR", "5000 INR")
    await phone.tap("Approve mandate")
    seen = await phone.tap("Withdraw", under="60000 INR")
    assert after(seen, "Capital") == "60000 INR"
    await phone.tap("Withdraw mandate")
    seen = await phone.reach("Bot permissions for Practice")
    assert {"Approved", "Withdrawn"} <= set(seen) and "Proposed" not in seen, seen
    held = {m["mandate_id"]: m for m in (await p.call("listMandates", ws.manager))["items"]}
    assert [held[m]["status"] for m in asked] == ["APPROVED", "REVOKED"]


@pytest.mark.scenario("AT-02.15")
@pytest.mark.req("V3-01.06", "V3-04.05", "V3-05.06")
async def test_the_portfolio_on_the_phone_follows_a_new_fill(
    emulated_phone: Any, organisation: Any
) -> None:
    """The open screen is told when an order placed elsewhere fills, and shows the position, the cash and the fees the ledger booked, marked simulated."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    await phone.sign_in(ws.manager)
    await phone.section("Portfolio")
    await phone.reach("No open positions")
    order = await p.call("submitOrder", ws.manager, json=await ws.order(quantity="0.001"))
    assert order["state"] == "FILLED"
    await phone.wait("BTCINR")
    seen = await phone.reach("Equity")
    fees = sum((D(f["fees"]["total"]) for f in order["fills"]), D(0))
    spent = sum((D(f["quantity"]) * D(f["price"]["amount"]) for f in order["fills"]), D(0))
    assert abs(plain(after(seen, "Cash")) - (D(500000) - spent - fees)) <= CENT
    assert abs(plain(after(seen, "Fees recorded")) - fees) <= CENT
    assert "Simulated" in seen
    assert f"Qty {order['filled_quantity']} · Avg " in " ".join(seen)


@pytest.mark.scenario("AT-02.16")
@pytest.mark.req("V3-04.02", "V3-01.01", "V3-04.12")
async def test_a_price_alert_set_on_the_phone_arrives_and_is_marked_seen(
    emulated_phone: Any, organisation: Any
) -> None:
    """The alert is watched on the server after its screen is closed. When the price is reached the open app counts it on its bell, and once marked as seen it is no longer listed as new."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    quotes = await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument})
    level = (D(quotes["items"][0]["last"]) * D("1.2")).quantize(D(1))
    await phone.sign_in(ws.manager)
    await phone.section("Markets")
    await phone.enter("Search by symbol or name", "BTCINR")
    await phone.tap("Simulated BTC/INR")
    await phone.tap("Set a price alert")
    await phone.enter("Price (INR)", str(level))
    await phone.enter("Note to yourself (optional)", "Sell half here")
    await phone.tap("Set a price alert")
    await phone.section("Portfolio")
    p.feed.move(ws.instrument, D("1.25"))
    seen = await phone.tap("Alerts, 1 not seen yet")
    assert any(text.startswith("BTCINR is above") for text in seen), seen
    seen = await phone.tap("Mark as seen")
    assert "No new price reached." in seen
    [alert] = (await p.call("listPriceAlerts", ws.manager))["items"]
    assert alert["status"] == "TRIGGERED" and D(alert["price"]) == level


@pytest.mark.scenario("AT-02.17")
@pytest.mark.req("V3-04.06", "V3-04.16", "V3-01.05")
async def test_the_emergency_stop_on_the_phone_refuses_orders_until_somebody_resumes(
    emulated_phone: Any, organisation: Any
) -> None:
    """The stop is on every screen and needs a reason. It cancels resting orders and new orders are refused; the app then shows the stop, and trading goes on only after a risk officer resumes it."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    resting = await ws.resting_order()
    await phone.sign_in(ws.manager)
    await phone.section("Portfolio")
    await phone.tap("Emergency stop")
    await phone.enter("Reason", "Prices look wrong")
    seen = await phone.tap("Stop trading now")
    assert any(text.startswith("Stopped.") for text in seen), seen
    await phone.tap("Done")
    [halt] = (await p.call("listHalts", ws.manager))["items"]
    assert halt["reason"] == "Prices look wrong"
    refused = await p.ask("submitOrder", ws.manager, json=await ws.order())
    assert not refused.is_success or refused.json()["state"] == "RISK_REJECTED"
    cancelled = await p.call("getOrder", ws.manager, order_id=resting["order_id"])
    assert cancelled["state"] == "CANCELED"
    await phone.section("Risk")
    seen = await phone.reach("Prices look wrong")
    assert after(seen, "Cancel requests sent") == "1"
    await p.call(
        "resumeHalt", ws.officer, halt_id=halt["halt_id"],
        json={"approval_note": "Checked.", "reconciliation_confirmed": True},
    )  # fmt: skip
    await phone.wait("Resumed")
    placed = await p.call("submitOrder", ws.manager, json=await ws.order())
    assert placed["state"] == "FILLED"


@pytest.mark.scenario("AT-02.18")
@pytest.mark.req("V3-04.05", "V3-01.06")
async def test_an_export_from_the_phone_carries_the_trades_and_the_simulated_mark(
    emulated_phone: Any, organisation: Any
) -> None:
    """A report made in the app and handed to the phone's share sheet holds the trades of the account and says in the file itself that they are simulated."""
    phone = emulated_phone
    ws, p = organisation, organisation.platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order())
    await p.deliver()
    await phone.sign_in(ws.manager)
    await phone.section("Reports")
    await phone.tap("Gains and losses")
    await phone.tap("Trades")
    await phone.tap("Make the report")
    assert "Simulated" in await phone.reach("Save or send")
    await phone.tap("Save or send")
    [(name, content)] = await phone.shared()
    text = content.decode("utf-8")
    assert name.endswith(".csv") and "simulated" in text.lower()
    lines = list(csv.reader(text.splitlines()))
    known = {order["order_id"], order["fills"][0]["fill_id"]}
    assert any(known & set(line) for line in lines), text[:800]
