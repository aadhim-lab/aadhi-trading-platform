"""What every store of strategies and backtests must do, proved on memory and on a real
PostgreSQL, and the service running on PostgreSQL from request to restart."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_research import cli
from aadhi_research.backtest.service import STALE_AFTER
from aadhi_research.main import create_app, research_store_from_env
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.strategy.store import (
    IdempotencyMismatch,
    InMemoryResearchStore,
    ResearchStore,
    UnavailableResearchStore,
)
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.testing import TokenFactory

from .conftest import NOW, TREND_SPEC, Market, World, make_bars

pytestmark = [pytest.mark.req("V3-13.05", "V3-13.06"), pytest.mark.at("AT-01", "AT-05")]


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
) -> AsyncIterator[ResearchStore]:
    if request.param == "memory":
        yield InMemoryResearchStore()
        return
    pg = PostgresResearchStore(Database(database.service_dsn("research"), service="research"))
    yield pg
    await pg.close()


@dataclass
class Sample:
    tenant: str
    strategy: models.Strategy
    backtest: models.Backtest
    curve: dict[str, Any]
    event: models.EventEnvelope


@pytest.fixture
def sample(world: World) -> Sample:
    """Real records, made by the service itself on its in-memory store."""
    made = world.strategy()
    version = world.version(made["strategy_id"])["strategy_version_id"]
    run = world.backtest(version)
    assert run["status"] == "SUCCEEDED"
    strategy = world.store._strategies[(world.tenant, made["strategy_id"])]
    backtest = world.store._backtests[(world.tenant, run["backtest_id"])]
    curve = world.store._curves[(world.tenant, run["backtest_id"])]
    return Sample(world.tenant, strategy, backtest, curve, world.store._outbox[-1])


async def test_a_strategy_comes_back_exactly_as_it_was_stored(
    store: ResearchStore, sample: Sample
) -> None:
    await store.put_strategy(sample.strategy)
    assert await store.get_strategy(sample.tenant, sample.strategy.strategy_id) == sample.strategy
    assert await store.list_strategies(sample.tenant) == [sample.strategy]
    version = sample.strategy.versions[0]
    assert await store.find_version(sample.tenant, version.strategy_version_id) == (
        sample.strategy,
        version,
    )
    assert await store.find_version(sample.tenant, new_id("strategy_version")) is None
    assert await store.get_strategy(sample.tenant, new_id("strategy")) is None


async def test_changes_to_one_strategy_never_overwrite_each_other(
    store: ResearchStore, sample: Sample
) -> None:
    await store.put_strategy(sample.strategy)
    first = sample.strategy.versions[0]

    def add(number: int) -> Any:
        def change(strategy: models.Strategy) -> models.Strategy:
            copy = first.model_copy(
                update={"strategy_version_id": new_id("strategy_version"), "version": number}
            )
            strategy.versions.append(copy)
            return strategy

        return change

    strategy_id = sample.strategy.strategy_id
    await asyncio.gather(
        *(store.change_strategy(sample.tenant, strategy_id, add(n)) for n in range(2, 12))
    )
    kept = await store.get_strategy(sample.tenant, strategy_id)
    assert kept is not None and len(kept.versions) == 11
    # Every version added by a change can be found afterwards.
    for version in kept.versions:
        assert await store.find_version(sample.tenant, version.strategy_version_id) is not None
    assert await store.change_strategy(sample.tenant, new_id("strategy"), add(99)) is None


async def test_a_backtest_its_curve_and_its_place_in_the_list_are_kept(
    store: ResearchStore, sample: Sample
) -> None:
    await store.put_strategy(sample.strategy)
    queued = sample.backtest.model_copy(update={"backtest_id": new_id("backtest")})
    await store.put_backtest(sample.tenant, queued)
    assert await store.get_curve(sample.tenant, queued.backtest_id) is None
    await store.put_backtest(sample.tenant, sample.backtest, sample.curve, sample.event)
    assert await store.get_backtest(sample.tenant, sample.backtest.backtest_id) == sample.backtest
    assert await store.get_curve(sample.tenant, sample.backtest.backtest_id) == sample.curve
    # Storing the record again without a curve keeps the curve.
    await store.put_backtest(sample.tenant, sample.backtest)
    assert await store.get_curve(sample.tenant, sample.backtest.backtest_id) == sample.curve
    listed = await store.list_backtests(sample.tenant)
    assert [b.backtest_id for b in listed] == sorted(
        [queued.backtest_id, sample.backtest.backtest_id], reverse=True
    )
    assert len(await store.list_backtests(sample.tenant, sample.strategy.strategy_id)) == 2
    assert await store.list_backtests(sample.tenant, new_id("strategy")) == []


@pytest.mark.req("V3-13.17")
async def test_an_evaluation_is_kept_listed_and_hidden_from_other_tenants(
    store: ResearchStore, sample: Sample
) -> None:
    await store.put_strategy(sample.strategy)
    version = sample.strategy.versions[0]

    def evaluation(status: str) -> models.ExperimentResult:
        return models.ExperimentResult.model_validate(
            {
                "evaluation_id": new_id("evaluation"), "protocol_hash": "a" * 64, "status": status,
                "strategy_id": sample.strategy.strategy_id, "simulated": True, "reasons": [],
                "protocol": {
                    "strategy_version_id": version.strategy_version_id, "baseline": "CASH",
                    "primary_metric": "NET_RETURN", "holdout_from": "2025-01-01T00:00:00Z",
                    "holdout_to": "2025-06-01T00:00:00Z", "min_days": 60,
                },
            }
        )  # fmt: skip

    first, second = evaluation("REGISTERED"), evaluation("FAILED")
    await store.put_evaluation(sample.tenant, first)
    await store.put_evaluation(sample.tenant, second)
    assert await store.get_evaluation(sample.tenant, first.evaluation_id) == first
    first.status = type(first.status)("AWAITING_SIGN_OFF")
    await store.put_evaluation(sample.tenant, first)
    assert await store.get_evaluation(sample.tenant, first.evaluation_id) == first
    listed = await store.list_evaluations(sample.tenant, sample.strategy.strategy_id)
    assert [e.evaluation_id for e in listed] == sorted(
        [first.evaluation_id, second.evaluation_id], reverse=True
    )
    assert await store.list_evaluations(sample.tenant, new_id("strategy")) == []
    stranger = new_id("tenant")
    assert await store.get_evaluation(stranger, first.evaluation_id) is None
    assert await store.list_evaluations(stranger) == []


async def test_a_key_names_one_request_for_ever(store: ResearchStore) -> None:
    tenant = new_id("tenant")
    assert await store.seen(tenant, "research-key-0001", "hash") is None
    await store.remember(tenant, "research-key-0001", "hash", "first")
    await store.remember(tenant, "research-key-0001", "hash", "second")
    assert await store.seen(tenant, "research-key-0001", "hash") == "first"
    with pytest.raises(IdempotencyMismatch):
        await store.seen(tenant, "research-key-0001", "another")
    # The same key in another tenant is another request.
    assert await store.seen(new_id("tenant"), "research-key-0001", "another") is None


async def test_one_tenant_sees_nothing_of_another(store: ResearchStore, sample: Sample) -> None:
    stranger = new_id("tenant")
    await store.put_strategy(sample.strategy)
    await store.put_backtest(sample.tenant, sample.backtest, sample.curve)
    assert await store.get_strategy(stranger, sample.strategy.strategy_id) is None
    assert await store.list_strategies(stranger) == []
    version_id = sample.strategy.versions[0].strategy_version_id
    assert await store.find_version(stranger, version_id) is None
    assert await store.change_strategy(stranger, sample.strategy.strategy_id, lambda s: s) is None
    assert await store.get_backtest(stranger, sample.backtest.backtest_id) is None
    assert await store.get_curve(stranger, sample.backtest.backtest_id) is None
    assert await store.list_backtests(stranger) == []


async def test_the_database_itself_keeps_tenants_apart(
    database: testing.TestDatabase, sample: Sample
) -> None:
    """Row-level security, not the store's WHERE clauses: a query that names no tenant sees
    only the session's tenant, and a row for another tenant cannot be written."""
    db = Database(database.service_dsn("research"), service="research")
    pg = PostgresResearchStore(db)
    try:
        await pg.put_strategy(sample.strategy)
        await pg.put_backtest(sample.tenant, sample.backtest, sample.curve, sample.event)
        tables = ("strategies", "strategy_versions", "backtests", "outbox")
        async with db.tenant(new_id("tenant")) as conn:
            for table in tables:
                rows = await (await conn.execute(f"SELECT 1 FROM {table}")).fetchall()
                assert rows == [], table
        async with db.no_tenant() as conn:
            for table in tables:
                rows = await (await conn.execute(f"SELECT 1 FROM {table}")).fetchall()
                assert rows == [], table
        async with db.tenant(sample.tenant) as conn:
            for table in tables:
                rows = await (await conn.execute(f"SELECT 1 FROM {table}")).fetchall()
                assert rows, table
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with db.tenant(new_id("tenant")) as conn:
                await conn.execute(
                    "INSERT INTO strategies (tenant_id, strategy_id, record) VALUES (%s, %s, '{}')",
                    [sample.tenant, new_id("strategy")],
                )
    finally:
        await pg.close()


async def test_the_result_and_its_event_are_stored_together(
    database: testing.TestDatabase, sample: Sample
) -> None:
    db = Database(database.service_dsn("research"), service="research")
    pg = PostgresResearchStore(db)
    try:
        await pg.put_backtest(sample.tenant, sample.backtest, sample.curve, sample.event)
        # A retry of the same write adds no second event.
        await pg.put_backtest(sample.tenant, sample.backtest, sample.curve, sample.event)
        async with db.tenant(sample.tenant) as conn:
            rows = await (
                await conn.execute("SELECT topic, envelope FROM outbox WHERE tenant_id = %s", [sample.tenant])
            ).fetchall()  # fmt: skip
        assert [row["topic"] for row in rows] == ["backtest.completed/v1"]
        assert rows[0]["envelope"]["event_id"] == sample.event.event_id
        assert rows[0]["envelope"]["simulated"] is True
    finally:
        await pg.close()


# -- the service on PostgreSQL ------------------------------------------------------------


@dataclass
class Deployed:
    dsn: str
    market: Market
    tokens: TokenFactory
    tenant: str
    instrument: str
    clock_offset: timedelta = timedelta(0)

    def headers(self, key: str | None = None) -> dict[str, str]:
        token = self.tokens.token(tenant_id=self.tenant, roles=[models.Role.RESEARCHER])
        headers = {"Authorization": f"Bearer {token}"}
        if key:
            headers["Idempotency-Key"] = key
        return headers

    def start(self) -> tuple[httpx.AsyncClient, PostgresResearchStore]:
        """One start of the service: a new process would hold nothing but the database."""
        store = PostgresResearchStore(Database(self.dsn, service="research"))
        app = create_app(
            store=store,
            market=self.market,
            token_verifier=self.tokens.verifier(),
            clock=lambda: NOW + self.clock_offset,
        )
        transport = httpx.ASGITransport(app=app)
        return httpx.AsyncClient(transport=transport, base_url="http://research"), store


@pytest.fixture
def deployed(database: testing.TestDatabase) -> Deployed:
    market = Market()
    instrument = market.add("SIMBANK", make_bars(900))
    return Deployed(
        database.service_dsn("research"), market, TokenFactory(), new_id("tenant"), instrument
    )


def backtest_request(deployed: Deployed, version_id: str) -> dict[str, Any]:
    return {
        "strategy_version_id": version_id,
        "instrument_ids": [deployed.instrument],
        "from": "2023-01-02T00:00:00Z",
        "to": "2025-06-20T00:00:00Z",
        "initial_capital": {"amount": "1000000", "currency": "INR"},
        "cost_model_version": "in-equity-delivery-v1",
        "mode": "SINGLE",
    }


async def make_version(client: httpx.AsyncClient, deployed: Deployed) -> str:
    body = {"name": "Trend", "kind": "TREND_FOLLOWING", "spec": TREND_SPEC}
    made = await client.post("/v1/strategies", json=body, headers=deployed.headers("research-pg-strategy-key-0001"))  # fmt: skip
    assert made.status_code == 201, made.text
    version = await client.post(
        f"/v1/strategies/{made.json()['strategy_id']}/versions",
        json={"spec": TREND_SPEC},
        headers=deployed.headers("research-pg-version-key-0001"),
    )
    assert version.status_code == 201, version.text
    return str(version.json()["strategy_version_id"])


@pytest.mark.at("AT-04")
async def test_strategies_and_results_survive_a_restart(deployed: Deployed) -> None:
    client, store = deployed.start()
    try:
        version = await make_version(client, deployed)
        queued = await client.post(
            "/v1/backtests",
            json=backtest_request(deployed, version),
            headers=deployed.headers("research-pg-backtest-key-0001"),
        )
        assert queued.status_code == 202, queued.text
        backtest_id = queued.json()["backtest_id"]
        before = (await client.get(f"/v1/backtests/{backtest_id}", headers=deployed.headers())).json()  # fmt: skip
        assert before["status"] == "SUCCEEDED" and before["simulated"] is True
        curve = (await client.get(f"/v1/backtests/{backtest_id}/equity-curve", headers=deployed.headers())).json()  # fmt: skip
    finally:
        await client.aclose()
        await store.close()

    client, store = deployed.start()
    try:
        after = await client.get(f"/v1/backtests/{backtest_id}", headers=deployed.headers())
        assert after.json() == before
        again = await client.get(f"/v1/backtests/{backtest_id}/equity-curve", headers=deployed.headers())  # fmt: skip
        assert again.json() == curve
        listed = await client.get("/v1/strategies", headers=deployed.headers())
        assert [len(s["versions"]) for s in listed.json()["items"]] == [1]
        # The same key after the restart returns the first run; it does not run again.
        repeat = await client.post(
            "/v1/backtests",
            json=backtest_request(deployed, version),
            headers=deployed.headers("research-pg-backtest-key-0001"),
        )
        assert repeat.json()["backtest_id"] == backtest_id
        # A new run reproduces the result bit for bit and counts the earlier attempt.
        second = await client.post(
            "/v1/backtests",
            json=backtest_request(deployed, version),
            headers=deployed.headers("research-pg-backtest-key-0002"),
        )
        found = (await client.get(f"/v1/backtests/{second.json()['backtest_id']}", headers=deployed.headers())).json()  # fmt: skip
        assert found["result_hash"] == before["result_hash"]
        assert found["attempts_before_this"] == 1
    finally:
        await client.aclose()
        await store.close()


async def test_a_run_cut_off_by_a_restart_is_closed_and_frees_its_place(
    deployed: Deployed,
) -> None:
    client, store = deployed.start()
    try:
        version = await make_version(client, deployed)
        finished = await client.post(
            "/v1/backtests",
            json=backtest_request(deployed, version),
            headers=deployed.headers("research-pg-backtest-key-0001"),
        )
        done = await store.get_backtest(deployed.tenant, finished.json()["backtest_id"])
        assert done is not None
        # Three runs that were queued or running when the service stopped.
        cut_off = []
        for status in ("QUEUED", "RUNNING", "RUNNING"):
            lost = done.model_copy(
                update={
                    "backtest_id": new_id("backtest"),
                    "status": type(done.status)(status),
                    "finished_at": None,
                    "result_hash": None,
                }
            )
            await store.put_backtest(deployed.tenant, lost)
            cut_off.append(lost.backtest_id)
        refused = await client.post(
            "/v1/backtests",
            json=backtest_request(deployed, version),
            headers=deployed.headers("research-pg-backtest-key-0002"),
        )
        assert refused.status_code == 429  # still within the time a run may take
    finally:
        await client.aclose()
        await store.close()

    deployed.clock_offset = STALE_AFTER
    client, store = deployed.start()
    try:
        shown = await client.get(f"/v1/backtests/{cut_off[0]}", headers=deployed.headers())
        assert shown.json()["status"] == "FAILED"
        assert "interrupted" in shown.json()["failure_reason"]
        accepted = await client.post(
            "/v1/backtests",
            json={**backtest_request(deployed, version), "to": "2025-06-19T00:00:00Z"},
            headers=deployed.headers("research-pg-backtest-key-0003"),
        )
        assert accepted.status_code == 202, accepted.text
        listed = (await client.get("/v1/backtests", headers=deployed.headers())).json()["items"]
        assert sorted(b["status"] for b in listed) == ["FAILED"] * 3 + ["SUCCEEDED"] * 2
        # The finished run was left alone.
        kept = await store.get_backtest(deployed.tenant, done.backtest_id)
        assert kept is not None and kept.status.value == "SUCCEEDED"
    finally:
        await client.aclose()
        await store.close()


# -- choosing the store -------------------------------------------------------------------


async def test_a_deployed_service_without_a_database_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("AADHI_DATABASE_URL", "AADHI_DATABASE_URL_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AADHI_ENV", "development")
    assert isinstance(research_store_from_env(), InMemoryResearchStore)
    monkeypatch.setenv("AADHI_ENV", "beta")
    store = research_store_from_env()
    assert isinstance(store, UnavailableResearchStore)
    assert await store.ping() is False
    with pytest.raises(ApiError) as refused:
        await store.list_strategies(new_id("tenant"))
    assert refused.value.status == 503


async def test_the_database_address_can_come_from_a_secret_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, database: testing.TestDatabase
) -> None:
    secret = tmp_path / "database_url"
    secret.write_text(database.service_dsn("research") + "\n")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    monkeypatch.setenv("AADHI_DATABASE_URL_FILE", str(secret))
    monkeypatch.setenv("AADHI_ENV", "beta")
    store = research_store_from_env()
    assert isinstance(store, PostgresResearchStore)
    try:
        assert await store.ping() is True
    finally:
        await store.close()
