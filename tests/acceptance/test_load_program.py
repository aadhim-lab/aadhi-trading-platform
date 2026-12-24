"""The load test program itself, small and short, against the services in this process.

This shows that the program finds its way, measures everything and notices what is lost. Its
times mean nothing here, so none is a condition: AT-10.01 needs the run on the server."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from aadhi_control import cli as control_cli
from aadhi_oms.orders.worker import attach_worker
from aadhi_sdk.db import Database
from fastapi import FastAPI

from ._browser import serving_api

PROGRAM = Path(__file__).resolve().parents[2] / "tools/load/load_test.py"


async def run(platform: Any, *options: str) -> tuple[int, dict[str, Any], str]:
    email = f"load-{secrets.token_hex(4)}@example.com"
    db = Database(platform.database.service_dsn("control"), service="control", max_size=2)
    try:
        issued = await control_cli.create_workspace(
            db, name="Load test", kind="ORGANIZATION", admin_email=email,
            invitation_ttl_seconds=600,
        )  # fmt: skip
    finally:
        await db.close()

    async def clock() -> None:
        """The program makes its codes from the real time."""
        while True:
            platform.wall[0] = time.time()
            await asyncio.sleep(0.2)

    ticking = asyncio.create_task(clock())
    worker = FastAPI()
    attach_worker(worker, platform.oms)
    async with worker.router.lifespan_context(worker), serving_api(platform) as address:
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(PROGRAM), *options,
            env={**os.environ, "AADHI_LOAD_URL": address, "AADHI_LOAD_EMAIL": email,
                 "AADHI_LOAD_INVITATION": issued.invitation_token},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        out, told = await process.communicate()
    ticking.cancel()
    assert process.returncode is not None
    text = told.decode()
    assert out, text
    assert issued.invitation_token not in out.decode() + text
    return process.returncode, json.loads(out), text


async def test_the_load_test_measures_every_target_and_loses_nothing(platform: Any) -> None:
    _, report, told = await run(platform, "--people", "16", "--seconds", "15", "--orders", "1")
    assert report["stopped"] is None, told
    assert report["simulated"] is True
    assert report["failures"] == {}
    assert report["lost"] == [] and report["lost_or_doubled"]["met"]
    assert report["live_connections_dropped"]["met"]
    assert report["live_connections_dropped"]["count"] > 0, "no hint arrived"
    for name in ("risk_decision_p95_ms", "order_to_router_p95_ms", "halt_to_cancelled_p99_ms"):
        assert report[name]["count"] > 0 and report[name]["measured"] > 0, name
    assert len(report["read_p95_ms"]) >= 8


async def test_the_load_test_stops_itself_when_requests_fail(platform: Any) -> None:
    """The order manager is gone from the start of the measurement on."""

    async def lose_it() -> None:
        while not platform.sql("SELECT 1 FROM oms.orders LIMIT 1"):
            await asyncio.sleep(0.2)
        platform.down.add("oms")

    losing = asyncio.create_task(lose_it())
    try:
        code, report, _ = await run(platform, "--people", "16", "--seconds", "120", "--orders", "2")
    finally:
        losing.cancel()
        platform.down.discard("oms")
    assert code == 1 and report["met"] is False
    assert "requests failed" in report["stopped"]
    assert report["took_seconds"] < 110
