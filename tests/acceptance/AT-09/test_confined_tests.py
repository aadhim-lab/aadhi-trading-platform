"""AT-09.13: a strategy is tested where nothing else is in reach (ADR 0061).

The test looks at the processes from the outside, as Linux reports them, while a backtest
asked for through the API is running.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from aadhi_research.backtest import confined
from aadhi_sdk.sandbox import Limits, Sandbox

from .test_strategy_sandbox import backtested

pytestmark = [
    pytest.mark.at("AT-09"),
    pytest.mark.scenario("AT-09.13"),
    pytest.mark.req("V3-08.03"),
]


def status(pid: int) -> dict[str, str]:
    try:
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return {}
    return {name: value.strip() for name, _, value in (line.partition(":") for line in lines)}


def children(pid: int) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and status(int(entry.name)).get("PPid") == str(pid):
            found.append(int(entry.name))
    return found


async def ready_strategy(platform: Any, ws: Any) -> str:
    templates = (await platform.call("listStrategyTemplates", ws.manager))["items"]
    spec = next(t for t in templates if t["kind"] == "TREND_FOLLOWING")["spec"]
    made = await platform.call(
        "createStrategy", ws.manager,
        json={"name": "Confined", "kind": "TREND_FOLLOWING", "spec": spec},
    )  # fmt: skip
    version = await platform.call(
        "createStrategyVersion", ws.manager, strategy_id=made["strategy_id"], json={"spec": spec}
    )
    return str(version["strategy_version_id"])


async def test_a_backtest_runs_where_it_can_only_calculate(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a backtest runs, its process is a child of a starter that has no variables. Linux reports for it that a system call filter is on, that it can gain no privilege and that it has one thread. The starter has no connection but the one to the service. When the backtest is over its process is gone, and the next one has another."""
    box = Sandbox("aadhi_research.backtest.confined:work", confined.LIMITS)
    monkeypatch.setattr(confined, "_box", box)
    version = await ready_strategy(platform, organisation)
    seen: dict[int, dict[str, str]] = {}
    over = asyncio.Event()

    async def watch() -> None:
        while not over.is_set():
            if box._starter is not None:
                for pid in children(box._starter.pid):
                    now = status(pid)
                    # A copy just made still has to give everything up; it has read nothing.
                    if now.get("Seccomp") == "2" or pid not in seen:
                        seen[pid] = now
            await asyncio.sleep(0.002)

    watching = asyncio.create_task(watch())
    try:
        results = [await backtested(platform, organisation, version) for _ in range(2)]
        assert [r["status"] for r in results] == ["SUCCEEDED"] * 2, results
        assert results[0]["result_hash"] == results[1]["result_hash"]
        assert box._starter is not None
        starter = Path(f"/proc/{box._starter.pid}")
        assert (starter / "environ").read_bytes() == b""
        links = [os.readlink(link) for link in (starter / "fd").iterdir()]
        assert len([link for link in links if link.startswith("socket:")]) == 1, links
        assert not children(box._starter.pid), "a worker outlived its job"
    finally:
        over.set()
        await watching
        box.close()

    assert len(seen) == 2, "one process for each backtest"
    for worker in seen.values():
        assert worker["Seccomp"] == "2", "a system call filter is on"
        assert worker["NoNewPrivs"] == "1"
        assert worker["Threads"] == "1"


async def test_a_backtest_that_needs_too_much_is_stopped_alone(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With next to no memory allowed, a backtest ends as failed and says in plain words what to change. The service goes on, and with the usual limits the same backtest succeeds."""
    version = await ready_strategy(platform, organisation)
    box = Sandbox("aadhi_research.backtest.confined:work", Limits(memory_mb=1))
    with monkeypatch.context() as tight:
        tight.setattr(confined, "_box", box)
        stopped = await backtested(platform, organisation, version)
    box.close()
    assert stopped["status"] == "FAILED", stopped
    assert "more memory than one test may use" in stopped["failure_reason"]
    assert (await backtested(platform, organisation, version))["status"] == "SUCCEEDED"
