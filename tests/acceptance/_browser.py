"""The web app as people use it: the production build in a real browser, against the real
services of the ``platform`` fixture. Nothing between the click and the database is a
stand-in, except that this file does the routing the edge proxy does on the server. Where the
proxy is installed, as in the pipeline, it stands in front with its firewall as on the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import socket
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from aadhi_contracts import operations
from playwright.async_api import Browser, BrowserContext, Page, async_playwright, expect

from ._platform import PASSWORD, Caller, Platform

__all__ = ["Site", "expect", "site", "web_build"]

REPO = Path(__file__).resolve().parents[2]
WEB = REPO / "apps" / "web"
PATIENCE_MS = 20_000
expect.set_options(timeout=PATIENCE_MS)
_PARAMETER = re.compile(r"\\\{[^}]+\\\}")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[Any]]
Send = Callable[[Any], Awaitable[None]]


def web_build() -> Path:
    """Build the web app as its container image does and lay it out the same way."""
    command = ["pnpm", "--filter", "@aadhi/web", "run", "build"]
    made = subprocess.run(command, cwd=REPO, capture_output=True, text=True, check=False)
    assert made.returncode == 0, f"the web app does not build:\n{made.stdout}\n{made.stderr}"
    app = WEB / ".next" / "standalone" / "apps" / "web"
    for source, target in (
        (WEB / ".next" / "static", app / ".next" / "static"),
        (WEB / "public", app / "public"),
    ):
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
    return app / "server.js"


def chrome() -> str:
    """The browser installed on this machine; the pipeline's machines come with Chrome."""
    wanted = os.environ.get("AADHI_CHROME")
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
    found = wanted or next((path for name in names if (path := shutil.which(name))), None)
    assert found, "these tests need Chrome or Chromium; name it in AADHI_CHROME"
    return found


def free_ports(count: int) -> list[int]:
    """Different free ports. Each is held until all are chosen: asked for one after another,
    the system can give the same port twice, and the front would then call itself."""
    with contextlib.ExitStack() as held:
        probes = [held.enter_context(socket.socket()) for _ in range(count)]
        for probe in probes:
            probe.bind(("127.0.0.1", 0))
        return [int(probe.getsockname()[1]) for probe in probes]


class _Gateway:
    """The private gateway: each public path of the beta to the service that owns it."""

    def __init__(self, platform: Platform) -> None:
        self._platform = platform
        self._routes = [
            (re.compile(_PARAMETER.sub("[^/]+", re.escape(operation.path))), operation.owner)
            for operation in operations.OPERATIONS
            if not operation.internal and operation.phase == "beta"
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope["path"].removeprefix("/api")
        if scope["type"] == "websocket":  # the phone app connects here, the web app at the front
            await self._platform.apps["control"]({**scope, "path": path}, receive, send)
            return
        owner = next((who for route, who in self._routes if route.fullmatch(path)), None)
        if owner is None or owner in self._platform.down:
            await _answer(send, 503 if owner else 404)
            return
        inner = {**scope, "path": path, "raw_path": path.encode()}
        await self._platform.apps[owner](inner, receive, send)


class _Front:
    """The public address: the live connection to its service, everything else to the web app."""

    def __init__(self, platform: Platform, web: str) -> None:
        self._platform = platform
        self._web = httpx.AsyncClient(base_url=web, timeout=30, follow_redirects=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await self._platform.apps["control"](scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        target = scope["raw_path"].decode()
        if scope["query_string"]:
            target += f"?{scope['query_string'].decode()}"
        request = self._web.build_request(
            scope["method"], target, headers=scope["headers"], content=body
        )
        try:
            answer = await self._web.send(request, stream=True)
        except httpx.HTTPError:
            await _answer(send, 503)
            return
        try:
            data = b"".join([chunk async for chunk in answer.aiter_raw()])
        finally:
            await answer.aclose()
        hop = {b"transfer-encoding", b"connection", b"keep-alive", b"content-length"}
        headers = [(k.lower(), v) for k, v in answer.headers.raw if k.lower() not in hop]
        headers.append((b"content-length", str(len(data)).encode()))
        start = {"type": "http.response.start", "status": answer.status_code, "headers": headers}
        await send(start)
        await send({"type": "http.response.body", "body": data})

    async def close(self) -> None:
        await self._web.aclose()


async def _answer(send: Send, status: int) -> None:
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b""})


@asynccontextmanager
async def _serving(app: Any, port: int) -> AsyncIterator[None]:
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", access_log=False, lifespan="off",
        timeout_graceful_shutdown=1,
        timeout_keep_alive=75,  # longer than a client keeps one, as the edge of the real server does
    )  # fmt: skip
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[attr-defined]
    task = asyncio.create_task(server.serve())
    while not server.started:
        assert not task.done(), task.exception() if task.done() else ""
        await asyncio.sleep(0.02)
    try:
        yield
    finally:
        server.should_exit = True
        await task


class Site:
    """The running web app, and a browser to open it with."""

    def __init__(
        self, platform: Platform, address: str, unguarded: str, api: str, browser: Browser
    ) -> None:
        self.platform, self.address, self._browser = platform, address, browser
        self.unguarded = unguarded
        """The web app without the edge proxy in front, to see what it withstands by itself."""
        self.api = api
        """Where the phone app and other clients reach the same services."""
        self.contexts: list[BrowserContext] = []
        self.complaints: list[str] = []
        """What the browser reported as an error: a script that failed or was blocked."""

    async def open(self, path: str = "/sign-in", **options: Any) -> Page:
        """A browser nobody has signed in with, at ``path``."""
        options = {
            "base_url": self.address, "viewport": {"width": 1280, "height": 900},
            "locale": "en-IN", **options,
        }  # fmt: skip
        context = await self._browser.new_context(**options)
        context.set_default_timeout(PATIENCE_MS)
        self.contexts.append(context)
        page = await context.new_page()
        page.on("pageerror", lambda error: self.complaints.append(str(error)))
        page.on(
            "console",
            lambda message: (
                self.complaints.append(message.text)
                if "Content Security Policy" in message.text
                else None
            ),
        )
        await page.goto(path)
        return page

    async def signed_in(self, person: Caller, path: str = "/", **options: Any) -> Page:
        """``person``, signed in through the form with password and authenticator code."""
        page = await self.open(f"/sign-in?next={path}", **options)
        await page.get_by_label("Email").fill(person.email)
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_label("Six-digit code").fill(self.platform.code(person.totp_secret))
        await page.get_by_role("button", name="Continue").click()
        await page.wait_for_url(f"{self.address}{path}")
        return page


async def _work(platform: Platform) -> None:
    """What runs beside the requests on the server: relays, workers and price alerts."""
    while True:
        await platform.deliver()
        await platform.apps["data"].state.alert_evaluator.run_once()
        await asyncio.sleep(0.2)


@asynccontextmanager
async def serving_api(platform: Platform) -> AsyncIterator[str]:
    """The address of the API, without the web app, for a program outside this process."""
    [port] = free_ports(1)
    hub = platform.apps["control"].state.stream
    async with _serving(_Gateway(platform), port):
        await hub.start()
        work = asyncio.create_task(_work(platform))
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            await hub.stop()


@asynccontextmanager
async def site(
    platform: Platform,
    server_js: Path,
    guard: Callable[[dict[str, str]], AbstractContextManager[Any]] | None = None,
) -> AsyncIterator[Site]:
    """``guard`` starts the edge proxy in front of the named upstreams."""
    gateway, web, front = free_ports(3)
    node = shutil.which("node")
    assert node, "the web app needs Node.js"
    environment = {
        "PATH": os.environ["PATH"], "NODE_ENV": "production", "HOSTNAME": "127.0.0.1",
        "PORT": str(web), "AADHI_API_URL": f"http://127.0.0.1:{gateway}/api",
        "NEXT_TELEMETRY_DISABLED": "1",
    }  # fmt: skip
    hub = platform.apps["control"].state.stream
    inside = _Front(platform, f"http://127.0.0.1:{web}")
    process = subprocess.Popen(
        [node, str(server_js)], env=environment, cwd=server_js.parent,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        async with _serving(_Gateway(platform), gateway), _serving(inside, front):
            await hub.start()
            work = asyncio.create_task(_work(platform))
            try:
                async with httpx.AsyncClient() as probe:
                    for _ in range(200):
                        with contextlib.suppress(httpx.HTTPError):
                            await probe.get(f"http://127.0.0.1:{web}/sign-in")
                            break
                        assert process.poll() is None, "the web server stopped"
                        await asyncio.sleep(0.05)
                async with async_playwright() as playwright:
                    browser = await playwright.chromium.launch(
                        executable_path=chrome(), args=["--no-sandbox"]
                    )
                    behind = {"web": f"127.0.0.1:{front}", "control": f"127.0.0.1:{front}"}
                    with guard(behind) if guard else contextlib.nullcontext() as edge:
                        public = edge.web if edge else front
                        opened = Site(
                            platform, f"http://localhost:{public}", f"http://localhost:{front}",
                            environment["AADHI_API_URL"], browser,
                        )  # fmt: skip
                        try:
                            yield opened
                        finally:
                            await browser.close()
            finally:
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                await hub.stop()
    finally:
        process.terminate()
        process.wait(timeout=10)
        await inside.close()
