"""What every replay job store must do, proved on memory and on a real PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
from aadhi_replay import cli
from aadhi_replay.pgstore import PostgresReplayStore
from aadhi_replay.ports import IdempotencyMismatch, InMemoryReplayStore, ReplayStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.req("V3-28.09", "V3-27.13"), pytest.mark.at("AT-20")]


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    dsn = db.service_dsn("replay")
    asyncio.run(migrate(dsn, service="replay", directory=cli.migrations_directory()))
    assert asyncio.run(migrate(dsn, service="replay", directory=cli.migrations_directory())) == []
    return db


@pytest.fixture(params=["memory", "postgres"])
async def store(
    request: pytest.FixtureRequest, database: testing.TestDatabase
) -> AsyncIterator[ReplayStore]:
    if request.param == "memory":
        yield InMemoryReplayStore()
        return
    pg = PostgresReplayStore(Database(database.service_dsn("replay"), service="replay"))
    yield pg
    await pg.close()


def job() -> tuple[dict[str, Any], dict[str, Any]]:
    made = {
        "replay_id": new_id("replay"), "decision_id": new_id("decision"), "status": "MATCHED",
        "differences": [], "account_scope": new_id("account"), "simulated": True,
    }  # fmt: skip
    return made, {"event_id": new_id("event"), "event_type": "replay.completed/v1", "payload": made}


async def test_a_job_is_kept_with_its_event(store: ReplayStore) -> None:
    tenant = new_id("tenant")
    made, envelope = job()
    assert await store.find(tenant, "replay-key-0001", "hash") is None
    assert await store.save(tenant, "replay-key-0001", "hash", made, envelope) == made
    assert await store.find(tenant, "replay-key-0001", "hash") == made
    assert await store.get(tenant, made["replay_id"]) == made
    assert await store.outbox(tenant) == [envelope]
    with pytest.raises(IdempotencyMismatch):
        await store.find(tenant, "replay-key-0001", "another")


async def test_one_key_keeps_one_job(store: ReplayStore) -> None:
    tenant = new_id("tenant")
    attempts = [job() for _ in range(8)]
    kept = await asyncio.gather(
        *(store.save(tenant, "replay-key-0001", "hash", made, env) for made, env in attempts)
    )
    assert all(result == kept[0] for result in kept)
    assert len(await store.outbox(tenant)) == 1
    stored = [await store.get(tenant, made["replay_id"]) for made, _ in attempts]
    assert sum(found is not None for found in stored) == 1


async def test_one_tenant_sees_nothing_of_another(store: ReplayStore) -> None:
    owner, stranger = new_id("tenant"), new_id("tenant")
    made, envelope = job()
    await store.save(owner, "replay-key-0001", "hash", made, envelope)
    assert await store.get(stranger, made["replay_id"]) is None
    assert await store.find(stranger, "replay-key-0001", "hash") is None
    assert await store.outbox(stranger) == []


async def test_the_database_itself_keeps_tenants_apart(database: testing.TestDatabase) -> None:
    pg = PostgresReplayStore(Database(database.service_dsn("replay"), service="replay"))
    tenant = new_id("tenant")
    made, envelope = job()
    await pg.save(tenant, "replay-key-0001", "hash", made, envelope)
    await pg.close()
    with psycopg.connect(database.service_dsn("replay")) as conn:
        for table in ("replay_jobs", "outbox"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [new_id("tenant")])
        with pytest.raises(psycopg.Error, match="row-level security"):
            conn.execute(
                "INSERT INTO replay_jobs (tenant_id, replay_id, decision_id, idempotency_key, "
                "request_hash, job) VALUES (%s, 'r', 'd', 'k', 'h', '{}')",
                [tenant],
            )


def test_outside_development_the_service_needs_its_database(
    monkeypatch: pytest.MonkeyPatch, database: testing.TestDatabase
) -> None:
    from aadhi_replay import main
    from fastapi.testclient import TestClient

    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    monkeypatch.setenv("AADHI_ENV", "development")
    assert isinstance(main.store_from_env(), InMemoryReplayStore)
    monkeypatch.setenv("AADHI_ENV", "production")
    assert main.store_from_env() is None
    with TestClient(main.create_app()) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 503 and ready.json()["checks"]["store"] is False

    monkeypatch.setenv("AADHI_DATABASE_URL", database.service_dsn("replay"))
    assert isinstance(main.store_from_env(), PostgresReplayStore)
    with TestClient(main.create_app()) as client:
        assert client.get("/readyz").json()["checks"]["store"] is True
