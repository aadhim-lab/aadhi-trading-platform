"""AT-09, the front door: an organization's own sign-in, encryption, limits and live access."""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from aadhi_contracts import operations
from aadhi_control import cli, security
from aadhi_sdk.db import Database
from aadhi_sdk.testing_openid import TestProvider, openid_provider

from .._browser import expect, serving_api
from .._platform import R

pytestmark = [pytest.mark.req("V3-05.02"), pytest.mark.at("AT-09")]
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def provider() -> Iterator[TestProvider]:
    with openid_provider() as running:
        yield running


async def _connect(platform: Any, admin: Any, provider: TestProvider, web: str) -> str:
    """What the operator does on the server. The web address is where people are sent back to."""
    control = platform.apps["control"].state.control
    control.settings = dataclasses.replace(control.settings, web_url=web)
    db = Database(platform.database.service_dsn("control"), service="control", max_size=2)
    try:
        answer, code = await cli.connect_sign_in(
            db, security.SecretBox(control.settings.data_key), email=admin.email,
            issuer=provider.issuer, client_id=provider.client_id,
            client_secret=provider.client_secret, local=True,
        )  # fmt: skip
    finally:
        await db.close()
    assert code, answer
    return str(code)


@pytest.mark.scenario("AT-09.16")
async def test_a_member_signs_in_at_their_organization(
    site: Any, organisation: Any, provider: TestProvider
) -> None:
    ws, platform = organisation, site.platform
    code = await _connect(platform, ws.admin, provider, site.address)
    provider.person = {"sub": "e-17", "email": ws.manager.email, "email_verified": True}

    page = await site.open("/sign-in?next=/portfolio")
    await page.get_by_role("button", name="Use your organization's account").click()
    await page.get_by_label("Organization code").fill(code)
    await page.get_by_role("button", name="Continue to your organization").click()
    # The provider knows the person already and sends them straight back.
    box = page.get_by_label("Six-digit code")
    await expect(box).to_be_visible()
    assert page.url == f"{site.address}/sign-in/organization/{code.rpartition('.')[2]}", (
        "the code stays in no address"
    )
    assert (await page.request.get("/api/v1/me")).status == 401, "it is only the first step"
    await box.fill(platform.code(ws.manager.totp_secret))
    await page.get_by_role("button", name="Continue").click()
    await expect(page.get_by_role("heading", name="Portfolio", level=1)).to_be_visible()
    me = await (await page.request.get("/api/v1/me")).json()
    assert me["user"]["user_id"] == ws.manager.user_id

    # By the administrator's link. They stop at their organization, and then try again as
    # somebody of another workspace, whom this provider cannot speak for.
    stranger = await platform.workspace()
    other = await site.open(f"/sign-in?organization={code}")
    refused = other.get_by_text("Your organization's sign-in was not finished.")
    for person in (None, {"sub": "e-99", "email": stranger.email, "email_verified": True}):
        provider.person = person
        await other.get_by_role("button", name="Continue to your organization").click()
        await expect(refused).to_be_visible()
        assert (await other.request.get("/api/v1/me")).status == 401
        await other.goto(f"/sign-in?organization={code}")
    assert site.complaints == []


@pytest.mark.scenario("AT-09.16")
async def test_an_answer_that_is_not_for_this_sign_in_signs_nobody_in(
    platform: Any, provider: TestProvider
) -> None:
    admin = await platform.workspace()
    code = await _connect(platform, admin, provider, "https://app.example.com")
    provider.person = {"sub": "e-1", "email": admin.email, "email_verified": True}

    async def begin() -> tuple[str, dict[str, str]]:
        started = await platform.call(
            "startOrganizationSignIn", None, json={"organization_code": code}
        )
        answer = httpx.get(started["authorization_url"], trust_env=False)
        brought = httpx.URL(answer.headers["Location"]).params
        return started["sign_in_token"], {
            "provider_id": code.rpartition(".")[2],
            "code": brought["code"],
            "state": brought["state"],
        }

    async def finish(token: str, brought: dict[str, str]) -> int:
        answer = await platform.ask(
            "finishOrganizationSignIn", None, json={"sign_in_token": token} | brought
        )
        assert answer.status_code == 200 or answer.json()["code"] == "UNAUTHENTICATED"
        return int(answer.status_code)

    mine, brought = await begin()
    another_browser, _ = await begin()
    assert await finish(another_browser, brought) == 401
    from_another = await begin()
    stranger = await platform.workspace()
    theirs = (await _connect(platform, stranger, provider, "https://app.example.com")).split(".")
    assert await finish(from_another[0], from_another[1] | {"provider_id": theirs[2]}) == 401
    assert await finish(mine, brought) == 200
    assert await finish(mine, brought) == 401, "it works once"
    provider.forge = lambda claims: provider.sign(claims | {"nonce": "of another sign-in"})
    assert await finish(*await begin()) == 401
    provider.forge = lambda claims: provider.sign(
        claims, key=provider.client_secret, algorithm="HS256"
    )
    assert await finish(*await begin()) == 401


def _harness() -> Any:
    spec = importlib.util.spec_from_file_location("edge_harness", REPO / "platform/edge/harness.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its data class looks for it there
    spec.loader.exec_module(module)
    return module


@pytest.mark.scenario("AT-09.17")
def test_from_outside_only_encrypted_connections_are_taken(edge: Any, tmp_path: Path) -> None:
    if edge is None:
        pytest.skip("the edge proxy is not installed")
    for name in ("Caddyfile", "waf.caddy"):
        shutil.copy(REPO / "platform" / "edge" / name, tmp_path)
    (tmp_path / "routes.caddy").write_text(_harness().generator().render())
    names = {"AADHI_SITE_ADDRESS": "app.example.com", "AADHI_API_ADDRESS": "api.app.example.com",
             "AADHI_ACME_EMAIL": "ops@example.com", "HOME": str(tmp_path)}  # fmt: skip
    adapted = subprocess.run(
        [edge.args[0], "adapt", "--config", str(tmp_path / "Caddyfile"), "--adapter", "caddyfile"],
        env=names, capture_output=True, text=True, check=True, cwd=tmp_path,
    )  # fmt: skip
    servers = json.loads(adapted.stdout)["apps"]["http"]["servers"].values()
    listening = {address: server for server in servers for address in server["listen"]}
    # :8080 is the gateway of the private network. The server opens 80 and 443 only, and what
    # comes to 80 is sent on to 443.
    assert set(listening) == {":443", ":8080"}
    assert not listening[":443"].get("automatic_https", {}).get("disable")
    compose = (REPO / "platform/compose/docker-compose.server.yml").read_text()
    assert set(re.findall(r'^\s+- "([\d:/a-z]+)"$', compose, re.M)) == {
        "80:80", "443:443", "443:443/udp",
    }  # fmt: skip


@pytest.mark.scenario("AT-09.17")
def test_who_tries_too_often_is_slowed_down(edge: Any, tmp_path: Path) -> None:
    if edge is None:
        pytest.skip("the edge proxy is not installed")
    nobody = dict.fromkeys({o.owner for o in operations.OPERATIONS} | {"web"}, "127.0.0.1:9")
    with edge(tmp_path, nobody, sign_in_per_minute=4) as running:
        tries = [
            running.call(running.api, "POST", path)
            for path in ["/v1/auth/sign-in", "/v1/auth/organization/finish"] * 3
        ]
        assert [status for status, _, _ in tries] == [503] * 4 + [429] * 2
        assert int(tries[-1][1]["retry-after"]) >= 1
        assert running.call(running.api, "GET", "/v1/accounts")[0] == 503, "the rest goes on"


@pytest.mark.scenario("AT-09.17")
async def test_the_live_connection_needs_a_fresh_ticket_and_takes_it_once(
    platform: Any,
) -> None:
    admin = await platform.workspace()
    person = await platform.member(await platform.step_up(admin), R.PORTFOLIO_MANAGER)
    assert (await platform.ask("createStreamTicket", None)).status_code == 401
    issued = await platform.call("createStreamTicket", person)

    async with serving_api(platform) as api:

        async def opened(ticket: str) -> str | int:
            address = f"{api.replace('http', 'ws', 1)}/v1/stream?ticket={ticket}"
            async with websockets.connect(address, proxy=None) as socket:
                try:
                    return str(json.loads(await socket.recv())["kind"])
                except websockets.ConnectionClosed as closed:
                    return closed.rcvd.code if closed.rcvd else 0

        assert isinstance(await opened(issued["ticket"]), str)
        assert await opened(issued["ticket"]) == 4401, "a ticket works once"
        assert await opened(person.token) == 4401, "the key of the API opens it neither"
        assert await opened(secrets.token_urlsafe(32)) == 4401
