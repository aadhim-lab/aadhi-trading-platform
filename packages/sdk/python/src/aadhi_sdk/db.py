"""Database access with the tenant set on every transaction (ADR 0005).

Each service connects with its own role to its own schema. Every tenant table has row-level
security comparing ``tenant_id`` with the transaction setting ``app.tenant_id``; this module
is the one place that sets it, from the verified principal:

    db = Database(dsn, service="ledger")
    async with db.tenant(principal.tenant_id) as conn:
        rows = await (await conn.execute("SELECT * FROM entries")).fetchall()

A transaction opened with ``db.no_tenant()`` sees no tenant rows at all. The pool refuses to
start as a superuser or as a role that bypasses row-level security, so a wrong connection
string cannot quietly turn isolation off.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from aadhi_sdk.config import secret
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN

__all__ = ["Connection", "Database", "database_from_env", "migrate", "migrations_directory"]

Connection = psycopg.AsyncConnection[DictRow]

_SERVICE = re.compile(r"^[a-z]{2,20}$")
_MIGRATION_FILE = re.compile(r"^[0-9]{4}_[a-z0-9_]+\.sql$")

# Tables every service schema gets: the migration ledger and the idempotency store.
_BASELINE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     text PRIMARY KEY,
  checksum    text NOT NULL,
  applied_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
  tenant_id        text NOT NULL,
  idempotency_key  text NOT NULL,
  operation        text NOT NULL,
  request_hash     text NOT NULL,
  response_status  integer,
  response_body    jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key)
);
ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON idempotency_keys;
CREATE POLICY tenant_isolation ON idempotency_keys
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
"""


class Database:
    """A connection pool for one service. Opens on first use."""

    def __init__(
        self,
        dsn: str,
        *,
        service: str,
        min_size: int = 1,
        max_size: int = 10,
        timeout_seconds: float = 5.0,
    ) -> None:
        if not _SERVICE.match(service):
            raise ValueError("service must be the service's folder name")
        self.service = service
        self.transaction_settings: Callable[[], Mapping[str, str]] | None = None
        """Settings that every transaction of a tenant starts with, asked for each time. They
        end with the transaction. The tenant itself cannot be set this way."""
        self._dsn = dsn
        self._pool: AsyncConnectionPool[Connection] = AsyncConnectionPool(
            dsn,
            connection_class=psycopg.AsyncConnection,
            kwargs={"row_factory": dict_row},
            min_size=min_size,
            max_size=max_size,
            timeout=timeout_seconds,
            open=False,
        )
        self._opened = False
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        async with self._lock:
            if self._opened:
                return
            try:
                await self._pool.open(wait=True, timeout=self._pool.timeout)
                async with self._pool.connection() as conn:
                    row = await (
                        await conn.execute(
                            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
                        )
                    ).fetchone()
            except (psycopg.Error, TimeoutError) as exc:
                await self._pool.close()
                self._pool = _fresh_pool(self._pool, self._dsn)
                raise ApiError.dependency_unavailable("The database") from exc
            if row is None or row["rolsuper"] or row["rolbypassrls"]:
                await self._pool.close()
                raise RuntimeError(
                    f"{self.service} must connect with its own role (svc_{self.service}), "
                    "not a superuser or a role that bypasses row-level security"
                )
            self._opened = True

    async def close(self) -> None:
        async with self._lock:
            if self._opened:
                await self._pool.close()
                self._opened = False

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[Connection]:
        if not self._opened:
            await self.open()
        try:
            async with self._pool.connection() as conn:
                yield conn
        except psycopg.OperationalError as exc:
            raise ApiError.dependency_unavailable("The database") from exc
        except TimeoutError as exc:
            raise ApiError.dependency_unavailable("The database") from exc

    @asynccontextmanager
    async def tenant(self, tenant_id: str) -> AsyncIterator[Connection]:
        """One transaction scoped to ``tenant_id``. Commits on exit, rolls back on error."""
        async with self._transaction() as conn:
            more = self.transaction_settings() if self.transaction_settings else {}
            await set_tenant(conn, tenant_id, more)
            yield conn

    @asynccontextmanager
    async def no_tenant(self) -> AsyncIterator[Connection]:
        """One transaction with no tenant. Row-level security shows it no tenant rows."""
        async with self._transaction() as conn:
            await conn.execute("SELECT set_config('app.tenant_id', '', true)")
            yield conn

    async def ping(self) -> bool:
        """Readiness check."""
        async with self._transaction() as conn:
            await conn.execute("SELECT 1")
        return True


def _fresh_pool(old: AsyncConnectionPool[Connection], dsn: str) -> AsyncConnectionPool[Connection]:
    return AsyncConnectionPool(
        dsn,
        connection_class=psycopg.AsyncConnection,
        kwargs={"row_factory": dict_row},
        min_size=old.min_size,
        max_size=old.max_size,
        timeout=old.timeout,
        open=False,
    )


async def set_tenant(
    conn: psycopg.AsyncConnection[Any], tenant_id: str, more: Mapping[str, str] | None = None
) -> None:
    """Scope the current transaction to ``tenant_id``. The value must be a real tenant ID.
    ``more`` are other settings for the same transaction, sent in the same round trip."""
    if not isinstance(tenant_id, str) or not ID_PATTERN.match(tenant_id):
        raise ValueError("tenant_id is not a valid identifier")
    if more and "app.tenant_id" in more:
        raise ValueError("the tenant comes from the caller, not from a setting")
    settings = {**(more or {}), "app.tenant_id": tenant_id}
    calls = ", ".join(["set_config(%s, %s, true)"] * len(settings))
    values = [part for item in settings.items() for part in item]
    await conn.execute(f"SELECT {calls}", values)


def database_from_env(service: str) -> Database | None:
    """Database configured from ``AADHI_DATABASE_URL`` (or the file named by
    ``AADHI_DATABASE_URL_FILE``); None when it is not set."""
    dsn = secret("AADHI_DATABASE_URL")
    return Database(dsn, service=service) if dsn else None


async def migrate(dsn: str, *, service: str, directory: Path) -> list[str]:
    """Apply the service's migrations in order and return the versions applied now.

    Files are ``NNNN_name.sql`` in ``services/<service>/migrations``. Each runs in its own
    transaction and is recorded with a checksum; changing a file that was already applied is
    an error, because history is never rewritten. Run it with the service's own role, so the
    service owns its tables.
    """
    if not _SERVICE.match(service):
        raise ValueError("service must be the service's folder name")
    files = sorted(p for p in directory.glob("*.sql"))
    for file in files:
        if not _MIGRATION_FILE.match(file.name):
            raise ValueError(f"{file.name}: migrations are named NNNN_name.sql")
    applied_now: list[str] = []
    async with await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
        await conn.execute(f"SET search_path = {service}, shared")
        await conn.execute("SELECT pg_advisory_lock(hashtext(%s))", [f"migrate:{service}"])
        await conn.execute(_BASELINE)
        await conn.commit()
        rows = await (
            await conn.execute("SELECT version, checksum FROM schema_migrations")
        ).fetchall()
        done = {row["version"]: row["checksum"] for row in rows}
        for file in files:
            sql = file.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            version = file.stem
            if version in done:
                if done[version] != checksum:
                    raise RuntimeError(
                        f"{service}: migration {file.name} changed after it was applied; "
                        "add a new migration instead"
                    )
                continue
            async with conn.transaction():
                await conn.execute(sql.encode("utf-8"))
                await conn.execute(
                    "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                    [version, checksum],
                )
            applied_now.append(version)
        await conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", [f"migrate:{service}"])
        await conn.commit()
    return applied_now


def migrations_directory(service: str) -> Path | None:
    """Where the service's migrations are: ``AADHI_MIGRATIONS_DIR`` in a container, else
    ``services/<service>/migrations`` in the repository."""
    configured = os.environ.get("AADHI_MIGRATIONS_DIR", "").strip()
    if configured:
        return Path(configured)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "services" / service / "migrations"
        if candidate.is_dir():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    """``python -m aadhi_sdk.db migrate <service>``: what a deployment runs before it starts
    a service. Exits non-zero on any problem, so the service does not start on a half-made
    schema."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "migrate" or not _SERVICE.match(args[1]):
        sys.stderr.write("usage: python -m aadhi_sdk.db migrate <service>\n")
        return 2
    service = args[1]
    dsn = secret("AADHI_DATABASE_URL")
    if not dsn:
        sys.stderr.write("AADHI_DATABASE_URL is not set\n")
        return 2
    directory = migrations_directory(service)
    if directory is None or not directory.is_dir():
        sys.stderr.write(f"no migrations folder for {service}\n")
        return 2
    applied = asyncio.run(migrate(dsn, service=service, directory=directory))
    sys.stdout.write(f"{service}: applied {', '.join(applied) or 'nothing new'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
