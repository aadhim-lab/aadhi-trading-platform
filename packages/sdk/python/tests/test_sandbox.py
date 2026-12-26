"""A job runs in a process that can only calculate. Evidence for V3-08.03.

``sandbox_jobs.attempt`` tries one thing a calculation has no use for and says what Linux
answered. Every attempt is made outside the sandbox first, so that a refusal is the sandbox's
doing and not a mistake in the attempt.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from aadhi_sdk import sandbox as module
from aadhi_sdk.sandbox import Limits, Sandbox, SandboxError

sys.path.insert(0, str(Path(__file__).parent))
import sandbox_jobs as jobs

pytestmark = [pytest.mark.req("V3-08.03"), pytest.mark.at("AT-09")]

SECRET = "a-password-of-the-service"


class _Tested(Sandbox):
    """The starter ignores every variable and folder, so it is told where the test's jobs are."""

    def command(self) -> list[str]:
        python, *_, work, a, b, c, d = super().command()
        where = f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r}); "
        return [python, "-I", "-c", where + "from aadhi_sdk.sandbox import main; main(sys.argv[1:])", work, a, b, c, d]  # fmt: skip


type Make = Callable[..., Sandbox]


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[Make]:
    made: list[Sandbox] = []
    monkeypatch.setenv("AADHI_DATABASE_URL", SECRET)

    def make(function: str, limits: Limits | None = None) -> Sandbox:
        made.append(_Tested(f"sandbox_jobs:{function}", limits))
        return made[-1]

    yield make
    for each in made:
        each.close()


@pytest.fixture
def listening() -> Iterator[int]:
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


def test_a_worker_calculates_and_can_do_nothing_else(
    sandbox: Make, listening: int, tmp_path: Path
) -> None:
    box = sandbox("attempt")
    readable = tmp_path / "secret"
    readable.write_text(SECRET)
    given = {
        "read a file": str(readable), "write a file": str(tmp_path / "left-behind"),
        "connect": str(listening), "signal a process": str(os.getpid()),
    }  # fmt: skip
    for name in jobs.ATTEMPTS:
        job = json.dumps([name, given.get(name, "")]).encode()
        assert json.loads(jobs.attempt(job))[0] == "done", f"outside: {name}"
        (tmp_path / "left-behind").unlink(missing_ok=True)
        assert json.loads(box.run(job))[0] == "refused", f"inside: {name}"
    assert not (tmp_path / "left-behind").exists()


def test_a_worker_holds_no_password_and_no_open_file(sandbox: Make) -> None:
    held = json.loads(sandbox("surroundings").run(b""))
    assert SECRET not in json.dumps(held)
    assert not [name for name in held["variables"] if name.startswith("AADHI")]
    assert held["open"] == [0, 1, 2, 3], "nothing, nothing, nothing, and its own channel"


def test_a_worker_knows_nothing_of_the_jobs_before_it(sandbox: Make) -> None:
    box = sandbox("remember")
    assert [json.loads(box.run(job)) for job in (b"first", b"second")] == [["first"], ["second"]]


@pytest.mark.parametrize(
    ("job", "limits", "reason"),
    [
        (b"spin", Limits(cpu_seconds=1, wall_seconds=20), "TIME"),
        (b"spin", Limits(cpu_seconds=20, wall_seconds=1), "TIME"),
        (b"grow", Limits(memory_mb=64), "MEMORY"),
        (b"large", Limits(answer_mb=2), "SIZE"),
        (b"raise", Limits(), "CRASHED"),
        (b"crash", Limits(), "CRASHED"),
    ],
)
def test_a_job_that_goes_past_a_limit_is_ended_and_the_next_one_runs(
    sandbox: Make, job: bytes, limits: Limits, reason: str
) -> None:
    box = sandbox("misbehave", limits)
    started = time.monotonic()
    with pytest.raises(SandboxError) as ended:
        box.run(job)
    assert ended.value.reason == reason
    assert time.monotonic() - started < 10
    assert box.run(b"behave") == b"well"


def test_jobs_run_beside_each_other_and_each_gets_its_own_answer(sandbox: Make) -> None:
    box = sandbox("sums")
    answers: dict[int, bytes] = {}

    def ask(count: int) -> None:
        answers[count] = box.run(str(count).encode())

    threads = [threading.Thread(target=ask, args=(n * 1000,)) for n in range(1, 9)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert answers == {n: str(n * (n - 1) // 2).encode() for n in range(1000, 9000, 1000)}


def test_a_large_job_and_a_large_answer_arrive_whole(sandbox: Make) -> None:
    job = os.urandom(5_000_000)
    assert sandbox("echo").run(job) == job


def test_a_starter_that_was_stopped_is_started_again(sandbox: Make) -> None:
    box = sandbox("sums")
    assert box.run(b"10") == b"45"
    box.close()
    assert box.run(b"10") == b"45"
    assert box._starter is not None
    box._starter.kill()
    box._starter.wait()
    assert box.run(b"10") == b"45"


def test_without_the_filter_there_is_no_worker(
    sandbox: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A processor or a system whose calls are not listed here runs nothing."""
    box = sandbox("sums")
    monkeypatch.setattr(module.platform, "machine", lambda: "riscv64")
    with pytest.raises(SandboxError, match="UNAVAILABLE"):
        box.run(b"10")
