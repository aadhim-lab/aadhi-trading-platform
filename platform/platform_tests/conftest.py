"""Tools the platform tests drive for real: the edge proxy, age and PostgreSQL.

On a developer machine a missing tool skips the tests that need it. The pipeline's Platform
job installs them all and sets ``AADHI_PLATFORM_TOOLS=required``, which turns a missing tool
into a failure, so these tests can never be skipped quietly where it counts.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
PLATFORM = REPO / "platform"


def _harness() -> ModuleType:
    """``platform/edge/harness.py``. The folder is no package: Python has a ``platform``."""
    spec = importlib.util.spec_from_file_location("edge_harness", PLATFORM / "edge/harness.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass looks itself up there
    spec.loader.exec_module(module)
    return module


harness = _harness()


def missing(what: str) -> None:
    if os.environ.get("AADHI_PLATFORM_TOOLS") == "required":
        pytest.fail(f"{what} is required here and was not found")
    pytest.skip(f"{what} is not installed")


def tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        missing(name)
    assert found
    return found


@pytest.fixture(scope="session")
def caddy() -> str:
    """The edge proxy binary with the rate limiter and the firewall (``AADHI_CADDY`` or ``caddy``)."""
    binary = os.environ.get("AADHI_CADDY") or shutil.which("caddy")
    if not binary or not Path(binary).exists():
        missing("caddy")
    assert binary
    if lacking := harness.lacks(binary):
        missing(f"caddy with {', '.join(sorted(lacking))}")
    return binary
