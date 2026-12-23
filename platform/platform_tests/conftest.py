"""Tools the platform tests drive for real: the edge proxy, age and PostgreSQL.

On a developer machine a missing tool skips the tests that need it. The pipeline's Platform
job installs them all and sets ``AADHI_PLATFORM_TOOLS=required``, which turns a missing tool
into a failure, so these tests can never be skipped quietly where it counts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PLATFORM = REPO / "platform"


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
    """The edge proxy binary with the rate-limit module (``AADHI_CADDY`` or ``caddy``)."""
    binary = os.environ.get("AADHI_CADDY") or shutil.which("caddy")
    if not binary or not Path(binary).exists():
        missing("caddy")
    assert binary
    modules = subprocess.run(
        [binary, "list-modules"], capture_output=True, text=True, check=True
    ).stdout
    if "http.handlers.rate_limit" not in modules.split():
        missing("caddy with the rate-limit module")
    return binary
