"""Shared fixtures for the acceptance tests.

The evidence rules themselves (which markers an acceptance test needs, what counts as
evidence) are enforced by the `aadhi_evidence` pytest plugin in `tools/evidence`.
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import importlib.util
import os
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from aadhi_contracts import operations
from aadhi_evidence import records, tracker
from aadhi_sdk import testing
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import _browser, _phone
from ._books import Books
from ._platform import Platform, Workspace, migrated, running

Edge = Callable[..., AbstractContextManager[Any]]
SERVICES = sorted({operation.owner for operation in operations.OPERATIONS})


def _tool(name: str, folder: str = "tools") -> ModuleType:
    """A script of ``tools/``, which is a folder of scripts and not a package."""
    spec = importlib.util.spec_from_file_location(name, tracker.REPO / folder / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # its dataclass looks itself up there
    spec.loader.exec_module(module)
    return module


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Without Flutter on a developer's machine the tests that use the phone app are left out
    of the run, and without OSV-Scanner the tests that use that. The pipeline has both and always runs them, and those that need an emulator
    in the job that has one: elsewhere they would record something they did not show."""
    in_pipeline = bool(os.environ.get("CI"))
    unmet = set()
    if not _phone.flutter() and not in_pipeline:
        unmet |= {"phone", "emulated_phone", "installed_phone"}
    if not _tool("vulnerabilities").scanner() and not in_pipeline:
        unmet.add("vulnerability_scan")
    if in_pipeline and not _phone.device():
        unmet |= {"emulated_phone", "installed_phone"}
    if not _phone.device():
        unmet.add("on_a_device")
    left_out = [item for item in items if unmet & set(getattr(item, "fixturenames", ()))]
    if left_out:
        items[:] = [item for item in items if item not in left_out]
        config.hook.pytest_deselected(items=left_out)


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


@pytest.fixture(scope="session")
def platform_database() -> testing.TestDatabase:
    """One database with every service's tables, shared by the tests of a run. Each test
    works in workspaces of its own."""
    return asyncio.run(migrated(testing.postgres().create_database()))


@pytest.fixture
async def platform(
    platform_database: testing.TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Platform]:
    """All merged services running together (see ``_platform.py``)."""
    async with running(platform_database, monkeypatch) as started:
        yield started


@pytest.fixture
async def organisation(platform: Platform) -> Workspace:
    """An organisation with an administrator, a risk officer and a portfolio manager, who
    has a funded paper account with limits."""
    return await (await Workspace.create(platform)).open_accounts()


@pytest.fixture
async def busy(platform: Platform) -> Workspace:
    """An organisation that has used every operation the services implement."""
    return await (await Workspace.create(platform)).exercise()


@pytest.fixture(scope="session")
def web_app() -> Path:
    """The web app, built once for a run as its container image builds it."""
    return _browser.web_build()


@pytest.fixture(scope="session")
def edge() -> Edge | None:
    """Starts the edge proxy with its firewall in front of what a test runs. None where it is
    not installed, which the pipeline does not allow (``AADHI_PLATFORM_TOOLS``)."""
    harness = _tool("harness", "platform/edge")
    binary = os.environ.get("AADHI_CADDY") or shutil.which("caddy")
    if binary and not harness.lacks(binary):
        return functools.partial(harness.running, binary)
    assert os.environ.get("AADHI_PLATFORM_TOOLS") != "required", "the edge proxy is needed here"
    return None


@pytest.fixture
async def site(
    platform: Platform, web_app: Path, edge: Edge | None, tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[_browser.Site]:
    """The web app in a real browser, against the services of ``platform``, behind the edge
    proxy: a click its firewall would refuse on the server is refused here too."""
    guard = functools.partial(edge, tmp_path_factory.mktemp("edge")) if edge else None
    async with _browser.site(platform, web_app, guard) as opened:
        yield opened


@pytest.fixture
async def phone(site: _browser.Site) -> AsyncIterator[_phone.Phone]:
    """The phone app, against the same services as the web app of ``site``."""
    async with _phone.phone(site.platform, site.api) as started:
        yield started


@pytest.fixture
def emulated_phone(phone: _phone.Phone) -> _phone.Phone:
    """``phone`` for a scenario that names an emulator: the pipeline runs it on one, with
    ``AADHI_PHONE_DEVICE``. On a developer's machine it may run without."""
    return phone


@pytest.fixture
async def phone_line(platform: Platform) -> AsyncIterator[_phone.Line]:
    """The connection between the phone and the services, which a test can cut."""
    async with _browser.serving_api(platform) as api, _phone.line(api) as opened:
        yield opened


@pytest.fixture
async def installed_phone(
    platform: Platform, phone_line: _phone.Line, tmp_path: Path
) -> AsyncIterator[_phone.Installation]:
    """The app on a phone, to be opened, killed and upgraded, with ``phone_line`` as its
    connection. The pipeline runs it on an emulator, like ``emulated_phone``."""
    address = f"http://127.0.0.1:{phone_line.port}"
    async with _phone.installation(platform, address, tmp_path) as installed:
        yield installed


@pytest.fixture
def on_a_device() -> None:
    """For a test that looks into the phone itself. It is left out where there is none."""


@pytest.fixture
def ledger_books() -> type[Books]:
    """The ledger on its own from a stated moment (see ``_books.py``)."""
    return Books


@pytest.fixture(scope="session")
def vulnerability_scan() -> ModuleType:
    """``tools/vulnerabilities.py``, for the tests that need OSV-Scanner."""
    return _tool("vulnerabilities")
