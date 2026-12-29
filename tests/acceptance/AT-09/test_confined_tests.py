"""AT-09.13 and AT-09.14: a strategy is tested where nothing else is in reach (ADR 0061), and
only as it was signed (ADR 0062).

The first test looks at the processes from the outside, as Linux reports them, while a backtest
asked for through the API is running.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from aadhi_passport import chain
from aadhi_passport.keys import KeyRing, b64url_decode
from aadhi_research.backtest import confined
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.sandbox import Limits, Sandbox

from .test_strategy_sandbox import backtested

pytestmark = [
    pytest.mark.at("AT-09"),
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


@pytest.mark.scenario("AT-09.13")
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


@pytest.mark.scenario("AT-09.13")
async def test_a_backtest_that_needs_too_much_is_stopped_alone(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With next to no memory allowed, a backtest ends as failed and says in plain words what to change. The service goes on, and with the usual limits the same backtest succeeds."""
    # Seven years need more than 8 MB. The limit counts what a worker asks for on top of what
    # it starts with, and in that there can be room enough for a test of a few months.
    long = "2018-01-02"
    version = await ready_strategy(platform, organisation)
    box = Sandbox("aadhi_research.backtest.confined:work", Limits(memory_mb=1))
    with monkeypatch.context() as tight:
        tight.setattr(confined, "_box", box)
        stopped = await backtested(platform, organisation, version, long)
    box.close()
    assert stopped["status"] == "FAILED", stopped
    assert "more memory than one test may use" in stopped["failure_reason"]
    assert (await backtested(platform, organisation, version, long))["status"] == "SUCCEEDED"


@pytest.mark.scenario("AT-09.14")
async def test_only_the_rules_that_were_signed_are_tested(platform: Any, organisation: Any) -> None:
    """Saving a version puts its signed record in the Passport service, and the published keys verify it. Then somebody with the research database changes the rules of the version and their hash with them. A backtest of the version now fails, says that these are not the rules that were signed, and has no result. With the rules put back it succeeds, and saving the changed rules as a new version works too."""
    ws = organisation
    version = await ready_strategy(platform, ws)
    held = await platform.call("getStrategyVersion", ws.manager, strategy_version_id=version)

    [(text,)] = platform.sql(
        "SELECT event FROM passport.passport_events WHERE tenant_id = %s AND decision_id = %s",
        [ws.tenant_id, version],
    )
    record = json.loads(text)
    assert record["payload"]["spec_hash"] == held["version"]["spec_hash"]
    assert record["payload"]["created_by"] == held["version"]["created_by"]
    keys = KeyRing.from_wire(await platform.call("listPassportKeys", None))
    key = keys.get(record["signing_key_id"])
    assert key is not None
    assert key.verify(b64url_decode(record["signature"]), chain.event_signing_bytes(record))

    assert (await backtested(platform, ws, version))["status"] == "SUCCEEDED"

    where = [ws.tenant_id, held["strategy_id"]]
    [(kept,)] = platform.sql(
        "SELECT record FROM research.strategies WHERE tenant_id = %s AND strategy_id = %s", where
    )
    changed = json.loads(kept)
    rules = changed["versions"][-1]
    rules["spec"]["risk"]["stop_loss_pct"] = "49"
    rules["spec_hash"] = sha256_hex(rules["spec"])
    write = "UPDATE research.strategies SET record = %s WHERE tenant_id = %s AND strategy_id = %s"
    platform.sql(write, [json.dumps(changed), *where])
    refused = await backtested(platform, ws, version)
    assert refused["status"] == "FAILED", refused
    assert "not the rules that were signed" in refused["failure_reason"]
    assert refused["in_sample"] is None and refused["result_hash"] is None

    platform.sql(write, [kept, *where])
    assert (await backtested(platform, ws, version))["status"] == "SUCCEEDED"
    again = await platform.call(
        "createStrategyVersion", ws.manager, strategy_id=held["strategy_id"],
        json={"spec": rules["spec"]},
    )  # fmt: skip
    assert (await backtested(platform, ws, again["strategy_version_id"]))["status"] == "SUCCEEDED"
