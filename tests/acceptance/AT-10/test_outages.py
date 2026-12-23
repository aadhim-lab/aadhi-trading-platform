"""AT-10, operations: the database, event delivery or the venue is lost and comes back."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from psycopg import sql

pytestmark = [pytest.mark.at("AT-10"), pytest.mark.req("V3-10.06")]


@contextmanager
def database_lost(platform: Any) -> Iterator[None]:
    """The database server cuts every connection and takes no new one."""
    server = platform.database.admin_dsn.rsplit("/", 1)[0] + "/postgres"
    name = sql.Identifier(platform.database.name)

    def allow(yes: bool) -> None:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(
                sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}").format(name, sql.Literal(yes))
            )
            if not yes:
                conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                    [platform.database.name],
                )

    allow(False)
    try:
        yield
    finally:
        allow(True)


async def held(platform: Any, ws: Any) -> int:
    [(count,)] = platform.sql(
        "SELECT count(*) FROM risk.reservations WHERE tenant_id = %s "
        "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')",
        [ws.tenant_id],
    )
    return int(count)


async def bought(platform: Any, ws: Any) -> Decimal:
    found = await platform.call("listPositions", ws.manager, account_id=ws.account)
    return sum((Decimal(p["quantity"]) for p in found["items"]), Decimal(0))


@pytest.mark.scenario("AT-10.02")
async def test_without_its_database_the_platform_takes_nothing_and_loses_nothing(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database disappears while the services run. An order, a candidate and a halt get
    a plain "unavailable" and the venue receives nothing. When it is back, every row that
    was there still is, and the services go on without a restart."""
    ws = organisation
    first = await platform.call("submitOrder", ws.manager, json=await ws.order())
    await platform.deliver()
    request, candidate = await ws.order(), await ws.opportunity()
    research = await platform.service("research", ws.tenant_id)
    halt = {"scope": "ACCOUNT", "scope_id": ws.account, "reason": "Outage"}
    before = platform.everything_of(ws.tenant_id)
    received: list[str] = []
    take = platform.venue.submit

    async def submit(order: models.Order) -> models.Order:
        received.append(order.order_id)
        return await take(order)

    monkeypatch.setattr(platform.venue, "submit", submit)
    with database_lost(platform):
        for name, who, body in (
            ("submitOrder", ws.manager, request),
            ("submitOpportunity", research, candidate),
            ("createHalt", ws.manager, halt),
        ):
            answer = await platform.ask(name, who, json=body)
            assert answer.status_code == 503, f"{name}: {answer.status_code} {answer.text}"
            assert answer.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert received == []
    assert platform.everything_of(ws.tenant_id) == before

    # The first requests may still meet a connection that was cut. They are refused too.
    for _ in range(10):
        answer = await platform.ask("submitOrder", ws.manager, json=await ws.order())
        order = answer.json()
        if answer.is_success and order["state"] == "FILLED":
            break
        assert answer.status_code == 503 or order["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
        assert received == []
    assert order["state"] == "FILLED" and received == [order["order_id"]]
    for _ in range(5):
        await platform.deliver()
    total = Decimal(first["filled_quantity"]) + Decimal(order["filled_quantity"])
    assert await bought(platform, ws) == total


@pytest.mark.scenario("AT-10.02")
async def test_events_wait_for_a_lost_receiver_and_arrive_once(
    platform: Any, organisation: Any
) -> None:
    """The ledger cannot be reached when an order fills. The fill waits in the order
    manager's outbox through several attempts, risk takes no new order because it cannot
    learn what the account is worth, and once the ledger is back the fill is booked once."""
    ws = organisation
    order = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert order["state"] == "FILLED"
    waiting = (
        "SELECT count(*) FROM oms.outbox WHERE tenant_id = %s AND topic = 'trade.fill/v1' "
        "AND published_at IS NULL"
    )
    fills = len(order["fills"])
    platform.down.add("ledger")
    for _ in range(3):
        await platform.deliver()
        assert platform.sql(waiting, [ws.tenant_id]) == [(fills,)]
    refused = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert refused["state"] == "RISK_REJECTED" and refused["fills"] == []

    platform.down.clear()
    await platform.deliver()
    await platform.deliver()
    assert platform.sql(waiting, [ws.tenant_id]) == [(0,)]
    assert await bought(platform, ws) == Decimal(order["filled_quantity"])


@pytest.mark.req("V3-11.10")
@pytest.mark.scenario("AT-10.02")
async def test_a_lost_venue_leaves_the_order_unknown_and_holds_what_it_may_cost(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The venue takes an order and then answers nothing at all. The order is UNKNOWN, its
    buying power stays held and the account takes on nothing new. When the venue answers
    again the order gets its fill, once, and the account can trade."""
    ws = organisation
    take = platform.venue.submit

    async def lost(*_: Any, **__: Any) -> Any:
        raise ConnectionError("the venue does not answer")

    async def takes_and_is_gone(order: models.Order) -> models.Order:
        await take(order)
        raise ConnectionError("the venue does not answer")

    with monkeypatch.context() as outage:
        for name in ("query", "cancel", "advance"):
            outage.setattr(platform.venue, name, lost)
        outage.setattr(platform.venue, "submit", takes_and_is_gone)
        order = await platform.call("submitOrder", ws.manager, json=await ws.order())
        assert order["state"] == "UNKNOWN" and order["fills"] == []
        for _ in range(2):
            await platform.work()
        assert await held(platform, ws) == 1
        refused = await platform.call("submitOrder", ws.manager, json=await ws.order())
        assert refused["state"] == "RISK_REJECTED", refused["reason_codes"]
        assert await held(platform, ws) == 1

    await platform.deliver()
    settled = await platform.call("getOrder", ws.manager, order_id=order["order_id"])
    assert settled["state"] == "FILLED"
    assert await held(platform, ws) == 0
    again = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert again["state"] == "FILLED"
    await platform.deliver()
    total = Decimal(settled["filled_quantity"]) + Decimal(again["filled_quantity"])
    assert await bought(platform, ws) == total


@pytest.mark.req("V3-11.10")
@pytest.mark.scenario("AT-10.02")
async def test_a_halt_still_cancels_resting_orders_without_market_data(
    platform: Any, organisation: Any
) -> None:
    """Market data is gone, so the simulated venue has nothing to match against. A halt
    still cancels the order resting there and gives back what it held."""
    ws = organisation
    order = await ws.resting_order()
    platform.down.add("data")
    await ws.halt(ws.manager)
    for _ in range(2):
        await platform.work()
    seen = await platform.call("getOrder", ws.manager, order_id=order["order_id"])
    assert seen["state"] == "CANCELED"
    assert await held(platform, ws) == 0
