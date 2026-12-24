"""Removing a tester: nothing of them is left in any service, and nobody else loses a row.

The job "Every image starts" runs remove-person.sh itself on a whole stack.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_sdk import db, testing

from .conftest import PLATFORM, REPO, tool

pytestmark = [pytest.mark.req("V3-15.02", "V3-06.01"), pytest.mark.at("AT-09")]

SQL = PLATFORM / "server" / "remove-person.sql"
Script = Callable[..., subprocess.CompletedProcess[str]]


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


def remove(database: testing.TestDatabase, tenant: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["psql", "-v", "ON_ERROR_STOP=1", "-qAt", "-d", database.admin_dsn, "-v", f"tenant={tenant}"],
        input=SQL.read_text(), capture_output=True, text=True, check=False,
    )  # fmt: skip


def test_a_person_is_gone_from_every_service_and_the_others_stay(
    database: testing.TestDatabase, admin: psycopg.Connection[Any]
) -> None:
    leaving, staying = person(admin, "leaving"), person(admin, "staying")
    before = rows(admin, *staying)
    assert rows(admin, *leaving) == before and len(before) == 8
    done = remove(database, leaving[0])
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(sum(before.values()) - 2), "only a number is printed"
    assert rows(admin, *leaving) == {}
    assert rows(admin, *staying) == before
    # A second run finds nothing, and the records of everybody else are protected as before.
    again = remove(database, leaving[0])
    assert (again.returncode, again.stdout.strip()) == (0, "0")
    with pytest.raises(psycopg.errors.RestrictViolation):
        admin.execute("DELETE FROM control.audit_events WHERE tenant_id = %s", [staying[0]])


def test_an_organization_is_never_removed_this_way(
    database: testing.TestDatabase, admin: psycopg.Connection[Any]
) -> None:
    team = person(admin, "team", kind="ORGANIZATION")
    before = rows(admin, *team)
    done = remove(database, team[0])
    assert done.returncode != 0 and "not a personal workspace" in done.stderr
    assert rows(admin, *team) == before


@pytest.fixture
def script(database: testing.TestDatabase, tmp_path: Path) -> Script:
    """remove-person.sh itself, with the test's database in place of the server's container."""
    etc, state, tools = (tmp_path / name for name in ("etc", "state", "bin"))
    for folder in (etc / "secrets", state, tools):
        folder.mkdir(parents=True)
    (etc / "server.env").write_text("AADHI_REGISTRY=x\nAADHI_ACME_EMAIL=x\n")
    (state / "releases.log").write_text("2026-12-24T00:00:00Z abc deploy\n")
    docker = tools / "docker"
    docker.write_text(
        '#!/bin/bash\nwhile [ "$1" != psql ]; do shift; done; shift\n'
        'args=(); while [ $# -gt 0 ]; do case "$1" in -U|-d) shift 2 ;; *) args+=("$1"); shift ;; esac; done\n'
        'exec psql -d "$TEST_DSN" "${args[@]}"\n'
    )
    docker.chmod(0o755)
    (tools / "backup.sh").write_text("echo backed up\n")
    if os.geteuid() != 0:  # the script insists on root; nothing here needs it
        (tools / "id").write_text("#!/bin/sh\necho 0\n")
        (tools / "id").chmod(0o755)

    def run(
        *arguments: str, typed: str = "", dsn: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "TEST_DSN": dsn or database.admin_dsn,
            "AADHI_ETC": str(etc), "AADHI_STATE": str(state), "AADHI_REPO": str(REPO),
            "AADHI_REMOVE_WAIT": "0", "AADHI_BACKUP": str(tools / "backup.sh"),
        }  # fmt: skip
        return subprocess.run(
            ["bash", str(SQL.with_suffix(".sh")), *arguments],
            input=typed, env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip

    return run


def test_the_command_asks_again_and_removes_and_can_repeat_it(
    script: Script, admin: psycopg.Connection[Any], tmp_path: Path
) -> None:
    gone = person(admin, "gone")
    before = rows(admin, *gone)
    assert script("gone@example.com", typed="no\n").returncode == 1
    assert rows(admin, *gone) == before
    done = script("gone@example.com", typed="gone@example.com\n")
    assert done.returncode == 0, done.stderr
    assert "gone@example.com is removed" in done.stdout and "backed up" in done.stdout
    assert rows(admin, *gone) == {}
    listed = (tmp_path / "etc" / "secrets" / "removed-people").read_text()
    assert gone[0] in listed and "example.com" not in listed
    # An older backup brings the person back; the list takes them out again.
    person(admin, "gone")
    assert script("--again").returncode == 0
    assert rows(admin, *gone) == {}


def test_a_removal_that_fails_is_never_called_done(
    script: Script, admin: psycopg.Connection[Any]
) -> None:
    stuck = person(admin, "stuck")
    before = rows(admin, *stuck)
    admin.execute(
        "CREATE FUNCTION public.stop() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'broken'; END $$"
    )
    admin.execute(
        "CREATE TRIGGER stop BEFORE DELETE ON control.accounts EXECUTE FUNCTION public.stop()"
    )
    admin.execute("ALTER TABLE control.accounts ENABLE ALWAYS TRIGGER stop")
    try:
        done = script("stuck@example.com", typed="stuck@example.com\n")
    finally:
        admin.execute("DROP TRIGGER stop ON control.accounts")
    assert done.returncode != 0
    assert "NOT removed" in done.stderr and "is removed" not in done.stdout
    assert rows(admin, *stuck) == before
