"""One evidence record per test.

Version 3.0 section 33.2 asks that each test records requirement, build, environment,
expected and actual result, reviewer and evidence hash. The reviewer is empty here by
design: a test run is internal evidence, and only a person outside the build can review it.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from aadhi_sdk import canonical

PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
OUTCOMES = (PASSED, FAILED, SKIPPED)
"""`skipped` covers every test that did not run to a verdict, expected failures included.
Only `passed` is evidence."""


@dataclass(frozen=True)
class Build:
    commit: str
    dirty: bool
    branch: str
    ci_run: str

    @classmethod
    def current(cls, repo: Path) -> Build:
        def git(*args: str) -> str:
            done = subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=repo, capture_output=True, text=True, check=False,
            )  # fmt: skip
            return done.stdout.strip()

        run = os.environ.get("GITHUB_RUN_ID", "")
        server, repository = (
            os.environ.get("GITHUB_SERVER_URL"),
            os.environ.get("GITHUB_REPOSITORY"),
        )
        if run and server and repository:
            run = f"{server}/{repository}/actions/runs/{run}"
        return cls(
            commit=os.environ.get("GITHUB_SHA") or git("rev-parse", "HEAD"),
            dirty=bool(git("status", "--porcelain")),
            branch=os.environ.get("GITHUB_HEAD_REF")
            or os.environ.get("GITHUB_REF_NAME")
            or git("rev-parse", "--abbrev-ref", "HEAD"),
            ci_run=run,
        )


def environment(runner: str) -> dict[str, str]:
    return {
        "runner": runner,
        "python": platform.python_version(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "ci": "true" if os.environ.get("CI") else "false",
    }


@dataclass(frozen=True)
class Record:
    test: str
    """Where the test is: a pytest node ID, or `suite::name` for the other runners."""
    requirements: tuple[str, ...]
    groups: tuple[str, ...]
    scenarios: tuple[str, ...]
    expected: str
    """What the test expects, in words: its docstring, or its name."""
    actual: str
    """`passed`, `failed` or `skipped`."""
    detail: str
    """Why it failed or did not run. Empty for a pass."""
    acceptance: bool
    """True for a test under `tests/acceptance/` or a client test that names a scenario."""
    build: Build
    environment: dict[str, str]
    reviewer: str = ""
    hash: str = field(default="")

    def body(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("hash")
        return data

    def sealed(self) -> Record:
        return Record(**{**self.__dict__, "hash": canonical.sha256_hex(self.body())})

    def verify(self) -> bool:
        return bool(self.hash) and self.hash == canonical.sha256_hex(self.body())

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Record:
        return cls(
            **{
                **data,
                "requirements": tuple(data["requirements"]),
                "groups": tuple(data["groups"]),
                "scenarios": tuple(data["scenarios"]),
                "build": Build(**data["build"]),
            }
        )
