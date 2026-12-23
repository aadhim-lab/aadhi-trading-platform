"""Fixtures for the ingress tests.

Every behaviour test runs twice: on the in-memory store and on a real PostgreSQL with the
service's migrations and row-level security. The database is ``AADHI_TEST_DATABASE_URL``
(a superuser URL to an empty database) when set; otherwise a throwaway server is started
from the PostgreSQL binaries on this machine. If neither exists the tests fail: tenant
isolation is not something to skip.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress.main import create_app
from aadhi_ingress.pg import PostgresStore, migrate
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.store import MemoryStore
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[3]
TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
ACCOUNT_A1, ACCOUNT_A2, ACCOUNT_B1 = new_id("account"), new_id("account"), new_id("account")
USERS = {
    "alice": (TENANT_A, [ACCOUNT_A1, ACCOUNT_A2]),
    "alice-colleague": (TENANT_A, [ACCOUNT_A2]),
    "bob": (TENANT_B, [ACCOUNT_B1]),
}
SUBJECTS = {name: new_id("user") for name in USERS}


class FakeVerifier:
    """Stands in for the control service's verifier (WP-02). The token text is the user."""

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in USERS:
            raise ApiError.unauthenticated("Token is not valid.")
        tenant, accounts = USERS[token]
        now = int(time.time())
        return models.AccessTokenClaims(
            iss="control", sub=SUBJECTS[token], aud="aadhi", exp=now + 300, iat=now, jti="j",
            tenant_id=tenant, roles=[models.Role.RETAIL_TRADER], account_ids=accounts, mfa=True,
            mode_ceiling=models.ExecutionMode.PAPER, actor_type="USER",
        )  # fmt: skip


def _bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidates = sorted(Path("/usr/lib/postgresql").glob(f"*/bin/{name}"), reverse=True)
    return str(candidates[0]) if candidates else None


def _as_postgres(command: list[str]) -> list[str]:
    """PostgreSQL refuses to run as root; in a root container, run it as ``postgres``."""
    return ["runuser", "-u", "postgres", "--", *command] if os.geteuid() == 0 else command


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A superuser URL to an empty database with the platform's schemas and roles."""
    external = os.environ.get("AADHI_TEST_DATABASE_URL")
    folder: str | None = None
    pg_ctl = _bin("pg_ctl")
    if external:
        admin = external
    else:
        initdb = _bin("initdb")
        assert initdb and pg_ctl, (
            "PostgreSQL is needed for the ingress tests: install it or set AADHI_TEST_DATABASE_URL"
        )
        folder = tempfile.mkdtemp(prefix="aadhi-pg-")
        if os.geteuid() == 0:
            shutil.chown(folder, "postgres")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        run = {"check": True, "capture_output": True}
        subprocess.run(_as_postgres([initdb, "-D", folder, "-A", "trust", "-U", "postgres"]), **run)  # type: ignore[call-overload]
        options = f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={folder} -c fsync=off"
        # The server keeps the pipes it is started with, so its output goes to a file.
        subprocess.run(
            _as_postgres([pg_ctl, "-D", folder, "-l", f"{folder}/server.log", "-o", options, "-w", "start"]),
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        admin = f"postgresql://postgres@127.0.0.1:{port}/postgres"
    try:
        script = (REPO / "platform/postgres/init/001_schemas_and_roles.sql").read_text("utf-8")
        # The time-series extension is not needed by this service and may not be installed.
        script = script.replace("CREATE EXTENSION IF NOT EXISTS timescaledb;", "")
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(script.encode())
        yield admin
    finally:
        if folder is not None and pg_ctl:
            subprocess.run(
                _as_postgres([pg_ctl, "-D", folder, "-m", "immediate", "stop"]),
                check=False,
                capture_output=True,
            )
            shutil.rmtree(folder, ignore_errors=True)


def _service_url(admin: str) -> str:
    """The same server, connected as the ingress service's own unprivileged role."""
    parsed = psycopg.conninfo.conninfo_to_dict(admin)
    return psycopg.conninfo.make_conninfo(**(parsed | {"user": "svc_ingress", "password": None}))


@pytest.fixture(scope="session")
def service_database_url(database_url: str) -> str:
    url = _service_url(database_url)
    asyncio.run(migrate(url))
    return url


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest) -> Iterator[dict[str, Any]]:
    """An ingress app on the chosen store, resolving instruments through a real data app."""
    verifier = FakeVerifier()
    data_app = create_data_app(token_verifier=verifier)
    resolver = DataServiceResolver(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=data_app), base_url="http://data")
    )
    store: Any
    if request.param == "postgres":
        url = request.getfixturevalue("service_database_url")
        admin = request.getfixturevalue("database_url")
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(
                "TRUNCATE ingress.outbox, ingress.event_sequences, ingress.idempotency_keys, "
                "ingress.trades, ingress.import_rows, ingress.imports"
            )
        store = PostgresStore(url)
    else:
        store = MemoryStore()
    app = create_app(token_verifier=verifier, store=store, resolver=resolver)
    with TestClient(app) as client:

        def trades(tenant: str, account: str) -> list[models.ImportedTrade]:
            async def read() -> list[models.ImportedTrade]:
                async with store.transaction(tenant) as tx:
                    return await tx.list_trades(account)  # type: ignore[no-any-return]

            return client.portal.call(read)  # type: ignore[union-attr,no-any-return]

        def events(tenant: str) -> list[models.EventEnvelope]:
            async def read() -> list[models.EventEnvelope]:
                async with store.transaction(tenant) as tx:
                    return await tx.list_events()  # type: ignore[no-any-return]

            return client.portal.call(read)  # type: ignore[union-attr,no-any-return]

        yield {
            "client": client, "store": store, "kind": request.param, "data_app": data_app,
            "trades": trades, "events": events,
        }  # fmt: skip
