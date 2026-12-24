"""Removing a tester: nothing of them is left in any service, and nobody else loses a row.

The job "Every image starts" runs remove-person.sh itself on a whole stack.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from aadhi_sdk import db, testing

from .conftest import PLATFORM, REPO, tool

pytestmark = [pytest.mark.req("V3-15.02", "V3-06.01"), pytest.mark.at("AT-09")]

SQL = PLATFORM / "server" / "remove-person.sql"


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    tool("psql")
    made = testing.postgres().create_database()
    for folder in sorted((REPO / "services").glob("*/migrations")):
        service = folder.parent.name
        asyncio.run(db.migrate(made.service_dsn(service), service=service, directory=folder))
    return made


@pytest.fixture
def admin(database: testing.TestDatabase) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        yield conn


def person(conn: psycopg.Connection[Any], name: str, kind: str = "INDIVIDUAL") -> tuple[str, str]:
    """A person with a workspace, and rows in services that refuse to change them."""
    tenant, user = f"ten_{name}", f"usr_{name}"
    for statement, values in (
        ("INSERT INTO control.tenants (tenant_id, name, kind) VALUES (%s, 'W', %s)", [tenant, kind]),
        ("INSERT INTO control.users (user_id, email, display_name, password_hash) VALUES (%s, %s, 'P', 'x')", [user, f"{name}@example.com"]),
        ("INSERT INTO control.memberships (tenant_id, user_id, roles) VALUES (%s, %s, '{RETAIL_TRADER}')", [tenant, user]),
        ("INSERT INTO control.mfa_totp (user_id, secret_enc, status) VALUES (%s, 'x', 'ACTIVE')", [user]),
        ("INSERT INTO control.recovery_codes (user_id, code_hash) VALUES (%s, 'x')", [user]),
        ("INSERT INTO control.audit_events (tenant_id, seq, audit_id, action, occurred_at, record) VALUES (%s, 1, %s, 'member.joined', now(), '{}')", [tenant, f"aud_{name}"]),
        ("INSERT INTO control.accounts (account_id, tenant_id, name, kind, base_currency, mode, simulated, created_by) VALUES (%s, %s, 'A', 'PAPER', 'INR', 'PAPER', true, %s)", [f"acc_{name}", tenant, user]),
        ("INSERT INTO control.membership_accounts (tenant_id, user_id, account_id) VALUES (%s, %s, %s)", [tenant, user, f"acc_{name}"]),
    ):  # fmt: skip
        conn.execute(statement, values)  # type: ignore[arg-type]
    return tenant, user


def rows(conn: psycopg.Connection[Any], tenant: str, user: str) -> dict[str, int]:
    """How many rows each table of each service holds for this person."""
    tables = conn.execute(
        "SELECT table_schema, table_name FROM information_schema.columns "
        "WHERE column_name = 'tenant_id' AND table_schema NOT IN ('pg_catalog', 'information_schema')"
    ).fetchall()
    assert len({schema for schema, _ in tables}) >= 10, "every service is looked at"
    found = {
        f"{schema}.{table}": conn.execute(
            f'SELECT count(*) FROM "{schema}"."{table}" WHERE tenant_id = %s',  # type: ignore[arg-type]
            [tenant],
        ).fetchone()[0]  # type: ignore[index]
        for schema, table in tables
    }
    for table in ("users", "mfa_totp", "recovery_codes"):
        found[f"control.{table}"] = conn.execute(
            f"SELECT count(*) FROM control.{table} WHERE user_id = %s",  # type: ignore[arg-type]
            [user],
        ).fetchone()[0]  # type: ignore[index]
    return {table: count for table, count in found.items() if count}


def remove(
    database: testing.TestDatabase, tenant: str, user: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["psql", "-v", "ON_ERROR_STOP=1", "-qAt", "-d", database.admin_dsn, "-v", f"tenant={tenant}", "-v", f"person_id={user}"],
        input=SQL.read_text(), capture_output=True, text=True, check=False,
    )  # fmt: skip


def test_a_person_is_gone_from_every_service_and_the_others_stay(
    database: testing.TestDatabase, admin: psycopg.Connection[Any]
) -> None:
    leaving, staying = person(admin, "leaving"), person(admin, "staying")
    before = rows(admin, *staying)
    assert rows(admin, *leaving) == before and len(before) == 8
    done = remove(database, *leaving)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(sum(before.values()) - 2), "only a number is printed"
    assert rows(admin, *leaving) == {}
    assert rows(admin, *staying) == before
    # A second run finds nothing, and the records of everybody else are protected as before.
    again = remove(database, *leaving)
    assert (again.returncode, again.stdout.strip()) == (0, "0")
    with pytest.raises(psycopg.errors.RestrictViolation):
        admin.execute("DELETE FROM control.audit_events WHERE tenant_id = %s", [staying[0]])


def test_an_organization_is_never_removed_this_way(
    database: testing.TestDatabase, admin: psycopg.Connection[Any]
) -> None:
    team = person(admin, "team", kind="ORGANIZATION")
    before = rows(admin, *team)
    done = remove(database, *team)
    assert done.returncode != 0 and "not a personal workspace" in done.stderr
    assert rows(admin, *team) == before
