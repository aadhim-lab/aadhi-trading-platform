"""One order manager acts at a time, and the database refuses the writes of any other."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from aadhi_oms.orders import worker
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.leader import Leadership
from aadhi_oms.testing import OmsHarness
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.at("AT-10"), pytest.mark.req("V3-16.04", "V3-17.10")]


class Watch:
    """This process's own clock."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def led(harness: OmsHarness, world: Any) -> Iterator[tuple[Any, Leadership, Watch]]:
    """The order manager as deployed: it holds the lead and has made sure of its orders."""
    watch = Watch()
    leader = Leadership(harness.db, monotonic=watch)
    harness.oms.leader = leader

    async def begin() -> None:
        assert await leader.hold() is not None
        assert await worker.lead(harness.oms, None) == leader.epoch

    asyncio.run(begin())
    yield world, leader, watch
    harness.oms.leader = None
    harness.db.transaction_settings = None
    _free(harness)


def _sql(h: OmsHarness, query: str, *values: Any) -> list[Any]:
    with psycopg.connect(h.risk.database.admin_dsn, autocommit=True) as conn:
        cursor = conn.execute(query, values)  # type: ignore[arg-type]
        return cursor.fetchall() if cursor.description else []


def _free(h: OmsHarness) -> None:
    _sql(h, "UPDATE oms.execution_leader SET held_until = now()")


def _taken_by_another(h: OmsHarness) -> None:
    _sql(h, "UPDATE oms.execution_leader SET epoch = epoch + 1, holder = 'another', held_until = now() + interval '1 hour'")  # fmt: skip


def test_the_leader_works_as_before(led: tuple[Any, Leadership, Watch]) -> None:
    world, _, _ = led
    assert world.submit()["state"] == "FILLED"


def test_a_former_leader_changes_nothing(led: tuple[Any, Leadership, Watch]) -> None:
    """It does not know yet that another took over. The database does."""
    world, leader, _ = led
    resting = world.submit(type="LIMIT", limit_price="1")
    assert resting["state"] in ("ACKNOWLEDGED", "WORKING")
    before = _sql(world.h, "SELECT count(*), sum(state_sequence) FROM oms.orders")
    _taken_by_another(world.h)
    assert leader.active, "it still believes that it leads"
    body = world.h.request(world.account, world.instrument)
    answer = world.h.client.post("/v1/orders", headers=world.trader | world.h.key(), json=body)
    assert answer.status_code == 503, answer.text
    assert world.act(resting["order_id"], "cancel").status_code == 503
    world.h.pump()  # its worker is still running too
    assert _sql(world.h, "SELECT count(*), sum(state_sequence) FROM oms.orders") == before
    assert world.get(resting["order_id"])["state"] == resting["state"], "reading still works"


@pytest.mark.parametrize(
    "table", ["orders", "fills", "follow_ups", "bots", "bot_runs", "bot_marks"]
)
def test_every_table_of_trading_state_is_fenced(harness: OmsHarness, table: str) -> None:
    def write(epoch: str) -> None:
        with psycopg.connect(harness.risk.database.service_dsn("oms")) as conn:
            conn.execute("SELECT set_config('app.oms_epoch', %s, true)", [epoch])
            conn.execute(f"DELETE FROM {table} WHERE false")  # type: ignore[arg-type]

    ((current,),) = _sql(harness, "SELECT epoch FROM oms.execution_leader")
    write(str(current))
    write("")  # a release from before the lead existed, so that going back to it works
    for other in (current - 1, current + 1, -1):
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            write(str(other))


def test_an_order_is_not_sent_when_the_lead_may_have_ended(
    led: tuple[Any, Leadership, Watch], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process slept between storing the order and sending it. By now another may have
    settled the order as never sent, so it must not reach the venue."""
    world, leader, watch = led
    sent: list[str] = []
    submit = world.h.venue.submit

    async def counted(order: Any) -> Any:
        sent.append(order.order_id)
        return await submit(order)

    monkeypatch.setattr(world.h.venue, "submit", counted)
    watch.now += 8  # of ten seconds: less than the margin is left
    order = world.submit()
    assert order["state"] == "UNKNOWN" and not sent
    world.h.pump()
    assert world.get(order["order_id"])["state"] == "REJECTED"
    assert world.held() == [] and not sent
    asyncio.run(_again(leader))
    assert world.submit()["state"] == "FILLED"


async def _again(leader: Leadership) -> None:
    assert await leader.hold() == leader.epoch


async def test_only_one_of_many_gets_the_lead(harness: OmsHarness) -> None:
    _free(harness)
    databases = [
        Database(harness.risk.database.service_dsn("oms"), service="oms", max_size=2)
        for _ in range(6)
    ]
    try:
        everyone = [Leadership(database) for database in databases]
        epochs = [e for e in await asyncio.gather(*(x.hold() for x in everyone)) if e is not None]
        assert len(epochs) == 1
        (leader,) = [x for x in everyone if x.epoch is not None]
        assert not leader.active, "it has not made sure of the orders yet"
        with pytest.raises(ApiError):
            leader.require()
        # It ran out, but nobody took it: the same epoch goes on.
        _free(harness)
        assert await leader.hold() == epochs[0]
        # An orderly stop lets the next one in at once, under a higher epoch.
        await leader.release()
        others = [x for x in everyone if x is not leader]
        assert await others[0].hold() == epochs[0] + 1
        assert await leader.hold() is None
        await others[0].release()
    finally:
        for database in databases:
            await database.close()


async def test_a_takeover_waits_for_a_write_that_is_under_way(harness: OmsHarness) -> None:
    """Otherwise the write could be stored after the new leader has read the orders."""
    _free(harness)
    dsn = harness.risk.database.service_dsn("oms")
    databases = [Database(dsn, service="oms", max_size=2) for _ in range(2)]
    first, second = (Leadership(database) for database in databases)
    tenant = harness.open()[0]
    try:
        assert await first.hold() is not None
        async with databases[0].tenant(tenant) as conn:
            await conn.execute("DELETE FROM orders WHERE false")
            _free(harness)
            taking = asyncio.create_task(second.hold())
            await asyncio.sleep(0.3)
            assert not taking.done()
        assert await taking == (first.epoch or 0) + 1
        with pytest.raises(ApiError):
            async with databases[0].tenant(tenant) as conn:
                await conn.execute("DELETE FROM orders WHERE false")
        await second.release()
    finally:
        for database in databases:
            await database.close()


def test_a_running_order_manager_leads_and_hands_over_when_it_stops(harness: OmsHarness) -> None:
    """As deployed, with its background work: ready for orders a moment after the start, and
    the next one does not have to wait after an orderly stop."""
    _free(harness)
    database = Database(harness.risk.database.service_dsn("oms"), service="oms", max_size=4)
    leader = Leadership(database)
    running = Oms(
        database=database, venue=harness.venue, risk=harness.oms.risk, passport=harness.oms.passport,
        verifier=harness.oms.verifier, clock=harness.clock, leader=leader,
    )  # fmt: skip
    app = FastAPI()
    worker.attach_worker(app, running, interval_seconds=0.05)
    app.router.on_shutdown.append(database.close)
    with TestClient(app):
        deadline = time.monotonic() + 10
        while not leader.active and time.monotonic() < deadline:
            time.sleep(0.05)
        assert leader.active
        assert _sql(harness, "SELECT held_until > now() FROM oms.execution_leader") == [(True,)]
    assert leader.epoch is None
    assert _sql(harness, "SELECT held_until > now() FROM oms.execution_leader") == [(False,)]
    with pytest.raises(ValueError, match="leads"):
        worker.attach_worker(FastAPI(), harness.oms)
