"""AT-09, known vulnerabilities in what other people wrote."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-09")

VULNERABLE = """version = 1
requires-python = ">=3.12"

[[package]]
name = "jinja2"
version = "2.4.1"
source = { registry = "https://pypi.org/simple" }
"""


@pytest.mark.scenario("AT-09.06")
@pytest.mark.req("V3-16.03")
def test_no_package_has_a_known_high_or_critical_vulnerability(vulnerability_scan: Any) -> None:
    """Every package of the three lock files (Python, web and phone, development tools included) is compared with the databases of known vulnerabilities, downloaded for this run. None is high or critical. If this fails, update the package it names; `make vulnerabilities` shows the list."""
    assert [str(f) for f in vulnerability_scan.scan(vulnerability_scan.LOCK_FILES) if f.refused] == []  # fmt: skip


@pytest.mark.scenario("AT-09.06")
@pytest.mark.req("V3-16.03")
def test_the_scan_finds_a_planted_package_and_never_passes_without_looking(
    vulnerability_scan: Any, tmp_path: Path
) -> None:
    """An old package with well-known holes is found and refused. A lock file that is empty or absent is an error and not a clean result."""
    planted = tmp_path / "uv.lock"
    planted.write_text(VULNERABLE)
    refused = [f for f in vulnerability_scan.scan([planted]) if f.refused]
    assert {(f.package, f.version) for f in refused} == {("jinja2", "2.4.1")}

    planted.write_text("version = 1\n")
    with pytest.raises(RuntimeError, match=r"read no packages|did not run"):
        vulnerability_scan.scan([planted])
    with pytest.raises(RuntimeError, match=r"read no packages|did not run"):
        vulnerability_scan.scan([tmp_path / "absent" / "uv.lock"])
