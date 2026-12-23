"""The service's outbox is delivered by the shared relay (ADR 0023)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_sdk import testing
from aadhi_sdk.outbox import RELAY_ACCESS_SQL, OutboxRelay, OutboxTable

from .conftest import RELIANCE, TENANT_A, World, build_world


class Bus:
    def __init__(self) -> None:
        self.accepted: list[dict[str, Any]] = []

    async def publish(
        self, *, topic: str, key: str, value: bytes, event_id: str, tenant_id: str | None
    ) -> None:
        self.accepted.append(
            {"topic": topic, "key": key, "event_id": event_id, "tenant": tenant_id}
        )


@pytest.fixture
def pg(ledger_database: testing.TestDatabase) -> Any:
    yield from build_world("postgres", ledger_database)


def test_the_migration_carries_the_shared_access_rules() -> None:
    migration = Path(__file__).resolve().parents[1] / "migrations" / "0002_outbox_relay.sql"
    assert RELAY_ACCESS_SQL.strip() in migration.read_text()


def test_the_relay_publishes_the_outbox_once_and_in_order(
    pg: World, ledger_database: testing.TestDatabase
) -> None:
    world = pg
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500"))
    world.apply(world.imported(RELIANCE, "SELL", "4", "2550"))
    written = world.outbox()
    assert len(written) >= 2
    bus = Bus()
    relay = OutboxRelay(world.store.database, bus, table=OutboxTable(order_by="seq"))
    result = world.client.portal.call(relay.drain)  # type: ignore[union-attr]
    assert result.published == len(written) and result.failed == 0
    assert [e["event_id"] for e in bus.accepted] == [e.event_id for e in written]
    assert {e["tenant"] for e in bus.accepted} == {TENANT_A}
    assert world.client.portal.call(relay.drain).published == 0  # type: ignore[union-attr]

    # The relay's opening lets a transaction read and mark, and nothing else.
    with psycopg.connect(ledger_database.service_dsn("ledger"), autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM ledger.outbox").fetchone() == (0,)
        conn.execute("SELECT set_config('app.outbox_relay', 'on', false)")
        assert conn.execute("SELECT count(*) FROM ledger.outbox").fetchone() == (len(written),)
        for statement in (
            "UPDATE ledger.outbox SET published_at = NULL",
            "UPDATE ledger.outbox SET envelope = '{}'::jsonb",
            "DELETE FROM ledger.outbox",
        ):
            try:
                changed = conn.execute(statement).rowcount
            except psycopg.Error:
                changed = 0
            assert changed == 0, statement


def test_without_routes_or_credentials_no_relay_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    from aadhi_sdk.outbox import relay_from_env

    monkeypatch.delenv("AADHI_EVENT_ROUTES", raising=False)
    assert relay_from_env("ledger", None) is None
