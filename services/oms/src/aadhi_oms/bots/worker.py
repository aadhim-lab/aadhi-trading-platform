"""The scheduler: finds the bots that are due and runs one pass for each.

It has no tenant of its own. It may read which bots are due (``worker_read`` in
``migrations/0002_bots.sql``); every pass then runs inside the bot's tenant. A bot is
claimed with a row lock and a lease, so two schedulers never run the same bot at once, and
bots run whether or not any app is open.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import FastAPI

from aadhi_oms.bots import track
from aadhi_oms.bots.core import Bots

__all__ = ["attach_scheduler", "due", "pump"]

log = logging.getLogger("aadhi.oms.bots")
BATCH = 100


async def due(bots: Bots) -> list[tuple[str, str]]:
    """Running bots whose time has come, and stopped bots that still have orders out or hold
    a future or option that has ended."""
    async with bots.oms.db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.oms_worker', 'on', true)")
        cursor = await conn.execute(
            """
            SELECT tenant_id, bot_id FROM bots
            WHERE (next_run_at IS NULL OR next_run_at <= %s)
              AND (state = 'RUNNING' OR book -> 'working' <> '{}'::jsonb
                   OR EXISTS (SELECT 1 FROM jsonb_each(coalesce(book -> 'contracts', '{}'::jsonb)) c
                               WHERE (c.value ->> 'expiry')::timestamptz <= %s))
            ORDER BY next_run_at NULLS FIRST LIMIT %s
            """,
            [bots.clock(), bots.clock(), BATCH],
        )
        return [(r["tenant_id"], r["bot_id"]) for r in await cursor.fetchall()]


async def pump(bots: Bots) -> dict[str, str]:
    """One round. A bot that fails does not stop the others."""
    if bots.oms.database is None:
        return {}
    results: dict[str, str] = {}
    for tenant_id, bot_id in await due(bots):
        try:
            results[bot_id] = await bots.tick(tenant_id, bot_id)
        except Exception:
            log.exception("bot %s: the scheduler could not run it", bot_id)
            results[bot_id] = "FAILED"
    return results


# How long shutdown waits for signals that are on their way to research.
LAST_SIGNALS_SECONDS = 5.0


def attach_scheduler(app: FastAPI, bots: Bots, *, interval_seconds: float = 1.0) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def run() -> None:
        while True:
            try:
                # The process that looks after the orders runs the bots too, and only once it
                # has made sure of the orders it took over.
                if bots.oms.leader is None or bots.oms.leader.active:
                    await pump(bots)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("bot scheduler round failed")
            await asyncio.sleep(interval_seconds)

    async def measure() -> None:
        """Keeps the track record. On its own, so that it never holds up a bot."""
        while True:
            await asyncio.sleep(track.FIRST_LOOK_SECONDS)
            while bots.oms.leader is not None and not bots.oms.leader.active:
                await asyncio.sleep(track.FIRST_LOOK_SECONDS)
            try:
                await track.measure(bots)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("measuring the bots failed")
            await asyncio.sleep(track.EVERY.total_seconds())

    async def start() -> None:
        tasks.append(asyncio.create_task(run()))
        tasks.append(asyncio.create_task(measure()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Signals already on their way are given a moment to arrive, not cut off.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(bots.told(), timeout=LAST_SIGNALS_SECONDS)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
