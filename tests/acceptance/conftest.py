"""Shared fixtures for the acceptance tests.

The evidence rules themselves (which markers an acceptance test needs, what counts as
evidence) are enforced by the `aadhi_evidence` pytest plugin in `tools/evidence`.
"""

from __future__ import annotations

import importlib
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from aadhi_contracts import operations
from aadhi_evidence import records, tracker
from fastapi import FastAPI
from fastapi.testclient import TestClient

SERVICES = sorted({operation.owner for operation in operations.OPERATIONS})


@pytest.fixture(scope="session")
def service_names() -> list[str]:
    """Every service that owns part of the contract."""
    return SERVICES


@pytest.fixture
def service_app() -> Callable[[str], FastAPI]:
    """Build a service's real application, as it is deployed, by its folder name."""

    def build(name: str) -> FastAPI:
        app: FastAPI = importlib.import_module(f"aadhi_{name}.main").create_app()
        return app

    return build


@pytest.fixture
def service_client(service_app: Callable[[str], FastAPI]) -> Callable[[str], TestClient]:
    def build(name: str) -> TestClient:
        return TestClient(service_app(name), raise_server_exceptions=False)

    return build


@pytest.fixture
def tracker_copy(tmp_path: Path) -> Path:
    """A private copy of the tracker export that a test may edit."""
    target = tmp_path / "tracker"
    shutil.copytree(tracker.TRACKER, target)
    return target


@pytest.fixture
def make_record() -> Callable[..., records.Record]:
    """Build one sealed evidence record, as the test run of a build would write it."""

    def build(
        test: str = "tests/acceptance/AT-32/test_x.py::test_y",
        *,
        requirements: tuple[str, ...] = (),
        scenarios: tuple[str, ...] = (),
        actual: str = records.PASSED,
        acceptance: bool = False,
    ) -> records.Record:
        return records.Record(
            test=test,
            requirements=requirements,
            groups=tuple(dict.fromkeys(s[:5] for s in scenarios)),
            scenarios=scenarios,
            expected="what the test expects",
            actual=actual,
            detail="" if actual == records.PASSED else "reason",
            acceptance=acceptance,
            build=records.Build(commit="0" * 40, dirty=False, branch="main", ci_run=""),
            environment=records.environment("pytest"),
        ).sealed()

    return build
