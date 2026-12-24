"""The daily checker of guided starts: finds the plans whose bot is due and checks each.

It has no tenant of its own. It may read which plans are due (``worker_read`` in
``migrations/0009_guided_watch.sql``); every check then runs inside the plan's tenant. It
controls no bot. When the reasons of a suggestion end it stores an event, and the bots
service decides what to do with it.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI

from aadhi_research.guided.service import GuidedStartService

__all__ = ["attach_checker", "pump"]

log = logging.getLogger("aadhi.research.guided")


async def pump(service: GuidedStartService) -> dict[str, str]:
    """One round. A plan that fails does not stop the others."""
    results: dict[str, str] = {}
    for tenant_id, guided_start_id in await service.due():
        try:
            results[guided_start_id] = await service.check(tenant_id, guided_start_id)
        except Exception:
            log.exception("guided start %s: the check failed", guided_start_id)
            results[guided_start_id] = "FAILED"
    return results


def attach_checker(app: FastAPI, service: GuidedStartService, *, interval_seconds: float = 300.0) -> None:  # fmt: skip
    tasks: list[asyncio.Task[None]] = []

    async def run() -> None:
        while True:
            try:
                await pump(service)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("guided start checker round failed")
            await asyncio.sleep(interval_seconds)

    async def start() -> None:
        tasks.append(asyncio.create_task(run()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
