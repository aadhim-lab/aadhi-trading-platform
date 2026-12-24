"""AT-10, speed: what the services themselves add, measured on the whole platform.

Every service runs in one process here and shares one processor core, so these times are
not those of the server: AT-10.01 measures that one. A machine that is busy with something
else only ever adds time. Each measurement is therefore made up to ``ROUNDS`` times and the
target must be met by one whole round, not by picked requests."""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.orders.worker import attach_worker
from aadhi_sdk.money import Rounding, quantize_to_step
from fastapi import FastAPI

pytestmark = pytest.mark.at("AT-10")

ROUNDS = 3


def percentile(seconds: Sequence[float], part: float) -> float:
    """The nearest-rank percentile: a time that was really measured, never a mix of two."""
    return sorted(seconds)[math.ceil(len(seconds) * part) - 1]


async def meets(target: float, part: float, measure: Callable[[], Awaitable[list[float]]]) -> None:
    seen = []
    for _ in range(ROUNDS):
        seen.append(percentile(await measure(), part))
        if seen[-1] <= target:
            return
    pytest.fail(f"p{part * 100:g} was {[round(s * 1000) for s in seen]} ms, not {target * 1000:g}")


async def at_rate(per_second: float, jobs: Sequence[Callable[[], Awaitable[None]]]) -> None:
    """Start the jobs evenly spaced, whether or not the earlier ones have finished."""

    async def later(number: int, job: Callable[[], Awaitable[None]]) -> None:
        await asyncio.sleep(number / per_second)
        await job()

    await asyncio.gather(*(later(n, job) for n, job in enumerate(jobs)))


async def small_order(platform: Any, ws: Any, **fields: Any) -> dict[str, Any]:
    """The smallest order there is, so that a few hundred of them stay within the limits."""
    terms = await platform.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    order: dict[str, Any] = await ws.order(quantity=terms["min_quantity"], **fields)
    return order


@pytest.mark.req("V3-17.06")
@pytest.mark.scenario("AT-10.08")
async def test_a_risk_decision_takes_at_most_50_ms(platform: Any, organisation: Any) -> None:
    """One hundred approvals at twenty a second over four accounts: 95 of 100 are answered
    within 50 ms. That includes the money held in the database, the prices, the portfolio and
    the signed record, and every answer is an approval, which is the longest way through."""
    ws = organisation
    oms = await platform.service("oms", ws.tenant_id)
    terms = await platform.call("getInstrument", ws.manager, instrument_id=ws.instrument)

    async def measure() -> list[float]:
        accounts = [await ws.another_account() for _ in range(4)]
        intents = []
        for number in range(100):
            intent = await ws.intent(
                account_id=accounts[number % 4], quantity=terms["min_quantity"]
            )
            await platform.call("appendPassportEvent", oms, json=ws.candidate(intent))
            intents.append(intent)
        taken: list[float] = []

        async def decide(intent: dict[str, Any]) -> None:
            started = time.perf_counter()
            decision = await platform.call("reserveRisk", oms, json=intent)
            taken.append(time.perf_counter() - started)
            assert decision["outcome"] == "APPROVED", decision["reason_codes"]

        await at_rate(20, [lambda i=i: decide(i) for i in intents])  # type: ignore[misc]
        return taken

    await meets(0.050, 0.95, measure)


@pytest.mark.req("V3-17.07")
@pytest.mark.scenario("AT-10.09")
async def test_an_order_reaches_the_router_within_150_ms(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One hundred orders at ten a second: 95 of 100 are handed to the venue within 150 ms of
    the request arriving, with the record, the risk decision and the last check before
    sending. What the venue then takes is not counted; here it takes 200 ms."""
    ws = organisation
    handed_over: dict[str, float] = {}
    take = platform.venue.submit

    async def slow_venue(order: models.Order) -> models.Order:
        handed_over[order.intent.client_order_id] = time.perf_counter()
        await asyncio.sleep(0.2)
        answer: models.Order = await take(order)
        return answer

    monkeypatch.setattr(platform.venue, "submit", slow_venue)

    async def measure() -> list[float]:
        accounts = [await ws.another_account() for _ in range(4)]
        orders = [await small_order(platform, ws, account_id=accounts[n % 4]) for n in range(100)]
        sent: dict[str, float] = {}

        async def place(order: dict[str, Any]) -> None:
            sent[order["client_order_id"]] = time.perf_counter()
            placed = await platform.call("submitOrder", ws.manager, json=order)
            assert placed["state"] == "FILLED", placed["reason_codes"]

        await at_rate(10, [lambda o=o: place(o) for o in orders])  # type: ignore[misc]
        return [handed_over[key] - started for key, started in sent.items()]

    await meets(0.150, 0.95, measure)


@pytest.mark.req("V3-17.09", "V3-11.12")
@pytest.mark.scenario("AT-10.10")
async def test_a_halt_reaches_resting_orders_within_a_second(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One hundred halts, at any moment of the worker's round, on ten accounts that each have
    an order waiting at the venue: 99 of 100 have the cancel on its way within a second of the
    halt being stored. The venue answers the worker's own round slowly, which must not hold
    up a halt. What the venue takes to cancel is not counted."""
    ws = organisation
    accounts = [ws.account, *[await ws.another_account() for _ in range(9)]]
    asked: dict[str, float] = {}
    cancel, advance = platform.venue.cancel, platform.venue.advance
    chance = random.Random(20261224)

    async def noted(order: models.Order) -> models.Order:
        asked.setdefault(order.order_id, time.perf_counter())
        answer: models.Order = await cancel(order)
        return answer

    async def slow_round() -> Any:
        await asyncio.sleep(1.5)
        return await advance()

    monkeypatch.setattr(platform.venue, "cancel", noted)
    monkeypatch.setattr(platform.venue, "advance", slow_round)
    found = await platform.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument})
    terms = await platform.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    far_below = quantize_to_step(
        Decimal(found["items"][0]["bid"]) * Decimal("0.97"), Decimal(terms["tick_size"]),
        Rounding.FLOOR,
    )  # fmt: skip

    async def one(account: str) -> float:
        order = await platform.call(
            "submitOrder", ws.manager,
            json=await small_order(
                platform, ws, account_id=account, type="LIMIT", limit_price=str(far_below)
            ),
        )  # fmt: skip
        assert order["state"] == "WORKING", order
        await asyncio.sleep(chance.random())
        halt = await platform.call(
            "createHalt", ws.officer,
            json={"scope": "ACCOUNT", "scope_id": account, "reason": "Acceptance test"},
        )  # fmt: skip
        stored = time.perf_counter()
        async with asyncio.timeout(30):
            while order["order_id"] not in asked:
                await asyncio.sleep(0.005)
            lift = {"approval_note": "Checked.", "reconciliation_confirmed": True}
            while not (
                await platform.ask("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=lift)
            ).is_success:
                await asyncio.sleep(0.1)
        return asked[order["order_id"]] - stored

    async def measure() -> list[float]:
        async def ten(account: str) -> list[float]:
            return [await one(account) for _ in range(10)]

        return [t for part in await asyncio.gather(*(ten(a) for a in accounts)) for t in part]

    running = FastAPI()
    attach_worker(running, platform.oms)
    async with running.router.lifespan_context(running):
        await meets(1.0, 0.99, measure)


@pytest.mark.req("V3-17.05")
@pytest.mark.scenario("AT-10.11")
async def test_reading_takes_at_most_300_ms(busy: Any, platform: Any) -> None:
    """Every read operation the services have, asked again twenty times by the person who
    asked it first: for each of them 95 of 100 answers come within 300 ms."""
    ws = busy
    people = [ws.manager, ws.officer, ws.admin]
    reads = {
        s.operation.operation_id: s
        for s in ws.sent
        if s.operation.method == "GET" and not s.operation.internal
    }
    slow, unread = {}, []
    for name, sent in sorted(reads.items()):
        for person in people:
            if (await platform.send(sent, person)).is_success:
                break
        else:
            unread.append(name)
            continue
        for _ in range(ROUNDS):
            taken = []
            for _ in range(20):
                started = time.perf_counter()
                assert (await platform.send(sent, person)).is_success
                taken.append(time.perf_counter() - started)
            if (worst := percentile(taken, 0.95)) <= 0.300:
                slow.pop(name, None)
                break
            slow[name] = round(worst * 1000)
    assert not slow and not unread
    assert len(reads) > 40
