"""AT-23, terminal: what the screens of the real web app say about their data, the mode and
the risk state, and whether people who cannot see or use a mouse can work with them."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from .._browser import REPO, expect

pytestmark = pytest.mark.at("AT-23")

AXE = REPO / "apps" / "web" / "node_modules" / "axe-core" / "axe.min.js"
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]
PAGES = REPO / "apps" / "web" / "src" / "app"


@pytest.mark.scenario("AT-23.01")
@pytest.mark.req("V3-29.02", "V3-04.02", "V3-05.09")
async def test_the_chart_says_when_its_prices_are_late_missing_or_cannot_be_loaded(
    site: Any, organisation: Any
) -> None:
    """Fresh prices are shown with their time. When the feed stops, the page says that the
    price is out of date and that orders are refused, and they are. A share without a feed has no
    invented price or chart, and when the data service is gone the page says so and shows no
    figure from before."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager, f"/markets/{ws.instrument}")
    chart = page.get_by_role("img", name=re.compile("Price history of BTCINR"))
    late = page.get_by_text("This price is out of date.")
    await expect(chart).to_be_visible()
    await expect(page.get_by_text(re.compile("^As of")).first).to_be_visible()
    await expect(late).to_have_count(0)

    p.feed.silent.add(ws.instrument)
    p.advance(minutes=2)
    await expect(late).to_be_visible()
    refused = await p.ask("submitOrder", ws.manager, json=await ws.order())
    assert not refused.is_success or refused.json()["state"] == "RISK_REJECTED"
    p.feed.silent.clear()
    await expect(late).to_have_count(0)

    listed = await p.call("listInstruments", ws.manager, params={"q": "RELIANCE", "venue": "NSE"})
    await page.goto(f"/markets/{listed['items'][0]['instrument_id']}")
    await expect(page.get_by_text("No price history for this period")).to_be_visible()
    await expect(page.get_by_text("No price yet for this instrument")).to_be_visible()
    await expect(page.get_by_role("img", name=re.compile("Price history"))).to_have_count(0)

    await page.goto(f"/markets/{ws.instrument}")
    await expect(chart).to_be_visible()
    p.down.add("data")
    try:
        await page.goto(f"/markets/{ws.instrument}")
        await expect(page.get_by_text(re.compile("Could not load")).first).to_be_visible()
        await expect(chart).to_have_count(0)
    finally:
        p.down.clear()
    await page.get_by_role("button", name="Try again").first.click()
    await expect(chart).to_be_visible()
    assert site.complaints == []


@pytest.mark.scenario("AT-23.02")
@pytest.mark.req("V3-29.05", "V3-27.16", "V3-04.09", "V3-13.15")
async def test_a_decision_is_replayed_from_its_record_and_not_from_todays_prices(
    site: Any, organisation: Any
) -> None:
    """The decision record opens on the web, its signatures are checked there, and running the
    decision again gives the recorded answer although the market has halved since."""
    ws, p = organisation, organisation.platform
    research = await p.service("research", ws.tenant_id)
    evidence = await p.call("submitOpportunity", research, json=await ws.opportunity())
    decision = evidence["candidate"]["decision_id"]
    p.feed.move(ws.instrument, Decimal("0.5"))
    page = await site.signed_in(ws.manager, f"/decisions/{decision}")
    await expect(page.get_by_role("main").get_by_text("Simulated", exact=True).first).to_be_visible()  # fmt: skip
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/v1/replays")
    ) as sent:
        await page.get_by_role("button", name="Run it again").click()
    replay_id = (await (await sent.value).json())["replay_id"]
    await expect(page.get_by_role("button", name="Run it once more")).to_be_enabled()
    held = await p.call("getReplay", ws.manager, replay_id=replay_id)
    assert held["status"] == "MATCHED", held
    await expect(page.get_by_text(held["detail"])).to_be_visible()

    await page.get_by_role("button", name="Make a copy").click()
    await page.get_by_role("button", name="Check the signatures").click()
    await expect(page.get_by_text(re.compile(r"\d+ events checked\."))).to_be_visible()
    assert site.complaints == []


@pytest.mark.scenario("AT-23.07")
@pytest.mark.req("V3-03.12", "V3-01.10", "V3-04.03", "V3-29.01")
@pytest.mark.parametrize("width", [1280, 390], ids=["desktop", "phone"])
async def test_every_trading_screen_shows_the_mode_the_risk_state_and_the_simulated_mark(
    site: Any, organisation: Any, width: int
) -> None:
    """On a desktop and on a phone: every trading screen says that trading is on paper only
    and live trading is off, marks its results as simulated, and has the emergency stop. After a
    stop every one of them says that trading is stopped."""
    ws, p = organisation, organisation.platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order())
    await p.deliver()
    size = {"width": width, "height": 844}
    page = await site.signed_in(ws.manager, "/", viewport=size, has_touch=width < 600)
    screens = ["/", f"/trade?order={order['order_id']}", "/trade", "/portfolio", "/bots", "/costs", "/reports", "/risk", f"/markets/{ws.instrument}"]  # fmt: skip
    stopped = page.get_by_text("Trading is stopped:")
    for halted in (False, True):
        if halted:
            await ws.halt(ws.manager)
        for screen in screens:
            await page.goto(screen)
            body = page.locator("body")
            await expect(body).to_contain_text("Paper trading only. Live trading is off.")
            await expect(page.get_by_text("Simulated", exact=True).first).to_be_visible()
            # The stop is reachable: a dialog may lie over it, then it stays in the page.
            assert await page.get_by_role("button", name="Emergency stop", include_hidden=True).count()  # fmt: skip
            await expect(stopped).to_have_count(1 if halted else 0)
    assert site.complaints == []


def _pages() -> set[str]:
    """Every page the web app has, as its folder names it."""
    found = set()
    for file in PAGES.rglob("page.tsx"):
        parts = [x for x in file.relative_to(PAGES).parent.parts if not x.startswith("(")]
        found.add("/" + "/".join(parts))
    return found


async def _violations(page: Any) -> list[str]:
    found = await page.evaluate(
        "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)",
        RULES,
    )
    return [
        f"{v['id']}: {node['target']} {node['failureSummary'][:300]}"
        for v in found
        for node in v["nodes"]
    ]


@pytest.mark.scenario("AT-23.06")
@pytest.mark.req("V3-03.15")
@pytest.mark.parametrize(
    ("theme", "width"), [("light", 1280), ("dark", 390)], ids=["light-desktop", "dark-phone"]
)
async def test_no_page_breaks_an_automated_accessibility_rule(
    site: Any, busy: Any, theme: str, width: int
) -> None:
    """Every page of the web app, filled with the data of a workspace in use, is checked
    with axe-core against the WCAG 2.2 A and AA rules a program can check, in the light theme on a
    desktop and the dark theme on a phone. None is broken, and no page scrolls sideways."""
    ws, p = busy, busy.platform
    who = ws.manager
    first = {
        "strategies": (await p.call("listStrategies", who))["items"][0]["strategy_id"],
        "backtests": (await p.call("listBacktests", who))["items"][0]["backtest_id"],
        "bots": (await p.call("listBots", who))["items"][0]["bot_id"],
        "evaluations": (await p.call("listEvaluations", who))["items"][0]["evaluation_id"],
        "opportunities": (await p.call("listOpportunities", who))["items"][0],
    }
    candidate = first["opportunities"]
    candidate = candidate.get("candidate", candidate)
    ids = {
        "/bots/[botId]": f"/bots/{first['bots']}",
        "/markets/[instrumentId]": f"/markets/{ws.instrument}",
        "/markets/compare": f"/markets/compare?ids={ws.instrument}",
        "/sign-in/organization/[provider]": "/sign-in/organization/one?code=c&state=s",
        "/strategies/[strategyId]": f"/strategies/{first['strategies']}",
        "/strategies/[strategyId]/compare": f"/strategies/{first['strategies']}/compare",
        "/strategies/evaluations/[evaluationId]": f"/strategies/evaluations/{first['evaluations']}",
        "/strategies/backtests/[backtestId]": f"/strategies/backtests/{first['backtests']}",
        "/strategies/opportunities/[candidateId]": f"/strategies/opportunities/{candidate['candidate_id']}",
        "/decisions/[decisionId]": f"/decisions/{candidate['decision_id']}",
    }
    missing = [route for route in _pages() if "[" in ids.get(route, route)]
    assert missing == [], "a new page needs an example in `ids` above"
    size = {"width": width, "height": 844}
    look = {"viewport": size, "color_scheme": theme, "reduced_motion": "reduce"}
    manager = await site.signed_in(who, "/", **look)
    admin = await site.signed_in(ws.admin, "/", **look)
    stranger = await site.open(**look)
    script = Path(AXE).read_text(encoding="utf-8")
    broken: dict[str, list[str]] = {}
    for route in sorted(_pages()):
        page = {"/people": admin, "/audit": admin}.get(route, manager)
        page = (
            stranger
            if route.startswith(("/sign-in", "/accept-invitation", "/check-record"))
            else page
        )
        await page.goto(ids.get(route, route))
        await expect(page.get_by_role("heading", level=1).first).to_be_visible()
        await expect(page.locator("[aria-busy=true]")).to_have_count(0)
        await page.evaluate(script)
        found = await _violations(page)
        if await page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
            found.append("the page scrolls sideways")
        if found:
            broken[route] = found
    assert broken == {}
    # The check itself works: a field without a name is found.
    await stranger.evaluate("document.body.append(document.createElement('input'))")
    assert any(v.startswith("label:") for v in await _violations(stranger))
    assert site.complaints == []
