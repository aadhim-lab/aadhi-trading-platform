"""The shared outbox relay on VORO's real outbox in PostgreSQL: what reaches the bus, in
which order, and what happens when the bus refuses."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_research import cli
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id
from aadhi_sdk.outbox import RELAY_ACCESS_SQL, OutboxRelay, OutboxTable

pytestmark = [pytest.mark.req("V3-13.15", "V3-09.23"), pytest.mark.at("AT-13")]


class Bus:
    """Stands in for the event bus and records what it accepted."""

    def __init__(self) -> None:
        self.accepted: list[dict[str, Any]] = []
        self.refuse_keys: set[str] = set()

    async def publish(
        self, *, topic: str, key: str, value: bytes, event_id: str, tenant_id: str | None
    ) -> None:
        if key in self.refuse_keys:
            raise ConnectionError("the bus refused")
        self.accepted.append(
            {"topic": topic, "key": key, "value": value, "event_id": event_id, "tenant": tenant_id}
        )


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    asyncio.run(
        migrate(db.service_dsn("research"), service="research", directory=cli.migrations_directory())
    )  # fmt: skip
    return db


@pytest.fixture
async def db(database: testing.TestDatabase) -> AsyncIterator[Database]:
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        # Each test starts with an empty outbox; only the test database's owner can do this.
        conn.execute(
            "TRUNCATE research.outbox, research.voro_candidates, research.voro_signals, "
            "research.voro_requests"
        )
    pool = Database(database.service_dsn("research"), service="research")
    yield pool
    await pool.close()


async def write(
    store: PostgresCandidateStore, tenant: str, decision: str, count: int = 1
) -> list[str]:
    """Store one finished candidate with ``count`` events for ``decision``; returns event IDs."""
    key = f"relay-key-{new_id('event')}"
    candidate = {
        "candidate_id": new_id("candidate"), "decision_id": decision,
        "account_scope": new_id("account"), "decision_code": "NO_TRADE",
    }  # fmt: skip
    await store.begin(
        tenant, key, "hash", {"candidate": candidate, "final": candidate, "record": None}
    )
    envelopes = [
        {"event_id": new_id("event"), "event_type": "decision.abstained/v1",
         "partition_key": decision, "sequence": n, "tenant_id": tenant, "payload": candidate}
        for n in range(count)
    ]  # fmt: skip
    await store.complete(tenant, key, {"candidate": candidate}, envelopes)
    return [e["event_id"] for e in envelopes]


async def test_events_of_every_tenant_reach_the_bus_once_and_in_order(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    written: list[str] = []
    for _ in range(3):
        tenant = new_id("tenant")
        for _ in range(2):
            written += await write(store, tenant, new_id("decision"), count=3)
    relay = OutboxRelay(db, bus, batch_size=7)

    result = await relay.drain()
    assert (result.published, result.failed, result.waiting) == (18, 0, 0)
    assert [event["event_id"] for event in bus.accepted] == written, "in the order written"
    first = bus.accepted[0]
    assert first["topic"] == "decision.abstained/v1" and first["value"].startswith(b"{")
    # Nothing is sent a second time.
    assert (await relay.drain()).published == 0 and len(bus.accepted) == 18


async def test_a_refused_event_stays_and_holds_back_only_its_own_key(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    tenant, stuck, fine = new_id("tenant"), new_id("decision"), new_id("decision")
    stuck_ids = await write(store, tenant, stuck, count=3)
    fine_ids = await write(store, tenant, fine, count=2)
    bus.refuse_keys = {stuck}
    relay = OutboxRelay(db, bus)

    result = await relay.run_once()
    assert (result.published, result.failed, result.waiting) == (2, 1, 2)
    assert [e["event_id"] for e in bus.accepted] == fine_ids
    assert len(await store.outbox(tenant)) == 3, "the refused events are still owed"

    bus.refuse_keys = set()
    assert (await relay.run_once()).published == 3
    assert [e["event_id"] for e in bus.accepted][2:] == stuck_ids, "and arrive in order"
    assert await store.outbox(tenant) == []


@pytest.mark.parametrize("table", [OutboxTable(), OutboxTable(topic_column="topic")])
async def test_events_nobody_accepts_do_not_hold_up_the_others(
    db: Database, table: OutboxTable
) -> None:
    """More of them than one batch holds, all older: the rest must still leave, or a refused
    decision could hold up the notice that trading has stopped."""
    store, bus = PostgresCandidateStore(db), Bus()
    tenant, stuck = new_id("tenant"), [new_id("decision") for _ in range(12)]
    stuck_ids = [event for key in stuck for event in await write(store, tenant, key, count=2)]
    fine_ids = await write(store, tenant, new_id("decision"), count=3)
    bus.refuse_keys = set(stuck)
    relay = OutboxRelay(db, bus, batch_size=5, table=table, topics=["decision.abstained/v1"])

    result = await relay.drain()
    assert (result.published, result.failed, result.waiting) == (3, 12, 12), "each key tried once"
    assert [e["event_id"] for e in bus.accepted] == fine_ids
    # The next round starts again from the oldest, and nothing was lost or put out of order.
    bus.refuse_keys = set()
    assert (await relay.drain()).published == 24
    assert [e["event_id"] for e in bus.accepted][3:] == stuck_ids
    assert await store.outbox(tenant) == []


async def test_a_refusal_early_in_a_round_is_not_tried_again_at_once(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    tenant, stuck = new_id("tenant"), new_id("decision")
    await write(store, tenant, stuck)
    await write(store, tenant, new_id("decision"), count=5)
    bus.refuse_keys = {stuck}
    asked, publish = [], bus.publish

    async def counting(**event: Any) -> None:
        asked.append(event["key"])
        await publish(**event)

    bus.publish = counting  # type: ignore[method-assign]
    relay = OutboxRelay(db, bus, batch_size=3)
    task = asyncio.create_task(relay.run_forever(idle_seconds=0.01, error_seconds=30))
    await asyncio.sleep(0.4)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(bus.accepted) == 5
    assert asked.count(stuck) == 1, "it waits its time although the last batch had no refusal"


async def test_relays_running_side_by_side_never_send_an_event_twice(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    tenant = new_id("tenant")
    written = []
    for _ in range(30):
        written += await write(store, tenant, new_id("decision"))
    relays = [OutboxRelay(db, bus, batch_size=5) for _ in range(4)]
    for _ in range(10):
        await asyncio.gather(*(relay.run_once() for relay in relays))
    sent = [e["event_id"] for e in bus.accepted]
    assert sorted(sent) == sorted(written) and len(set(sent)) == 30


async def test_an_event_written_while_the_relay_runs_is_not_lost(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    tenant = new_id("tenant")
    relay = OutboxRelay(db, bus)
    task = asyncio.create_task(relay.run_forever(idle_seconds=0.01, error_seconds=0.01))
    try:
        written = []
        for _ in range(5):
            written += await write(store, tenant, new_id("decision"))
            await asyncio.sleep(0.02)
        for _ in range(200):
            if len(bus.accepted) == 5:
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [e["event_id"] for e in bus.accepted] == written


async def test_only_the_relay_reads_across_tenants_and_only_marks(
    db: Database, database: testing.TestDatabase
) -> None:
    store = PostgresCandidateStore(db)
    tenant = new_id("tenant")
    (event_id,) = await write(store, tenant, new_id("decision"))
    with psycopg.connect(database.service_dsn("research"), autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM outbox").fetchone() == (0,), "no tenant, no rows"
        conn.execute("SELECT set_config('app.outbox_relay', 'on', false)")
        assert conn.execute("SELECT count(*) FROM outbox").fetchone() == (1,)
        # The setting opens the outbox and nothing else.
        assert conn.execute("SELECT count(*) FROM voro_candidates").fetchone() == (0,)
        for statement in (
            "UPDATE outbox SET envelope = '{}' WHERE event_id = %s",
            "UPDATE outbox SET tenant_id = 'x', published_at = now() WHERE event_id = %s",
            "UPDATE outbox SET topic = 'other' WHERE event_id = %s",
        ):
            with pytest.raises(psycopg.Error, match="only to be marked published"):
                conn.execute(statement, [event_id])
        with pytest.raises(psycopg.Error, match="row-level security"):
            conn.execute(
                "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES ('e', %s, 't', '{}')",
                [tenant],
            )
        assert conn.execute("DELETE FROM outbox").rowcount == 0, "the relay cannot delete"
        conn.execute("UPDATE outbox SET published_at = now() WHERE event_id = %s", [event_id])
        with pytest.raises(psycopg.Error, match="only to be marked published"):
            conn.execute("UPDATE outbox SET published_at = now() WHERE event_id = %s", [event_id])


async def test_a_relay_sends_only_the_topics_it_is_given(db: Database) -> None:
    store, bus = PostgresCandidateStore(db), Bus()
    tenant = new_id("tenant")
    await write(store, tenant, new_id("decision"), count=2)
    assert (await OutboxRelay(db, bus, topics=["opportunity.candidate/v1"]).drain()).published == 0
    assert len(await store.outbox(tenant)) == 2, "events nobody subscribed to stay in the outbox"
    assert (await OutboxRelay(db, bus, topics=["decision.abstained/v1"]).drain()).published == 2
    assert {event["tenant"] for event in bus.accepted} == {tenant}


@pytest.mark.req("V3-17.06")
async def test_events_nobody_subscribed_to_are_not_read_when_looking_for_work(
    db: Database, database: testing.TestDatabase
) -> None:
    """They stay for good, so reading them would make every look slower than the last."""
    store, bus = PostgresCandidateStore(db), Bus()
    tenant = new_id("tenant")
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO research.outbox (event_id, tenant_id, topic, envelope) "
            "SELECT 'evt_waiting_' || n, %s, 'opportunity.candidate/v1', "
            '\'{"event_type": "opportunity.candidate/v1"}\' FROM generate_series(1, 5000) AS n',
            [tenant],
        )
        conn.execute("ANALYZE research.outbox")
    written = await write(store, tenant, new_id("decision"), count=3)
    wanted = ["decision.abstained/v1", "signal.intent/v1"]
    relay = OutboxRelay(db, bus, topics=wanted, table=OutboxTable(topic_column="topic"))

    async with db.no_tenant() as conn:
        # The plan the database keeps for a query it has seen often, with no topic known.
        await conn.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        await conn.execute("SELECT set_config('app.outbox_relay', 'on', true)")
        plan = await (
            await conn.execute(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {relay._select()}",
                relay._wanted(),
                prepare=True,
            )
        ).fetchone()
    assert plan is not None
    looked = next(iter(dict(plan).values()))[0]["Plan"]
    assert "outbox_relay_topic" in str(looked)
    pages = looked["Shared Hit Blocks"] + looked["Shared Read Blocks"]
    assert pages < 40, f"{pages} pages read to find three events"

    assert (await relay.drain()).published == 3
    assert [event["event_id"] for event in bus.accepted] == written
    assert (await relay.run_once()).published == 0
    left = await store.outbox(tenant)
    assert len(left) == 5000, "what has no subscriber still waits, unmarked"


async def test_events_of_several_topics_leave_in_the_order_written(
    db: Database, database: testing.TestDatabase
) -> None:
    bus, tenant = Bus(), new_id("tenant")
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO research.outbox (event_id, tenant_id, topic, envelope) "
            "SELECT 'evt_' || n, %s, 'topic' || n %% 3, jsonb_build_object('event_id', 'evt_' || n, "
            "'event_type', 'topic' || n %% 3, 'partition_key', 'one', 'tenant_id', %s::text) "
            "FROM generate_series(1, 60) AS n ORDER BY n",
            [tenant, tenant],
        )
    relay = OutboxRelay(
        db, bus, topics=["topic1", "topic2"], table=OutboxTable(topic_column="topic"), batch_size=7
    )
    assert (await relay.drain()).published == 40
    assert [e["event_id"] for e in bus.accepted] == [f"evt_{n}" for n in range(1, 61) if n % 3]


def test_every_relayed_service_carries_the_shared_access_rules() -> None:
    services = Path(__file__).resolve().parents[2]
    for service in ("passport", "research", "replay"):
        migration = (services / service / "migrations" / "0002_outbox_relay.sql").read_text()
        assert RELAY_ACCESS_SQL.strip() in migration, service


def test_column_names_are_checked() -> None:
    with pytest.raises(ValueError, match="column name"):
        OutboxTable(order_by="position; DROP TABLE outbox")
    with pytest.raises(ValueError, match="batch_size"):
        OutboxRelay(None, Bus(), batch_size=0)  # type: ignore[arg-type]
