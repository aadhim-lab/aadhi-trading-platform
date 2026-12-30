"""The edge proxy, run for real: what it routes, what it refuses and how it limits.

The proxy is started with the repository's Caddyfile and the routing table generated from
the contract. Every service and the web app are replaced by a stand-in that answers with its
own name, so each test sees exactly where a request went.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from aadhi_contracts import operations

from .conftest import PLATFORM, harness

pytestmark = [pytest.mark.req("V3-05.02", "V3-15.01"), pytest.mark.at("AT-05", "AT-09")]

EDGE = PLATFORM / "edge"
Edge = harness.Edge
SIGN_IN_LIMIT = 5


routes = harness.generator()
PUBLIC_BETA = [op for op in operations.OPERATIONS if not op.internal and op.phase == "beta"]
NOT_ROUTED = [op for op in operations.OPERATIONS if op.internal or op.phase != "beta"]
SERVICES = sorted({op.owner for op in operations.OPERATIONS})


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


@pytest.fixture(scope="module")
def edge(caddy: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Edge]:
    stand_ins = {name: _stand_in(name) for name in [*SERVICES, "web"]}
    upstreams = {name: f"127.0.0.1:{port}" for name, (_, port) in stand_ins.items()}
    try:
        with harness.running(
            caddy, tmp_path_factory.mktemp("edge"), upstreams, SIGN_IN_LIMIT
        ) as running:
            yield running
    finally:
        for server, _ in stand_ins.values():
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
        if op.operation_id == "ingestTradingViewAlert":
            continue  # only on the API address, where the sender's address is known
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


def test_an_answer_of_an_organization_is_not_logged(edge: Edge) -> None:
    page = "/sign-in/organization/idp_1?code=from-the-provider&state=of-this-browser"
    assert edge.call(edge.web, "GET", page)[0] == 200
    deadline = time.monotonic() + 10
    while "code=hidden" not in (text := edge.log.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "code=hidden" in text and "state=hidden" in text
    assert "from-the-provider" not in text and "of-this-browser" not in text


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


@pytest.mark.req("V3-28.03")
def test_alerts_are_taken_from_tradingview_only_and_their_address_is_not_logged(
    edge: Edge, caddy: str, tmp_path: Path
) -> None:
    path = "/v1/signals/tradingview?token=secret-of-a-source"
    alert = json.dumps(
        {"exchange": "NSE", "ticker": "M&M", "side": "buy", "quantity": "1", "sent_at": "2026-12-30T09:15:00Z"}
    ).encode()  # fmt: skip
    json_type = {"Content-Type": "application/json; charset=utf-8"}
    status, _, body = edge.call(edge.api, "POST", path, json_type, alert)
    assert (status, body.get("upstream")) == (200, "ingress")
    # What is not JSON is passed on too: the service tells the person what was wrong with it.
    plain = {"Content-Type": "text/plain; charset=utf-8"}
    for text in (b"RELIANCE crossing 2900", b'alert("buy")', b"{'side': 'buy'}", b"<script>", b""):
        assert edge.call(edge.api, "POST", path, plain, text)[0] == 200, text
        assert edge.call(edge.api, "POST", path, json_type, text)[0] == 200, text
    # Not through the private gateway: there every request comes from the web server.
    status, _, body = edge.call(edge.gateway, "POST", "/api" + path, json_type, alert)
    assert status == 404 and "upstream" not in body

    with harness.running(caddy, tmp_path, {}, tradingview="192.0.2.1 192.0.2.2") as other:
        forged = {**json_type, "X-Forwarded-For": "192.0.2.1", "X-Real-Ip": "192.0.2.1"}
        for spelled in (path, path.replace("/v1/", "//v1/"), path.replace("signals", "sign%61ls")):
            status, _, body = other.call(other.api, "POST", spelled, forged, alert)
            assert status in (403, 404) and "upstream" not in body, spelled
        assert other.call(other.api, "POST", path, forged, alert)[0] == 403
        deadline = time.monotonic() + 10
        while "token=hidden" not in (text := other.log.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "token=hidden" in text and "secret-of-a-source" not in text


def test_the_caddyfile_names_no_domain() -> None:
    text = (EDGE / "Caddyfile").read_text()
    brand = json.loads((PLATFORM.parent / "packages/brand/brand.json").read_text())
    assert brand["domain"] not in text
    assert "{$AADHI_SITE_ADDRESS}" in text and "{$AADHI_API_ADDRESS}" in text


def test_routes_file_is_generated_not_committed() -> None:
    ignored = Path(PLATFORM.parent / ".gitignore").read_text()
    assert "platform/edge/routes.caddy" in ignored
