"""The permanent store on a real PostgreSQL: what must hold when several writers, several
tenants, a restart or a database fault are involved. The service-level behaviour is proved
on this store too, by the ``world`` fixture in ``conftest.py``."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
from collections.abc import AsyncIterator, Sequence
from typing import Any

import psycopg
import pytest
from aadhi_passport.main import create_app
from aadhi_passport.pgstore import PostgresPassportStore
from aadhi_passport.store import (
    IdempotencyMismatch,
    InMemoryPassportStore,
    StoredExport,
    StoreUnavailable,
    UnavailableStore,
)
from aadhi_passport.verifier import verify_manifest
from aadhi_sdk import testing
from aadhi_sdk.db import Database
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [
    pytest.mark.req("V3-27.01", "V3-27.08", "V3-27.10", "V3-09.23"),
    pytest.mark.at("AT-19"),
]

NO_TRADE = {"decision_code": "NO_TRADE", "reason_codes": ["COST_EXCEEDS_EDGE"]}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def builder(decision_id: str, label: str = "e") -> Any:
    """Stands in for the signer: makes the next event of the chain it is given."""

    def build(chain: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        sequence = len(chain)
        event = {
            "decision_id": decision_id,
            "sequence": sequence,
            "event_type": "PROPOSED",
            "event_time": "2026-12-23T09:30:00Z",
            "knowledge_time": "2026-12-23T09:30:01Z",
            "previous_hash": chain[-1]["event_hash"] if chain else None,
            "event_hash": _digest(f"{decision_id}:{sequence}:{label}"),
            "signing_key_id": "key-test",
            "payload": {"note": "naïve ₹ 1,00,000.50", "label": label},
        }
        return event, {"event_type": "passport.event/v1", "payload": event}

    return build


@pytest.fixture
async def store(database: testing.TestDatabase) -> AsyncIterator[PostgresPassportStore]:
    pg = PostgresPassportStore(Database(database.service_dsn("passport"), service="passport"))
    yield pg
    await pg.close()


async def add(
    store: PostgresPassportStore, tenant: str, decision: str, key: str, label: str = "e"
) -> dict[str, Any]:
    [event] = await store.append_all(
        tenant, decision, idempotency_key=key, request_hash=_digest(key), builds=[builder(decision, label)]
    )  # fmt: skip
    return event


async def test_forty_writers_to_one_decision_each_get_their_own_place(
    store: PostgresPassportStore,
) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    events = await asyncio.gather(
        *(add(store, tenant, decision, f"writer-{n:04d}", str(n)) for n in range(40))
    )
    assert sorted(e["sequence"] for e in events) == list(range(40))
    chain = await store.events(tenant, decision)
    assert [e["sequence"] for e in chain] == list(range(40))
    assert chain[0]["previous_hash"] is None
    assert all(b["previous_hash"] == a["event_hash"] for a, b in itertools.pairwise(chain))
    assert len(await store.outbox(tenant)) == 40


async def test_a_repeated_request_returns_the_first_event_and_writes_nothing(
    store: PostgresPassportStore,
) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    first = await add(store, tenant, decision, "same-key-0001", "first")
    again = await asyncio.gather(
        *(add(store, tenant, decision, "same-key-0001", "repeat") for _ in range(8))
    )
    assert all(event == first for event in again)
    assert len(await store.events(tenant, decision)) == 1
    assert len(await store.outbox(tenant)) == 1

    with pytest.raises(IdempotencyMismatch):
        await store.append_all(
            tenant, decision, idempotency_key="same-key-0001", request_hash=_digest("other"),
            builds=[builder(decision)],
        )  # fmt: skip
    with pytest.raises(IdempotencyMismatch):
        await store.append_all(
            tenant, new_id("decision"), idempotency_key="same-key-0001",
            request_hash=_digest("other"), builds=[builder(decision)],
        )  # fmt: skip
    assert len(await store.events(tenant, decision)) == 1


async def test_events_sent_together_are_all_kept_or_none(store: PostgresPassportStore) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    await add(store, tenant, decision, "before-0001")

    async def pair(second: Any) -> list[dict[str, Any]]:
        return await store.append_all(
            tenant, decision, idempotency_key="pair-key-0001", request_hash=_digest("pair"),
            builds=[builder(decision, "one"), second],
        )  # fmt: skip

    def malformed(chain: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        event, envelope = builder(decision)(chain)
        return event | {"event_hash": "not-a-hash"}, envelope

    def failing(chain: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        raise RuntimeError("the signer failed")

    with pytest.raises(StoreUnavailable):
        await pair(malformed)
    with pytest.raises(RuntimeError):
        await pair(failing)
    assert len(await store.events(tenant, decision)) == len(await store.outbox(tenant)) == 1

    written = await pair(builder(decision, "two"))
    chain = await store.events(tenant, decision)
    assert chain[1:] == written and [e["sequence"] for e in chain] == [0, 1, 2]
    assert all(b["previous_hash"] == a["event_hash"] for a, b in itertools.pairwise(chain))
    await add(store, tenant, decision, "after-0001")
    # The same request again, all at once and after a later event, gives the same two.
    again = await asyncio.gather(*(pair(builder(decision, "again")) for _ in range(6)))
    assert all(events == written for events in again)
    assert len(await store.outbox(tenant)) == 4


async def test_one_key_sent_at_once_stores_one_event(store: PostgresPassportStore) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    events = await asyncio.gather(
        *(add(store, tenant, decision, "racing-key-0001", "race") for _ in range(12))
    )
    assert all(event == events[0] for event in events)
    assert len(await store.events(tenant, decision)) == 1


async def test_the_stored_event_is_read_back_exactly(store: PostgresPassportStore) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    written = await add(store, tenant, decision, "exact-key-0001")
    assert await store.events(tenant, decision) == [written]
    assert (await store.outbox(tenant))[0]["payload"] == written


async def test_a_failure_while_signing_leaves_nothing_behind(
    store: PostgresPassportStore, database: testing.TestDatabase
) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")

    def failing(chain: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        raise RuntimeError("the signer failed")

    with pytest.raises(RuntimeError):
        await store.append_all(
            tenant, decision, idempotency_key="failing-key-0001", request_hash="h", builds=[failing]
        )
    assert await store.events(tenant, decision) == []
    with psycopg.connect(database.admin_dsn) as conn:
        heads = conn.execute(
            "SELECT count(*) FROM passport.decision_heads WHERE decision_id = %s", [decision]
        ).fetchone()
    assert heads == (0,)
    # The same key can be used again once the fault has passed.
    assert (await add(store, tenant, decision, "failing-key-0001"))["sequence"] == 0


async def test_an_event_the_database_refuses_is_reported_and_not_kept(
    store: PostgresPassportStore,
) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")

    def malformed(chain: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        event, envelope = builder(decision)(chain)
        event["event_hash"] = "not-a-hash"
        return event, envelope

    with pytest.raises(StoreUnavailable):
        await store.append_all(
            tenant, decision, idempotency_key="malformed-0001", request_hash="h", builds=[malformed]
        )
    assert await store.events(tenant, decision) == []
    assert await store.outbox(tenant) == []


async def test_one_tenant_never_reads_or_extends_anothers_decision(
    store: PostgresPassportStore,
) -> None:
    owner, stranger, decision = new_id("tenant"), new_id("tenant"), new_id("decision")
    await add(store, owner, decision, "owner-key-0001")
    assert await store.events(stranger, decision) == []
    assert await store.outbox(stranger) == []
    # The stranger's event with the same decision ID starts its own chain, in its own tenant.
    theirs = await add(store, stranger, decision, "owner-key-0001", "theirs")
    assert theirs["sequence"] == 0
    assert len(await store.events(owner, decision)) == 1
    with pytest.raises(ValueError, match="tenant_id"):
        await store.events("' OR 1=1 --", decision)


async def test_stored_events_cannot_be_changed_or_removed(
    store: PostgresPassportStore, database: testing.TestDatabase
) -> None:
    tenant, decision = new_id("tenant"), new_id("decision")
    written = await add(store, tenant, decision, "fixed-key-0001")
    statements = [
        "UPDATE passport.passport_events SET event = '{}' WHERE decision_id = %s",
        "DELETE FROM passport.passport_events WHERE decision_id = %s",
    ]
    for dsn in (database.service_dsn("passport"), database.admin_dsn):
        for statement in statements:
            with psycopg.connect(dsn) as conn:
                conn.execute("SELECT set_config('app.tenant_id', %s, false)", [tenant])
                with pytest.raises(psycopg.Error, match="append-only"):
                    conn.execute(statement, [decision])
    assert await store.events(tenant, decision) == [written]


async def test_exports_are_kept_with_their_files_per_tenant(store: PostgresPassportStore) -> None:
    tenant, stranger = new_id("tenant"), new_id("tenant")
    export_id, decision = new_id("export"), new_id("decision")
    export = StoredExport(
        tenant_id=tenant,
        record={
            "export_id": export_id, "decision_id": decision, "status": "READY",
            "download_urls": {"PDF": f"/v1/exports/{export_id}/files/PDF"},
            "expires_at": "2026-12-24T09:30:00Z", "created_at": "2026-12-23T09:30:00Z",
            "created_by": new_id("user"), "failure_reason": None,
        },
        files={"PDF": b"%PDF-1.4\x00\xff binary", "JSON_MANIFEST": b"{}"},
        media_types={"PDF": "application/pdf", "JSON_MANIFEST": "application/json"},
    )  # fmt: skip
    await store.save_export(export, idempotency_key="export-key-0001", request_hash="h1")

    loaded = await store.get_export(tenant, export_id)
    assert loaded is not None
    assert (loaded.record, loaded.files, loaded.media_types) == (
        export.record, export.files, export.media_types,
    )  # fmt: skip
    found = await store.find_export(tenant, idempotency_key="export-key-0001", request_hash="h1")
    assert found is not None and found.record == export.record
    with pytest.raises(IdempotencyMismatch):
        await store.find_export(tenant, idempotency_key="export-key-0001", request_hash="h2")

    # A second save under the same key keeps and returns the first export.
    second = StoredExport(tenant, {**export.record, "export_id": new_id("export")})
    kept = await store.save_export(second, idempotency_key="export-key-0001", request_hash="h1")
    assert kept.record["export_id"] == export_id
    assert await store.get_export(tenant, second.record["export_id"]) is None

    assert await store.get_export(stranger, export_id) is None
    assert (
        await store.find_export(stranger, idempotency_key="export-key-0001", request_hash="h1")
        is None
    )


async def test_an_unreachable_database_is_reported_as_unavailable() -> None:
    # Port 9 on this machine has no PostgreSQL behind it.
    lost = PostgresPassportStore(
        Database("postgresql://svc_passport@127.0.0.1:9/none", service="passport", timeout_seconds=0.5)
    )  # fmt: skip
    assert await lost.ping() is False
    with pytest.raises(StoreUnavailable):
        await lost.events(new_id("tenant"), new_id("decision"))
    with pytest.raises(StoreUnavailable):
        await add(lost, new_id("tenant"), new_id("decision"), "lost-key-0001")


def test_the_store_refuses_to_run_with_a_role_that_bypasses_row_security(
    database: testing.TestDatabase,
) -> None:
    async def attempt() -> None:
        await PostgresPassportStore(Database(database.admin_dsn, service="passport")).events(
            new_id("tenant"), new_id("decision")
        )

    with pytest.raises(RuntimeError, match="its own role"):
        asyncio.run(attempt())


def test_evidence_survives_a_restart_and_still_verifies(
    make_world: Any, database: testing.TestDatabase
) -> None:
    """What was signed before a restart is served, verified and extended after it."""
    before = make_world(postgres=True)
    decision_id, _ = before.admitted()
    before.must_append(decision_id, "DECISION_MADE", NO_TRADE)
    manifest = before.manifest(decision_id)
    assert verify_manifest(manifest, before.keys)["valid"]

    after = make_world(postgres=True, signing_key=before.signing_key, keys=before.keys)
    after.client.app.state.token_verifier.callers = before.client.app.state.token_verifier.callers
    timeline = after.client.get(
        f"/v1/decisions/{decision_id}/timeline", headers=after.headers("trader")
    )
    assert timeline.status_code == 200
    assert [e["event_hash"] for e in timeline.json()["events"]] == [
        e["event_hash"] for e in manifest["events"]
    ]
    again = after.manifest(decision_id)
    assert again["head_hash"] == manifest["head_hash"]
    assert verify_manifest(again, after.keys)["valid"]
    # The decision is final: the restarted service still refuses to add to it.
    refused = after.append(decision_id, "PROPOSED", {}, key="after-restart-0001")
    assert refused.status_code == 409 and "final" in refused.json()["detail"]
    # Idempotency keys are remembered across the restart as well.
    reused = after.append(decision_id, "PROPOSED", {}, key="passport-test-key-00000001")
    assert (reused.status_code, reused.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")
    assert after.client.get("/readyz").json()["checks"]["store"] is True


# -- which store a deployment gets --------------------------------------------------------


def _store_of(monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
    for name in ("AADHI_DATABASE_URL", "AADHI_ENV"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return create_app()


def test_without_a_database_only_development_keeps_events_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = _store_of(monkeypatch, AADHI_ENV="development")
    assert isinstance(local.state.passport._store, InMemoryPassportStore)

    for environment in ("production", "staging", "beta"):
        app = _store_of(monkeypatch, AADHI_ENV=environment)
        assert isinstance(app.state.passport._store, UnavailableStore)
        with TestClient(app) as client:
            ready = client.get("/readyz")
            assert ready.status_code == 503 and ready.json()["checks"]["store"] is False


def test_with_a_database_configured_the_service_uses_it(
    monkeypatch: pytest.MonkeyPatch, database: testing.TestDatabase
) -> None:
    app = _store_of(
        monkeypatch, AADHI_ENV="production", AADHI_DATABASE_URL=database.service_dsn("passport")
    )
    assert isinstance(app.state.passport._store, PostgresPassportStore)
    with TestClient(app) as client:
        assert client.get("/readyz").json()["checks"]["store"] is True


async def test_the_stand_in_store_refuses_everything() -> None:
    stand_in = UnavailableStore()
    assert await stand_in.ping() is False
    with pytest.raises(StoreUnavailable):
        await stand_in.events("t", "d")
    with pytest.raises(StoreUnavailable):
        await stand_in.append_all(
            "t", "d", idempotency_key="k", request_hash="h", builds=[builder("d")]
        )


def test_a_nul_character_in_an_id_is_the_callers_mistake_not_a_store_fault(
    make_world: Any,
) -> None:
    world = make_world(postgres=True)
    for path in ("passport", "timeline"):
        response = world.client.get(
            f"/v1/decisions/{new_id('decision')}%00/{path}", headers=world.headers("trader")
        )
        assert response.status_code == 422, response.text
    # The store is still in service for the next caller.
    decision_id, _ = world.admitted()
    assert (
        world.client.get(
            f"/v1/decisions/{decision_id}/passport", headers=world.headers("trader")
        ).status_code
        == 200
    )
