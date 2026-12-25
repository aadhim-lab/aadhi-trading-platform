"""What every VORO candidate store must do, proved on memory and on a real PostgreSQL."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_research import cli
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import CandidateStore, IdempotencyMismatch, InMemoryCandidateStore
from aadhi_sdk import testing
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.req("V3-09.23", "V3-27.01"), pytest.mark.at("AT-13")]


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    dsn = db.service_dsn("research")
    asyncio.run(migrate(dsn, service="research", directory=cli.migrations_directory()))
    # Applying it again changes nothing.
    assert asyncio.run(migrate(dsn, service="research", directory=cli.migrations_directory())) == []
    return db


@pytest.fixture(params=["memory", "postgres"])
async def store(
    request: pytest.FixtureRequest, database: testing.TestDatabase
) -> AsyncIterator[CandidateStore]:
    if request.param == "memory":
        yield InMemoryCandidateStore()
        return
    pg = PostgresCandidateStore(Database(database.service_dsn("research"), service="research"))
    yield pg
    await pg.close()


def draft(account: str | None = None, code: str = "PROPOSED") -> dict[str, Any]:
    candidate = {
        "candidate_id": new_id("candidate"),
        "decision_id": new_id("decision"),
        "account_scope": account or new_id("account"),
        "decision_code": code,
        "net_edge": {"amount": "80.25", "currency": "INR"},
    }
    return {"evaluated_at": "2026-12-23T09:30:00Z", "candidate": candidate, "final": candidate, "record": None}  # fmt: skip


def envelopes(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"event_id": new_id("event"), "event_type": "opportunity.candidate/v1", "sequence": n,
         "payload": record["candidate"]}
        for n in range(2)
    ]  # fmt: skip


async def finish(
    store: CandidateStore, tenant: str, key: str, made: dict[str, Any]
) -> dict[str, Any]:
    kept = await store.begin(tenant, key, "hash", made)
    record = {"candidate": kept["final"], "simulated": True}
    await store.complete(tenant, key, record, envelopes(record))
    return record


async def test_a_retry_continues_the_first_draft(store: CandidateStore) -> None:
    tenant = new_id("tenant")
    first, second = draft(), draft()
    assert await store.begin(tenant, "voro-key-0001", "hash", first) == first
    # A retry evaluates again, but the decision already started is the one that continues.
    assert await store.begin(tenant, "voro-key-0001", "hash", second) == first
    with pytest.raises(IdempotencyMismatch):
        await store.begin(tenant, "voro-key-0001", "another", second)

    racing = await asyncio.gather(
        *(store.begin(tenant, "voro-key-0002", "hash", draft()) for _ in range(10))
    )
    assert all(result == racing[0] for result in racing)


async def test_finished_evidence_is_kept_with_its_events(store: CandidateStore) -> None:
    tenant = new_id("tenant")
    record = await finish(store, tenant, "voro-key-0001", draft())
    candidate_id = record["candidate"]["candidate_id"]
    assert await store.get(tenant, candidate_id) == record
    again = await store.begin(tenant, "voro-key-0001", "hash", draft())
    assert again["record"] == record, "a repeat of a finished request gets its evidence"
    events = await store.outbox(tenant)
    assert [e["sequence"] for e in events] == [0, 1]
    assert all(e["payload"] == record["candidate"] for e in events)


async def test_one_tenant_sees_nothing_of_another(store: CandidateStore) -> None:
    owner, stranger = new_id("tenant"), new_id("tenant")
    record = await finish(store, owner, "voro-key-0001", draft())
    candidate_id = record["candidate"]["candidate_id"]
    assert await store.get(stranger, candidate_id) is None
    assert await store.outbox(stranger) == []
    items, _ = await store.page(
        stranger, account_ids=None, decision_code=None, cursor=None, limit=10
    )
    assert items == []
    # The same key in another tenant is another request.
    theirs = draft()
    assert await store.begin(stranger, "voro-key-0001", "hash", theirs) == theirs


async def test_listing_is_newest_first_filtered_and_paged(store: CandidateStore) -> None:
    tenant, mine, yours = new_id("tenant"), new_id("account"), new_id("account")
    made = []
    for n in range(7):
        account = mine if n % 2 == 0 else yours
        code = "NO_TRADE" if n == 4 else "PROPOSED"
        made.append(await finish(store, tenant, f"voro-key-{n:04d}", draft(account, code)))
    newest_first = sorted((r["candidate"]["candidate_id"] for r in made), reverse=True)

    seen: list[str] = []
    cursor: str | None = None
    while True:
        items, cursor = await store.page(
            tenant, account_ids=None, decision_code=None, cursor=cursor, limit=3
        )
        seen += [r["candidate"]["candidate_id"] for r in items]
        if cursor is None:
            break
    assert seen == newest_first

    items, _ = await store.page(
        tenant, account_ids=frozenset({mine}), decision_code=None, cursor=None, limit=50
    )
    assert {r["candidate"]["account_scope"] for r in items} == {mine} and len(items) == 4
    items, _ = await store.page(
        tenant, account_ids=frozenset(), decision_code=None, cursor=None, limit=50
    )
    assert items == [], "no accounts means nothing, not everything"
    items, _ = await store.page(
        tenant, account_ids=None, decision_code="NO_TRADE", cursor=None, limit=50
    )
    assert [r["candidate"]["decision_code"] for r in items] == ["NO_TRADE"]
    with pytest.raises(ValueError, match="cursor"):
        await store.page(tenant, account_ids=None, decision_code=None, cursor="%%", limit=3)


async def test_the_database_itself_keeps_tenants_apart(database: testing.TestDatabase) -> None:
    pg = PostgresCandidateStore(Database(database.service_dsn("research"), service="research"))
    tenant = new_id("tenant")
    record = await finish(pg, tenant, "voro-key-0001", draft())
    await pg.close()
    with psycopg.connect(database.service_dsn("research")) as conn:
        # No tenant set: row-level security shows nothing, even to the table's owner.
        for table in ("voro_candidates", "voro_requests", "outbox"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [new_id("tenant")])
        with pytest.raises(psycopg.Error, match="row-level security"):
            conn.execute(
                "INSERT INTO voro_candidates (tenant_id, candidate_id, decision_id, "
                "account_scope, decision_code, record) VALUES (%s, 'c', 'd', 'a', 'x', '{}')",
                [tenant],
            )
    assert record["simulated"] is True


def test_outside_development_the_service_needs_its_database(
    monkeypatch: pytest.MonkeyPatch, database: testing.TestDatabase
) -> None:
    from aadhi_research import main
    from fastapi.testclient import TestClient

    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    monkeypatch.setenv("AADHI_ENV", "development")
    assert isinstance(main.store_from_env(), InMemoryCandidateStore)
    monkeypatch.setenv("AADHI_ENV", "production")
    assert main.store_from_env() is None
    with TestClient(main.create_app()) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 503 and ready.json()["checks"]["voro_store"] is False

    monkeypatch.setenv("AADHI_DATABASE_URL", database.service_dsn("research"))
    assert isinstance(main.store_from_env(), PostgresCandidateStore)
    with TestClient(main.create_app()) as client:
        assert client.get("/readyz").json()["checks"]["voro_store"] is True


@pytest.mark.req("V3-06.18", "V3-09.16")
async def test_the_first_request_for_a_signal_owns_it_and_a_repeat_gets_that_decision(
    store: CandidateStore,
) -> None:
    from aadhi_research.voro.ports import SIGNAL_OWNER

    tenant, other_tenant = new_id("tenant"), new_id("tenant")
    first = draft()
    assert await store.begin(tenant, "voro-key-0001", "h1", first, signal_key="sig-a") == first
    # The owner's own retry is an ordinary retry.
    assert await store.begin(tenant, "voro-key-0001", "h1", draft(), signal_key="sig-a") == first

    # Another request for the same signal is handed the owner's draft and keeps nothing.
    repeat = await store.begin(tenant, "voro-key-0002", "h2", draft(), signal_key="sig-a")
    assert repeat == {**first, SIGNAL_OWNER: "voro-key-0001"}
    # So its key is still free for a different signal.
    other = draft()
    assert await store.begin(tenant, "voro-key-0002", "h3", other, signal_key="sig-b") == other

    # Once the owner's decision is finished, a repeat gets the finished evidence.
    record = {"candidate": first["final"], "simulated": True}
    await store.complete(tenant, "voro-key-0001", record, envelopes(record))
    late = await store.begin(tenant, "voro-key-0003", "h4", draft(), signal_key="sig-a")
    assert late["record"] == record and late[SIGNAL_OWNER] == "voro-key-0001"

    # A signal is one tenant's. The same name elsewhere is a different signal.
    theirs = draft()
    assert (
        await store.begin(other_tenant, "voro-key-0001", "h1", theirs, signal_key="sig-a") == theirs
    )
    # Without a signal name nothing is compared.
    unnamed = draft()
    assert await store.begin(tenant, "voro-key-0004", "h5", unnamed) == unnamed


@pytest.mark.req("V3-06.18", "V3-09.16")
async def test_twenty_submissions_of_one_signal_at_once_make_one_decision(
    store: CandidateStore,
) -> None:
    tenant = new_id("tenant")
    results = await asyncio.gather(
        *(
            store.begin(tenant, f"voro-race-{n:04d}", f"h{n}", draft(), signal_key="sig-race")
            for n in range(20)
        )
    )
    decisions = {result["candidate"]["decision_id"] for result in results}
    assert len(decisions) == 1, "every submission was handed the same decision"
    owners = [result for result in results if "signal_owner" not in result]
    assert len(owners) == 1


@pytest.mark.req("V3-27.02")
async def test_counts_are_exact_when_many_inputs_arrive_and_finish_at_once(
    store: CandidateStore,
) -> None:
    tenant, other, today = new_id("tenant"), new_id("tenant"), date(2026, 12, 25)
    assert await store.counts(tenant) == ([], 0)
    await asyncio.gather(*(store.count(tenant, today, "RECEIVED") for _ in range(30)))
    await store.count(tenant, today, "REFUSED", "MARKET_DATA_UNAVAILABLE")
    await store.count(tenant, date(2026, 12, 26), "RECEIVED")
    made = draft()
    await store.begin(tenant, "voro-key-0001", "hash", made)
    record = {"candidate": made["final"], "simulated": True}
    # One decision finished by five requests at once is one admission.
    first = await asyncio.gather(
        *(
            store.complete(tenant, "voro-key-0001", record, envelopes(record), day=today)
            for _ in range(5)
        )
    )
    assert sorted(first) == [False] * 4 + [True]
    counts, stored = await store.counts(tenant)
    assert {(c.day, c.outcome, c.reason): c.inputs for c in counts} == {
        (today, "RECEIVED", ""): 30,
        (date(2026, 12, 26), "RECEIVED", ""): 1,
        (today, "REFUSED", "MARKET_DATA_UNAVAILABLE"): 1,
        (today, "ADMITTED", ""): 1,
    }
    assert stored == 1 and len(await store.outbox(tenant)) == 2
    assert await store.counts(other) == ([], 0)


@pytest.mark.req("V3-27.02")
def test_candidates_of_a_release_without_counts_are_counted_once(tmp_path: Path) -> None:
    """Candidates from before the counts, and one that the old release stores beside them
    while the new one is deployed, are added when the counts are read, however often and by
    how many at once."""
    db = testing.postgres().create_database()
    dsn = db.service_dsn("research")
    every = cli.migrations_directory()
    for file in every.glob("*.sql"):
        if file.name != "0010_voro_intake.sql":
            shutil.copy(file, tmp_path)
    asyncio.run(migrate(dsn, service="research", directory=tmp_path))

    async def check() -> None:
        store = PostgresCandidateStore(Database(dsn, service="research"))
        tenants = {new_id("tenant"): 2, new_id("tenant"): 1}

        async def old_release_stores(tenant: str) -> None:
            async with store.database.tenant(tenant) as conn:
                await conn.execute(
                    "INSERT INTO voro_candidates (tenant_id, candidate_id, decision_id, "
                    "account_scope, decision_code, record) VALUES (%s, %s, %s, 'a', 'NO_TRADE', '{}')",
                    [tenant, new_id("candidate"), new_id("decision")],
                )

        for tenant, candidates in tenants.items():
            for _ in range(candidates):
                await old_release_stores(tenant)
        await migrate(dsn, service="research", directory=every)
        for more in range(2):
            for tenant, candidates in tenants.items():
                for counts, stored in await asyncio.gather(
                    *(store.counts(tenant) for _ in range(5))
                ):
                    assert {c.outcome: c.inputs for c in counts} == {
                        "RECEIVED": candidates + more, "ADMITTED": candidates + more,
                    }  # fmt: skip
                    assert stored == candidates + more
                await old_release_stores(tenant)
        await store.close()

    asyncio.run(check())


def contents(*records: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {sha256_hex(record): record for record in records}


@pytest.mark.req("V3-06.18")
async def test_what_a_decision_was_based_on_is_kept_with_the_draft_that_counts(
    store: CandidateStore,
) -> None:
    tenant, other = new_id("tenant"), new_id("tenant")
    shared = {"trades": ["1.50", "₹", 'a"b']}
    first, second = {"seen": "1"}, {"seen": "2"}
    [a, b, both] = [next(iter(contents(record))) for record in (first, second, shared)]
    await store.begin(tenant, "voro-key-0001", "h", draft(), signal_key="s", frozen=contents(first, shared))  # fmt: skip
    # A retry and a repeat of the signal keep the first copy; theirs is not stored.
    await store.begin(tenant, "voro-key-0001", "h", draft(), signal_key="s", frozen=contents(second))  # fmt: skip
    await store.begin(tenant, "voro-key-0002", "h", draft(), signal_key="s", frozen=contents(second))  # fmt: skip
    assert await store.frozen(tenant, a) == first
    assert await store.frozen(tenant, both) == shared
    assert await store.frozen(tenant, b) is None
    # Another decision on the same trades, and ten at once.
    await asyncio.gather(
        *(
            store.begin(tenant, f"voro-many-{n:04d}", "h", draft(), frozen=contents(second, shared))
            for n in range(10)
        )
    )
    assert await store.frozen(tenant, b) == second and await store.frozen(tenant, both) == shared
    assert await store.frozen(other, a) is None


@pytest.mark.req("V3-06.18")
async def test_the_database_refuses_to_change_or_remove_what_was_frozen(
    database: testing.TestDatabase,
) -> None:
    """Also for the service that wrote it, which owns the table."""
    tenant = new_id("tenant")
    kept = contents({"seen": "1"})
    [name] = kept
    db = Database(database.service_dsn("research"), service="research")
    pg = PostgresCandidateStore(db)
    await pg.begin(tenant, "voro-key-0001", "h", draft(), frozen=kept)
    for statement in (
        "UPDATE voro_frozen SET content = '{}'",
        "DELETE FROM voro_frozen",
        "TRUNCATE voro_frozen",
    ):
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
            async with db.tenant(tenant) as conn:
                await conn.execute(statement)
    with pytest.raises(psycopg.errors.CheckViolation):
        async with db.tenant(tenant) as conn:
            await conn.execute(
                "INSERT INTO voro_frozen (tenant_id, content_hash, content) VALUES (%s, %s, '{}')",
                [tenant, "ab" * 32],
            )
    assert await pg.frozen(tenant, name) == {"seen": "1"}
    await pg.close()
