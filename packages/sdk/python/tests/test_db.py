"""The shared database helper: tenant on every transaction, migrations, idempotency."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_sdk import idempotency, testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.service import create_service
from fastapi import APIRouter
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-13.13", "V3-13.01"), pytest.mark.at("AT-01", "AT-09")]

MIGRATION = """
CREATE TABLE notes (tenant_id text NOT NULL, body text NOT NULL);
ALTER TABLE notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE notes FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON notes
  USING (tenant_id = shared.current_tenant_id()) WITH CHECK (tenant_id = shared.current_tenant_id());
"""


@pytest.fixture(scope="module")
def ledger(tmp_path_factory: pytest.TempPathFactory) -> tuple[testing.TestDatabase, Path]:
    database = testing.postgres().create_database()
    directory = tmp_path_factory.mktemp("migrations")
    (directory / "0001_notes.sql").write_text(MIGRATION)
    applied = asyncio.run(
        migrate(database.service_dsn("ledger"), service="ledger", directory=directory)
    )
    assert applied == ["0001_notes"]
    return database, directory


def run(database: testing.TestDatabase, work):  # type: ignore[no-untyped-def]
    async def go():  # type: ignore[no-untyped-def]
        db = Database(database.service_dsn("ledger"), service="ledger", max_size=4)
        try:
            return await work(db)
        finally:
            await db.close()

    return asyncio.run(go())


def test_a_transaction_sees_only_its_own_tenant(ledger) -> None:  # type: ignore[no-untyped-def]
    database, _ = ledger
    a, b = new_id("tenant"), new_id("tenant")

    async def work(db: Database) -> None:
        async with db.tenant(a) as conn:
            await conn.execute("INSERT INTO notes VALUES (%s, 'from a')", [a])
        async with db.tenant(b) as conn:
            await conn.execute("INSERT INTO notes VALUES (%s, 'from b')", [b])
            rows = await (await conn.execute("SELECT body FROM notes")).fetchall()
            assert rows == [{"body": "from b"}], "no WHERE clause, and still only its own rows"
            hidden = await conn.execute("UPDATE notes SET body = 'taken' WHERE tenant_id = %s", [a])
            assert hidden.rowcount == 0
        async with db.no_tenant() as conn:
            assert await (await conn.execute("SELECT * FROM notes")).fetchall() == []
        # The tenant does not leak from one transaction to the next on a pooled connection.
        for _ in range(8):
            async with db.no_tenant() as conn:
                assert await (await conn.execute("SELECT * FROM notes")).fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with db.tenant(a) as conn:
                await conn.execute("INSERT INTO notes VALUES (%s, 'forged')", [b])
        with pytest.raises(ValueError):
            async with db.tenant("'; DROP TABLE notes; --"):
                pass
        with pytest.raises(RuntimeError):
            async with db.tenant(a) as conn:
                await conn.execute("INSERT INTO notes VALUES (%s, 'rolled back')", [a])
                raise RuntimeError("the change fails")
        async with db.tenant(a) as conn:
            rows = await (await conn.execute("SELECT body FROM notes")).fetchall()
            assert rows == [{"body": "from a"}]
        assert await db.ping()

    run(database, work)


def test_a_service_cannot_reach_another_services_schema(ledger) -> None:  # type: ignore[no-untyped-def]
    database, _ = ledger
    conn = psycopg.connect(database.service_dsn("risk"))
    with conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM ledger.notes")


def test_the_pool_refuses_a_role_that_bypasses_row_level_security(ledger) -> None:  # type: ignore[no-untyped-def]
    database, _ = ledger

    async def go() -> None:
        db = Database(database.admin_dsn, service="ledger")
        with pytest.raises(RuntimeError, match="own role"):
            await db.open()

    asyncio.run(go())


@pytest.mark.req("V3-05.09")
def test_an_unreachable_database_is_a_503_not_a_crash() -> None:
    async def go() -> None:
        db = Database("postgresql://svc_ledger@127.0.0.1:1/nothing", service="ledger", timeout_seconds=0.5)  # fmt: skip
        for _ in range(2):
            with pytest.raises(ApiError) as down:
                async with db.tenant(new_id("tenant")):
                    pass
            assert down.value.status == 503

    asyncio.run(go())


def test_migrations_run_once_in_order_and_history_is_never_rewritten(ledger) -> None:  # type: ignore[no-untyped-def]
    database, directory = ledger
    dsn = database.service_dsn("ledger")
    assert asyncio.run(migrate(dsn, service="ledger", directory=directory)) == []
    (directory / "0002_more.sql").write_text("ALTER TABLE notes ADD COLUMN extra text;")
    assert asyncio.run(migrate(dsn, service="ledger", directory=directory)) == ["0002_more"]
    (directory / "0003_broken.sql").write_text(
        "ALTER TABLE notes ADD COLUMN ok text; SELECT nope();"
    )
    with pytest.raises(psycopg.Error):
        asyncio.run(migrate(dsn, service="ledger", directory=directory))
    with psycopg.connect(dsn) as conn:
        columns = {row[0] for row in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'ledger' AND table_name = 'notes'"
        )}  # fmt: skip
    assert columns == {"tenant_id", "body", "extra"}, "a failed migration leaves nothing behind"
    (directory / "0003_broken.sql").unlink()
    (directory / "0002_more.sql").write_text("ALTER TABLE notes ADD COLUMN changed text;")
    with pytest.raises(RuntimeError, match="changed after it was applied"):
        asyncio.run(migrate(dsn, service="ledger", directory=directory))
    (directory / "0002_more.sql").write_text("ALTER TABLE notes ADD COLUMN extra text;")
    (directory / "bad name.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError):
        asyncio.run(migrate(dsn, service="ledger", directory=directory))
    (directory / "bad name.sql").unlink()


@pytest.mark.at("AT-05")
def test_the_same_key_replays_the_result_and_a_different_request_conflicts(ledger) -> None:  # type: ignore[no-untyped-def]
    database, _ = ledger
    a, b = new_id("tenant"), new_id("tenant")
    money = models.Money(amount="10.50", currency="INR")

    async def work(db: Database) -> None:
        async def attempt(tenant: str, request: object) -> tuple[bool, object]:
            async with db.tenant(tenant) as conn:
                replay = await idempotency.begin(
                    conn, tenant, "key-0000000000000001", "pay", request
                )
                if replay is not None:
                    return True, replay.body
                await conn.execute(
                    "INSERT INTO notes (tenant_id, body) VALUES (%s, 'paid')", [tenant]
                )
                await idempotency.complete(conn, tenant, "key-0000000000000001", 201, money)
                return False, None

        assert await attempt(a, money) == (False, None)
        assert await attempt(a, money) == (True, {"amount": "10.50", "currency": "INR"})
        with pytest.raises(ApiError) as conflict:
            await attempt(a, models.Money(amount="10.51", currency="INR"))
        assert conflict.value.code is models.ErrorCode.IDEMPOTENCY_CONFLICT
        # The same key in another tenant is another request.
        assert await attempt(b, money) == (False, None)

        # Two at once: the work is done exactly once.
        async def racer(tenant: str) -> bool:
            async with db.tenant(tenant) as conn:
                replay = await idempotency.begin(conn, tenant, "key-0000000000000002", "pay", money)
                if replay is not None:
                    return True
                await asyncio.sleep(0.05)
                await conn.execute(
                    "INSERT INTO notes (tenant_id, body) VALUES (%s, 'raced')", [tenant]
                )
                await idempotency.complete(conn, tenant, "key-0000000000000002", 201, money)
                return False

        assert sorted(await asyncio.gather(racer(a), racer(a), racer(a))) == [False, True, True]
        async with db.tenant(a) as conn:
            done = await (
                await conn.execute("SELECT count(*) AS n FROM notes WHERE body = 'raced'")
            ).fetchone()
            assert done == {"n": 1}

        # Work that fails is not remembered, so the client may try again with the same key.
        with pytest.raises(RuntimeError):
            async with db.tenant(a) as conn:
                await idempotency.begin(conn, a, "key-0000000000000003", "pay", money)
                raise RuntimeError("failed half way")
        async with db.tenant(a) as conn:
            assert await idempotency.begin(conn, a, "key-0000000000000003", "pay", money) is None

    run(database, work)


@pytest.mark.req("V3-13.01")
def test_a_nul_character_from_a_caller_is_a_validation_error_and_not_a_server_error(
    ledger: tuple[testing.TestDatabase, Path],
) -> None:
    """In a path, a query and a JSON body. Another data error is still a server error."""
    db = Database(ledger[0].service_dsn("ledger"), service="ledger")
    router = APIRouter()

    async def query(sql: str, value: str) -> dict[str, bool]:
        async with db.tenant(new_id("tenant")) as conn:
            await conn.execute(sql, [value])
        return {"ok": True}

    @router.get("/v1/notes/{name}")
    async def by_name(name: str, q: str = "") -> dict[str, bool]:
        return await query("SELECT 1 FROM notes WHERE body = %s", name + q)

    @router.post("/v1/notes")
    async def store(body: dict[str, str]) -> dict[str, bool]:
        return await query("SELECT %s::text::jsonb", json.dumps(body))

    @router.get("/v1/number/{value}")
    async def number(value: str) -> dict[str, bool]:
        return await query("SELECT %s::text::integer", value)

    with TestClient(create_service("ledger", routers=[router], configure_logging=False)) as client:
        assert client.get("/v1/notes/plain").status_code == 200
        key = {"Idempotency-Key": "nul-character-test-1"}
        for answer in (
            client.get("/v1/notes/a%00b"),
            client.get("/v1/notes/a", params={"q": "b\x00"}),
            client.post("/v1/notes", json={"text": "a\x00b"}, headers=key),
        ):
            assert answer.status_code == 422, answer.text
            assert models.Problem.model_validate(answer.json()).code.value == "VALIDATION_FAILED"
        ours = client.get("/v1/number/abc")
        assert ours.status_code == 500 and "integer" not in ours.text
