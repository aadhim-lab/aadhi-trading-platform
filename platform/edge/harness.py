"""The edge proxy of this commit, run for real on this machine, for tests.

The Caddyfile, the firewall and the routing table are the ones the image is built with. What
differs is given from outside: addresses without certificates, and where the services are.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import subprocess
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

EDGE = Path(__file__).resolve().parent
MODULES = {"http.handlers.rate_limit", "http.handlers.waf"}


def generator() -> ModuleType:
    """``generate_routes.py``, which is a script beside this file and not in a package."""
    spec = importlib.util.spec_from_file_location("generate_routes", EDGE / "generate_routes.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lacks(binary: str) -> set[str]:
    """The modules our proxy needs and ``binary`` was built without."""
    listed = subprocess.run([binary, "list-modules"], capture_output=True, text=True, check=True)
    return MODULES - set(listed.stdout.split())


def _free_ports(count: int) -> list[int]:
    held = [socket.socket() for _ in range(count)]
    try:
        for sock in held:
            sock.bind(("127.0.0.1", 0))
        return [int(sock.getsockname()[1]) for sock in held]
    finally:
        for sock in held:
            sock.close()


@dataclass(frozen=True)
class Edge:
    web: int
    api: int
    gateway: int
    log: Path

    def call(
        self,
        port: int,
        method: str,
        path: str,
        headers: Mapping[str, str] | None = None,
        content: bytes | None = None,
    ) -> tuple[int, dict[str, str], dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(method, path, body=content, headers=dict(headers or {}))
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


@contextmanager
def running(
    binary: str,
    work: Path,
    upstreams: Mapping[str, str],
    sign_in_per_minute: int = 100_000,
    tradingview: str = "127.0.0.1",
) -> Iterator[Edge]:
    """``upstreams`` says where each service and the web app listen, by name."""
    for name in ("Caddyfile", "waf.caddy"):
        (work / name).write_text((EDGE / name).read_text())
    (work / "routes.caddy").write_text(generator().render())
    web, api, gateway = _free_ports(3)
    edge = Edge(web, api, gateway, work / "caddy.log")
    environment = {
        "HOME": str(work),
        "XDG_DATA_HOME": str(work / "data"),
        "XDG_CONFIG_HOME": str(work / "config"),
        "AADHI_ACME_EMAIL": "ops@example.com",
        "AADHI_RATE_PER_MINUTE": "100000",
        "AADHI_RATE_CHANGES_PER_MINUTE": "100000",
        "AADHI_RATE_SIGN_IN_PER_MINUTE": str(sign_in_per_minute),
        "AADHI_TRADINGVIEW_ADDRESSES": tradingview,
        # Any name, not only 127.0.0.1: a browser that is sent to "localhost" says so.
        "AADHI_SITE_ADDRESS": f"http://:{web}",
        "AADHI_API_ADDRESS": f"http://:{api}",
        "AADHI_GATEWAY_LISTEN": f"http://127.0.0.1:{gateway}",
        **{f"AADHI_UPSTREAM_{name.upper()}": address for name, address in upstreams.items()},
    }
    with edge.log.open("w") as log:
        process = subprocess.Popen(
            [binary, "run", "--config", str(work / "Caddyfile"), "--adapter", "caddyfile"],
            cwd=work, env=environment, stdout=log, stderr=subprocess.STDOUT,
        )  # fmt: skip
        try:
            _until_ready(edge, process)
            yield edge
        finally:
            process.terminate()
            process.wait(timeout=10)


def _until_ready(edge: Edge, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 30
    while True:
        try:
            if edge.call(edge.gateway, "GET", "/healthz")[0] == 200:
                return
        except OSError:
            pass
        if process.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("the edge proxy did not start:\n" + edge.log.read_text()[-3000:])
        time.sleep(0.1)
