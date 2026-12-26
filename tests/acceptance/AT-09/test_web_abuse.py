"""AT-09, security of the web app: hostile text, hostile sites and what every answer carries.
The independent penetration test is not replaced by these tests."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from .._browser import expect
from .._platform import PASSWORD

pytestmark = pytest.mark.at("AT-09")

MARK = "window.__taken=1"
HOSTILE = f"<img src=x onerror={MARK}><script>{MARK}</script>"


@pytest.mark.scenario("AT-09.02")
@pytest.mark.req("V3-04.10", "V3-15.01")
async def test_text_people_enter_is_shown_and_never_run(site: Any, organisation: Any) -> None:
    """Markup and scripts in an account name, a watchlist, a strategy, a note and the reason of
    a halt are shown as they were typed. Even a script that got into the page would not run,
    because the content policy of the page stops it."""
    ws, p = organisation, organisation.platform
    who = ws.manager
    await p.call("createWatchlist", who, json={"name": HOSTILE[:60], "instrument_ids": []})
    await p.call(
        "createJournalNote", who,
        json={"account_id": ws.account, "text": HOSTILE, "tags": ["plan"]},
    )  # fmt: skip
    template = next(
        t for t in (await p.call("listStrategyTemplates", who))["items"]
        if t["kind"] == "TREND_FOLLOWING"
    )  # fmt: skip
    await p.call(
        "createStrategy", who,
        json={"name": HOSTILE[:80], "kind": template["kind"], "spec": template["spec"]},
    )  # fmt: skip
    await p.call(
        "createHalt", who,
        json={"scope": "ACCOUNT", "scope_id": ws.account, "reason": HOSTILE, "cancel_open_orders": False},
    )  # fmt: skip
    page = await site.signed_in(who)
    for path in ("/markets/watch", "/portfolio", "/strategies", "/risk", "/trade"):
        await page.goto(path)
        await expect(page.get_by_text("<img src=x onerror=", exact=False).first).to_be_visible()
        assert await page.locator("img[src=x]").count() == 0
        assert await page.evaluate("window.__taken") is None, path
    assert site.complaints == []

    await page.evaluate(
        "code => { const s = document.createElement('script'); s.textContent = code;"
        " const holder = document.createElement('div'); holder.innerHTML = '<img src=x onerror=\"' + code + '\">';"
        " document.body.append(holder); document.body.insertAdjacentHTML('beforeend', '<script>' + code + '</' + 'script>'); }",
        MARK,
    )  # fmt: skip
    await page.wait_for_timeout(500)
    assert await page.evaluate("window.__taken") is None
    assert any("Content Security Policy" in c for c in site.complaints)


@pytest.mark.scenario("AT-09.02")
@pytest.mark.req("V3-04.10", "V3-15.01")
async def test_another_site_cannot_act_as_a_signed_in_person(site: Any, organisation: Any) -> None:
    """A page on another site, open in the browser of somebody who is signed in, sends a
    form, a script request and a frame to the web app. None acts, reads or shows anything, and a
    request that carries the cookies but comes from another site is refused."""
    ws, p = organisation, organisation.platform
    page = await site.signed_in(ws.manager)
    halt = f"{site.address}/api/v1/halts"
    evil = "http://evil.example/"
    body = f"""<form id=f method=post enctype=text/plain action="{halt}"><input name=a value=b></form>
      <iframe id=i src="{site.address}/portfolio"></iframe>"""

    async def answer(route: Any) -> None:
        await route.fulfill(content_type="text/html", body=body)

    await page.context.route(f"{evil}**", answer)
    other = await page.context.new_page()
    await other.goto(evil)
    outcome = await other.evaluate(
        """async url => { try { const r = await fetch(url, {method: 'POST', credentials: 'include',
           headers: {'Content-Type': 'text/plain'}, body: '{}'}); return r.type + r.status; }
           catch (e) { return 'blocked'; } }""",
        halt,
    )
    assert outcome == "blocked"
    frame = next(f for f in other.frames if f != other.main_frame)
    assert "Portfolio" not in await frame.content(), "the app cannot be put in a frame"
    async with other.expect_navigation():
        await other.evaluate("document.getElementById('f').submit()")
    assert '"status":403' in (await other.content()).replace(" ", "")
    assert (await p.call("listHalts", ws.manager))["items"] == []

    cookies = "; ".join(f"{c['name']}={c['value']}" for c in await page.context.cookies())
    order = await ws.order()
    for origin in ({"origin": "http://evil.example"}, {"sec-fetch-site": "cross-site"}, {}):
        async with _client(site) as http:
            sent = await http.post(
                "/api/v1/orders", json=order,
                headers={"cookie": cookies, "Idempotency-Key": "forged-request-1", **origin},
            )  # fmt: skip
        assert sent.status_code == 403, origin
    assert (await p.call("listOrders", ws.manager))["items"] == []


@pytest.mark.scenario("AT-09.02")
@pytest.mark.req("V3-04.10", "V3-15.01", "V3-05.08")
async def test_every_page_carries_its_protection_and_leads_nowhere_else(
    site: Any, organisation: Any
) -> None:
    """Every page and API answer carries the security headers, the script policy is new for
    each request and allows nothing inline, sign-in leads only to this site, and the web
    server passes on no internal path and no path that would return a token."""
    ws = organisation
    async with _client(site) as http:
        nonces = set()
        for path in ("/sign-in", "/", "/portfolio", "/risk", "/no-such-page", "/api/v1/me"):
            got = await http.get(path)
            assert got.headers["x-content-type-options"] == "nosniff", path
            assert got.headers["x-frame-options"] == "DENY", path
            assert "max-age=" in got.headers["strict-transport-security"], path
            assert got.headers["referrer-policy"], path
            assert "x-powered-by" not in got.headers, path
            if path.startswith("/api/"):
                assert "no-store" in got.headers["cache-control"], path
                continue
            policy = got.headers["content-security-policy"]
            rules = dict(r.split(" ", 1) for r in policy.split("; ") if " " in r)
            assert rules["default-src"] == "'self'" and rules["object-src"] == "'none'"
            assert rules["frame-ancestors"] == "'none'" and rules["base-uri"] == "'self'"
            assert "unsafe" not in rules["script-src"] + rules["style-src"], policy
            nonces.add(re.search(r"'nonce-([^']+)'", rules["script-src"])[1])  # type: ignore[index]
        assert len(nonces) == 5

        for path in (
            "/api/internal/v1/passport/events", "/api/v1/auth/sign-in", "/api/v1/auth/refresh",
            "/api/v1/auth/mfa/verify", "/api/v1/../internal/v1/service-tokens",
            "/api/v1/%2e%2e/internal/v1/service-tokens",
        ):  # fmt: skip
            got = await http.post(path, json={}, headers={"origin": site.address})
            # A path that climbs is refused by the firewall already, where it stands in front.
            refused = {400, 403, 404, 405} if "%2e" in path else {400, 404, 405}
            assert got.status_code in refused, (path, got.status_code)

    for n, target in enumerate(
        ("https://evil.example/", "//evil.example/", "/\\evil.example", "javascript:alert(1)")
    ):
        # The firewall refuses some of these already. The web app must not need it.
        page = await site.open(
            f"/sign-in?next={target.replace('//', '%2F%2F')}", base_url=site.unguarded
        )
        await page.get_by_label("Email").fill(ws.manager.email)
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_label("Six-digit code").fill(site.platform.code(ws.manager.totp_secret))
        await page.get_by_role("button", name="Continue").click()
        await expect(page.get_by_role("heading", name="Home", level=1)).to_be_visible()
        assert page.url == f"{site.unguarded}/", (n, target)
    assert site.complaints == []


def _client(site: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=site.address, timeout=20)
