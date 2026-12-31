"""AT-09.12: an address, a database, a network and keys of its own, apart from the existing
AADHI platform."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

pytestmark = [
    pytest.mark.at("AT-09"),
    pytest.mark.scenario("AT-09.12"),
    pytest.mark.req("V3-05.12"),
]

REPO = Path(__file__).parents[3]
SERVICES = sorted(p.name for p in (REPO / "services").iterdir() if p.is_dir())
STACK: dict[str, Any] = yaml.safe_load(
    (REPO / "platform/compose/docker-compose.server.yml").read_text()
)


def existing_platform() -> re.Pattern[str]:
    """The addresses of the existing platform, as the guard of every pull request lists them.
    They are read, not imported, since a guard can only be loaded together with the others."""
    guard = ast.parse((REPO / "tests/guards/test_separation.py").read_text())
    [listed] = [
        node.value
        for node in guard.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "EXISTING_PLATFORM"
    ]
    patterns: list[str] = ast.literal_eval(listed)
    assert len(patterns) >= 5
    return re.compile("|".join(patterns), re.I)


EXISTING = existing_platform()

CALLED = {
    "public.coindcx.com": "public prices of the crypto venue, for our own testers",
    "api.coindcx.com": "the list of that venue's instruments",
    "api.upstox.com": "share and futures quotes with the owner's own read-only token",
    "assets.upstox.com": "the public lists of what NSE and BSE trade",
    "api.gdeltproject.org": "public news",
}
"""Every address outside that a service or connector calls, and what for."""

READ_BY_PEOPLE = {"www.gdeltproject.org", "zerodha.com", "bford.info", "github.com"}
"""Sources named in comments and shown to people as links. No program calls them."""


def test_the_programs_call_nothing_but_what_is_on_this_list() -> None:
    """Every full address written in the services, the connectors and the shared package is a
    part of this platform or on the list above. A new one has to be added here, where somebody
    sees it. None is of the existing AADHI platform."""
    domain = json.loads((REPO / "packages/brand/brand.json").read_text())["domain"]
    assert domain == "quant.aadhi.io" and not EXISTING.search(domain)
    # "{owner}" stands for the name of a service, in the assistant's list of what it reads.
    parts = {*SERVICES, "gateway", "web", domain, "{owner}"}
    found: dict[str, str] = {}
    for root in ["services", "adapters", "packages/sdk/python/src"]:
        for path in (REPO / root).rglob("*.py"):
            if "src" not in path.parts or path.name.startswith("testing"):
                continue
            for address in re.findall(r"""(?:https?|wss?)://[^\s"'`<>)]+""", path.read_text()):
                host = urlsplit(address).hostname or ""
                found.setdefault(host, str(path.relative_to(REPO)))
    strange = {
        h: where
        for h, where in found.items()
        if h not in parts and h not in CALLED and h not in READ_BY_PEOPLE
    }
    assert not strange, "an address nobody has listed"
    assert set(CALLED) <= set(found), "an address on the list is no longer called"
    assert not [h for h in found if EXISTING.search(h)]


def test_the_server_shares_no_network_database_or_volume() -> None:
    """The stack joins no network and mounts no volume that something else made. It brings its
    own database, which no other machine can reach, and only the parts that need the internet
    have a way out."""
    for kind in ["networks", "volumes"]:
        for name, made in STACK[kind].items():
            assert not (made or {}).get("external"), f"{kind}: {name} belongs to something else"
    for name in ["backend", "monitoring"]:
        assert STACK["networks"][name]["internal"] is True, name
    containers = STACK["services"]
    for name, container in containers.items():
        assert not container.get("extra_hosts") and not container.get("network_mode"), name
        assert not container.get("external_links"), name
    database = containers["postgres"]
    assert database["networks"] == ["backend"] and not database.get("ports")
    way_out = {n for n, c in containers.items() if {"egress", "public"} & set(c["networks"])}
    assert way_out == {"edge", "data", "alertmanager", "blackbox", "sign-in-relay"}
    # The relay to organizations' identity providers and to the one mail server for customers'
    # alerts lets nothing through until one is listed.
    assert containers["sign-in-relay"]["environment"] == {
        "AADHI_SIGN_IN_HOSTS": "${AADHI_SIGN_IN_HOSTS:-}",
        "AADHI_SMTP_HOST": "${AADHI_SMTP_HOST:-}",
    }
    folder = "${AADHI_SECRETS_DIR:-/etc/aadhi/secrets}/"
    assert all(s["file"].startswith(folder) for s in STACK["secrets"].values())


def make_secrets(etc: Path) -> dict[str, bytes]:
    """What a new server makes for itself, with the script a real one runs."""
    (etc / "secrets").mkdir(parents=True)
    # These come from the passport service's image on a server; its own tests make them.
    (etc / "secrets" / "passport_keys").write_text('{"not-a-secret": "stand-in"}\n')
    script = str(REPO / "platform/server/init-secrets.sh")
    root = [] if os.geteuid() == 0 else ["sudo", "-n"]
    assert not root or shutil.which("sudo"), "the script sets file owners and needs root"
    settings = [f"AADHI_ETC={etc}", f"PATH={os.environ['PATH']}"]
    done = subprocess.run([*root, "env", *settings, "bash", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    subprocess.run([*root, "chmod", "-R", "a+rX", str(etc)], check=True)
    made = {p.name: p.read_bytes() for p in (etc / "secrets").iterdir()}
    made["restore-test.agekey"] = (etc / "restore-test.agekey").read_bytes()
    del made["passport_keys"]
    return made


def test_a_server_makes_its_own_keys_and_uses_its_own_database(tmp_path: Path) -> None:
    """Two servers set up with the same script share not one key or password, so none is
    written in the repository or taken from elsewhere. Every service signs in, as itself, to
    the database of its own stack."""
    one, other = make_secrets(tmp_path / "one"), make_secrets(tmp_path / "other")
    assert set(one) == set(other) and len(one) > 2 * len(SERVICES)
    # The mailbox password is the owner's to type. The script makes none, only the word for that.
    assert one.pop("smtp_password") == other.pop("smtp_password") == b"not-set"
    shared = [name for name in one if one[name].strip() == other[name].strip()]
    assert not shared, f"the same on both servers: {shared}"
    for service in SERVICES:
        address = urlsplit(one[f"database_url_{service}"].decode().strip())
        assert (address.hostname, address.port) == ("postgres", 5432), service
        assert (address.username, address.path) == (f"svc_{service}", "/aadhi_quant"), service
