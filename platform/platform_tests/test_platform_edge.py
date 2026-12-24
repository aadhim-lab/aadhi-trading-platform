"""The edge proxy, run for real: what it routes, what it refuses and how it limits.

The proxy is started with the repository's Caddyfile and the routing table generated from
the contract. Every service and the web app are replaced by a stand-in that answers with its
own name, so each test sees exactly where a request went.
"""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from aadhi_contracts import operations

from .conftest import PLATFORM

pytestmark = [pytest.mark.req("V3-05.02", "V3-15.01"), pytest.mark.at("AT-05", "AT-09")]

EDGE = PLATFORM / "edge"
SIGN_IN_LIMIT = 5


def _generator():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("generate_routes", EDGE / "generate_routes.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


routes = _generator()
PUBLIC_BETA = [op for op in operations.OPERATIONS if not op.internal and op.phase == "beta"]
NOT_ROUTED = [op for op in operations.OPERATIONS if op.internal or op.phase != "beta"]
SERVICES = sorted({op.owner for op in operations.OPERATIONS})


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stand_in(name: str) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _answer(self) -> None:
            if self.headers.get("Upgrade") == "websocket":
                self.send_response(101)
                self.send_header("Connection", "Upgrade")
                self.send_header("Upgrade", "websocket")
                self.end_headers()
                self.wfile.write(f"{name} {self.path}\n".encode())
                self.close_connection = True
                return
            if "broken=1" in self.path:  # as when a service is being restarted
                self.close_connection = True
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            body = json.dumps(
                {"upstream": name, "path": self.path, "headers": dict(self.headers.items())}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


@dataclass(frozen=True)
class Edge:
    web: int
    api: int
    gateway: int
    log: Path

    def call(
        self, port: int, method: str, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            raw = response.read()
            got = {k.lower(): v for k, v in response.getheaders()}
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = {"raw": raw.decode(errors="replace")}
            return response.status, got, body
        finally:
            conn.close()


@pytest.fixture(scope="module")
def edge(caddy: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Edge]:
    work = tmp_path_factory.mktemp("edge")
    (work / "Caddyfile").write_text((EDGE / "Caddyfile").read_text())
    (work / "routes.caddy").write_text(routes.render())
    servers = []
    env = {
        "HOME": str(work),
        "XDG_DATA_HOME": str(work / "data"),
        "XDG_CONFIG_HOME": str(work / "config"),
        "AADHI_ACME_EMAIL": "ops@example.com",
        "AADHI_RATE_PER_MINUTE": "100000",
        "AADHI_RATE_SIGN_IN_PER_MINUTE": str(SIGN_IN_LIMIT),
    }
    for name in [*SERVICES, "web"]:
        server, port = _stand_in(name)
        servers.append(server)
        env[f"AADHI_UPSTREAM_{name.upper()}"] = f"127.0.0.1:{port}"
    running = Edge(web=_free_port(), api=_free_port(), gateway=_free_port(), log=work / "caddy.log")
    env["AADHI_SITE_ADDRESS"] = f"http://127.0.0.1:{running.web}"
    env["AADHI_API_ADDRESS"] = f"http://127.0.0.1:{running.api}"
    env["AADHI_GATEWAY_LISTEN"] = f"http://127.0.0.1:{running.gateway}"
    log = (work / "caddy.log").open("w")
    process = subprocess.Popen(
        [caddy, "run", "--config", str(work / "Caddyfile"), "--adapter", "caddyfile"],
        cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                if running.call(running.gateway, "GET", "/healthz")[0] == 200:
                    break
            except OSError:
                pass
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(
                    "the edge proxy did not start:\n" + (work / "caddy.log").read_text()[-3000:]
                )
            time.sleep(0.2)
        yield running
    finally:
        process.terminate()
        process.wait(timeout=10)
        log.close()
        for server in servers:
            server.shutdown()


def _concrete(path: str) -> str:
    out = path
    while "{" in out:
        start, end = out.index("{"), out.index("}")
        out = out[:start] + "x1" + out[end + 1 :]
    return out


def test_every_public_beta_operation_has_a_route_and_nothing_else_does() -> None:
    import re

    patterns = {service: re.compile(p) for service, p in routes.service_patterns().items()}
    for op in PUBLIC_BETA:
        owners = [s for s, p in patterns.items() if p.match(_concrete(op.path))]
        assert owners == [op.owner], f"{op.operation_id}: routed to {owners}"
    public_paths = {op.path for op in PUBLIC_BETA}
    for op in NOT_ROUTED:
        if op.path in public_paths:
            continue  # the same path carries a beta operation with another method
        assert not any(p.match(_concrete(op.path)) for p in patterns.values()), op.operation_id
    assert "internal" not in routes.render()


def test_a_parameter_is_one_segment_and_patterns_are_anchored() -> None:
    import re

    patterns = [re.compile(p) for p in routes.service_patterns().values()]
    for bad in ["/v1/accounts/a/b/c/d/e", "/v1/accountsx", "/x/v1/accounts", "/v1/accounts/../x/y"]:
        assert not any(p.match(bad) for p in patterns), bad


def test_api_address_routes_every_operation_to_its_owner(edge: Edge) -> None:
    for op in PUBLIC_BETA:
        if op.path.startswith("/v1/auth/"):
            continue  # limited per address; covered by the sign-in tests below
        status, _, body = edge.call(edge.api, op.method, _concrete(op.path))
        assert (status, body.get("upstream")) == (200, op.owner), op.operation_id
        assert body["path"] == _concrete(op.path)


def test_gateway_serves_the_same_routes_under_api_for_the_web_server(edge: Edge) -> None:
    for op in PUBLIC_BETA:
        status, _, body = edge.call(edge.gateway, op.method, "/api" + _concrete(op.path))
        assert (status, body.get("upstream")) == (200, op.owner), op.operation_id
        assert body["path"] == _concrete(op.path)


@pytest.mark.parametrize("port_of", ["api", "gateway"])
def test_internal_later_phase_and_unknown_paths_are_not_routed(edge: Edge, port_of: str) -> None:
    port, prefix = (edge.api, "") if port_of == "api" else (edge.gateway, "/api")
    public_paths = {op.path for op in PUBLIC_BETA}
    refused = [_concrete(op.path) for op in NOT_ROUTED if op.path not in public_paths]
    assert any(path.startswith("/internal/") for path in refused)
    refused += [
        "/",
        "/healthz",
        "/readyz",
        "/docs",
        "/openapi.json",
        "/v1/nothing",
        "/v1/accounts/a/b/c/d",
    ]
    for path in refused:
        status, headers, body = edge.call(port, "POST", prefix + path)
        assert status == 404, path
        assert "upstream" not in body, path
        assert headers["content-type"].startswith("application/problem+json")
        assert body["code"] == "NOT_FOUND" and body["trace_id"]


def test_web_address_sends_everything_to_the_web_app(edge: Edge) -> None:
    for path in ["/", "/sign-in", "/api/v1/accounts", "/internal/v1/service-tokens"]:
        status, headers, body = edge.call(edge.web, "GET", path)
        # The web app decides what exists; the edge never sends its address to a service.
        assert (status, body.get("upstream")) == (200, "web"), path
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert "max-age=" in headers["strict-transport-security"]
    assert "server" not in headers


@pytest.mark.parametrize("port_of", ["web", "api"])
def test_the_live_connection_reaches_its_service_and_its_ticket_is_not_logged(
    edge: Edge, port_of: str
) -> None:
    ticket = f"st1.secret-of-{port_of}"
    with socket.create_connection(("127.0.0.1", getattr(edge, port_of)), timeout=10) as sock:
        sock.sendall(
            f"GET /v1/stream?ticket={ticket}&x=1 HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n\r\n".encode()
        )
        got = b""
        while chunk := sock.recv(4096):
            got += chunk
    assert got.startswith(b"HTTP/1.1 101 ")
    assert f"control /v1/stream?ticket={ticket}&x=1".encode() in got
    deadline = time.monotonic() + 10
    while "ticket=hidden" not in (text := edge.log.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "ticket=hidden" in text and ticket not in text


def test_an_invitation_is_not_logged(edge: Edge) -> None:
    page = "/accept-invitation?token=inv1.ten_x.inv_x.part-of-a-tester"
    assert edge.call(edge.web, "GET", page)[0] == 200
    assert edge.call(edge.web, "GET", f"{page}&broken=1")[0] == 503
    assert edge.call(edge.web, "GET", "/after-it", {"Referer": f"http://127.0.0.1{page}"})[0] == 200
    deadline = time.monotonic() + 10
    while "/after-it" not in (text := edge.log.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "/after-it" in text and "token=hidden" in text and "part-of-a-tester" not in text


def test_what_a_client_says_about_itself_is_not_passed_on(edge: Edge) -> None:
    forged = {
        "X-Forwarded-For": "203.0.113.9",
        "X-Real-Ip": "203.0.113.9",
        "X-Tenant-Id": "tenant_other",
    }
    for port, path in [
        (edge.api, "/v1/accounts"),
        (edge.gateway, "/api/v1/accounts"),
        (edge.web, "/"),
    ]:
        _, _, body = edge.call(port, "GET", path, forged)
        seen = {k.lower(): v for k, v in body["headers"].items()}  # type: ignore[union-attr]
        assert seen["x-forwarded-for"] == "127.0.0.1"
        assert seen["x-real-ip"] == "127.0.0.1"
        assert "x-tenant-id" not in seen


def test_sign_in_is_limited_per_address_on_both_public_addresses(edge: Edge) -> None:
    for port, path in [(edge.api, "/v1/auth/sign-in"), (edge.web, "/session/sign-in")]:
        statuses = [edge.call(port, "POST", path)[0] for _ in range(SIGN_IN_LIMIT)]
        assert statuses == [200] * SIGN_IN_LIMIT
        status, headers, body = edge.call(port, "POST", path)
        assert status == 429
        assert int(headers["retry-after"]) >= 1
        assert headers["content-type"].startswith("application/problem+json")
        assert body["code"] == "RATE_LIMITED"
        # The rest of the site is not affected by the sign-in budget.
        other = "/v1/accounts" if port == edge.api else "/markets"
        assert edge.call(port, "GET", other)[0] == 200


def test_the_caddyfile_names_no_domain() -> None:
    text = (EDGE / "Caddyfile").read_text()
    brand = json.loads((PLATFORM.parent / "packages/brand/brand.json").read_text())
    assert brand["domain"] not in text
    assert "{$AADHI_SITE_ADDRESS}" in text and "{$AADHI_API_ADDRESS}" in text


def test_routes_file_is_generated_not_committed() -> None:
    ignored = Path(PLATFORM.parent / ".gitignore").read_text()
    assert "platform/edge/routes.caddy" in ignored
