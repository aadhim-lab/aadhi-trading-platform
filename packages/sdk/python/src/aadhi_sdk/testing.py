"""Test support shared by every service: a real PostgreSQL and real signed tokens.

Tenant isolation is enforced by the database, so tests that prove it need a real PostgreSQL,
not a stand-in. ``postgres()`` starts one throwaway server per test run from the PostgreSQL
binaries on the machine, applies ``platform/postgres/init`` (schemas, one role per service,
row-level security helper) and hands out a fresh database per call:

    @pytest.fixture(scope="session")
    def database_urls() -> TestDatabase:
        return testing.postgres().create_database()

    dsn = database_urls.service_dsn("ledger")      # connects as svc_ledger

``TokenFactory`` signs access tokens with a throwaway key, so a service is tested against
the same verifier it runs with in production.

Nothing here is used outside tests.
"""

from __future__ import annotations

import atexit
import os
import pwd
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from aadhi_contracts import models
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aadhi_sdk import tokens
from aadhi_sdk.ids import new_id

__all__ = ["TestDatabase", "TestPostgres", "TokenFactory", "postgres"]

_REPO = Path(__file__).resolve().parents[5]
_INIT_DIR = _REPO / "platform" / "postgres" / "init"
_EXTENSION = re.compile(r"^\s*CREATE EXTENSION[^;]*timescaledb[^;]*;\s*$", re.I | re.M)


def _binary_dir() -> Path:
    override = os.environ.get("AADHI_TEST_PG_BIN")
    candidates = [Path(override)] if override else []
    found = shutil.which("initdb")
    if found:
        candidates.append(Path(found).parent)
    candidates += sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
    candidates += [Path("/opt/homebrew/opt/postgresql@16/bin"), Path("/usr/local/pgsql/bin")]
    for candidate in candidates:
        if (candidate / "initdb").exists() and (candidate / "pg_ctl").exists():
            return candidate
    raise RuntimeError(
        "PostgreSQL binaries (initdb, pg_ctl) were not found. Database tests need a local "
        "PostgreSQL 16: install it (for example `apt-get install postgresql`) or set "
        "AADHI_TEST_PG_BIN to its bin directory."
    )


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(frozen=True, slots=True)
class TestDatabase:
    """One fresh database with every service schema and role."""

    __test__ = False
    host: str
    port: int
    name: str
    admin_user: str

    @property
    def admin_dsn(self) -> str:
        return f"postgresql://{self.admin_user}@{self.host}:{self.port}/{self.name}"

    def service_dsn(self, service: str) -> str:
        """Connection string for the service's own role (no superuser, no RLS bypass)."""
        return f"postgresql://svc_{service}@{self.host}:{self.port}/{self.name}"


class TestPostgres:
    """A throwaway PostgreSQL server for one test run. Listens on 127.0.0.1 only."""

    __test__ = False

    def __init__(self) -> None:
        self._bin = _binary_dir()
        self._root = Path(tempfile.mkdtemp(prefix="aadhi-test-pg-"))
        self._data = self._root / "data"
        self.host = "127.0.0.1"
        self.port = _free_port()
        # PostgreSQL refuses to run as root; inside a root container run it as "postgres".
        self._run_as: str | None = None
        if os.geteuid() == 0:
            self._run_as = "postgres"
            account = pwd.getpwnam(self._run_as)
            os.chown(self._root, account.pw_uid, account.pw_gid)
        self.admin_user = self._run_as or pwd.getpwuid(os.geteuid()).pw_name
        self._started = False

    def _run(self, *args: str) -> None:
        command = [str(self._bin / args[0]), *args[1:]]
        if self._run_as:
            command = ["runuser", "-u", self._run_as, "--", *command]
        result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
        if result.returncode != 0:
            raise RuntimeError(f"{args[0]} failed:\n{result.stdout}\n{result.stderr}")

    def start(self) -> TestPostgres:
        if self._started:
            return self
        self._run("initdb", "-D", str(self._data), "--auth=trust", "-E", "UTF8", "--locale=C")
        options = (
            f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' "
            "-c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=100"
        )
        self._run(
            "pg_ctl", "-D", str(self._data), "-l", str(self._root / "server.log"),
            "-o", options, "-w", "start",
        )  # fmt: skip
        self._started = True
        atexit.register(self.stop)
        return self

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        try:
            self._run("pg_ctl", "-D", str(self._data), "-m", "immediate", "-w", "stop")
        finally:
            shutil.rmtree(self._root, ignore_errors=True)

    def create_database(self) -> TestDatabase:
        """A new empty database with the platform's schemas, roles and helpers applied."""
        self.start()
        name = f"aadhi_test_{secrets.token_hex(6)}"
        server = f"postgresql://{self.admin_user}@{self.host}:{self.port}/postgres"
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
            has_timescale = conn.execute(
                "SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'"
            ).fetchone()
        database = TestDatabase(self.host, self.port, name, self.admin_user)
        with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
            for file in sorted(_INIT_DIR.glob("*.sql")):
                sql = file.read_text(encoding="utf-8")
                if not has_timescale:
                    # Time-series tables are not part of these tests; everything else is.
                    sql = _EXTENSION.sub("", sql)
                conn.execute(sql.encode("utf-8"))
        return database


_shared: TestPostgres | None = None


def postgres() -> TestPostgres:
    """The one throwaway server of this test run (started on first use)."""
    global _shared
    if _shared is None:
        _shared = TestPostgres().start()
    return _shared


class TokenFactory:
    """Signs access tokens for tests with a throwaway key."""

    __test__ = False

    def __init__(self, issuer: str = tokens.DEFAULT_ISSUER) -> None:
        self.issuer = issuer
        self.private_key = Ed25519PrivateKey.generate()

    def verifier(self) -> tokens.JwtTokenVerifier:
        keys = tokens.StaticKeySource([self.private_key.public_key()])
        return tokens.JwtTokenVerifier(keys, issuer=self.issuer)

    def claims(
        self,
        *,
        tenant_id: str,
        roles: list[models.Role] | None = None,
        subject: str | None = None,
        account_ids: list[str] | None = None,
        scopes: list[str] | None = None,
        mfa: bool = True,
        mode_ceiling: models.ExecutionMode = models.ExecutionMode.PAPER,
        actor_type: str = "USER",
        lifetime_seconds: int = 300,
        **overrides: Any,
    ) -> dict[str, Any]:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": subject or new_id("user"),
            "aud": tokens.API_AUDIENCE,
            "iat": now,
            "exp": now + lifetime_seconds,
            "jti": secrets.token_hex(8),
            "tenant_id": tenant_id,
            "roles": [role.value for role in roles or []],
            "scopes": scopes or [],
            "account_ids": account_ids or [],
            "mfa": mfa,
            "mode_ceiling": mode_ceiling.value,
            "actor_type": actor_type,
        }
        claims.update(overrides)
        return claims

    def token(self, **kwargs: Any) -> str:
        """A signed bearer token; arguments as for ``claims``."""
        return tokens.sign_token(self.private_key, self.claims(**kwargs))
