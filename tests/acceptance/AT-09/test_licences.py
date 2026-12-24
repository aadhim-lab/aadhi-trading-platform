"""AT-09, what other people wrote: known, listed and allowed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]


def tool() -> Any:
    spec = importlib.util.spec_from_file_location("licences", REPO / "tools/licences.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["licences"] = module  # its dataclass looks itself up there
    spec.loader.exec_module(module)
    return module


@pytest.mark.at("AT-09")
@pytest.mark.req("V3-15.11")
@pytest.mark.scenario("AT-09.10")
def test_every_dependency_is_registered_with_a_licence_we_may_use() -> None:
    """The register names exactly the packages of the lock files and the container images,
    each with a licence that is permitted or was accepted by name with a reason. A package
    that is added, changed or has another licence is reported. If this fails after a change
    of dependencies, run `make licences`."""
    licences = tool()
    entries, used = licences.register(), licences.locked()
    assert licences.problems(entries, used) == []
    assert {e.ecosystem for e in entries} == {"python", "javascript", "dart", "image"}
    assert len(entries) > 500 and all(e.use in {"product", "development"} for e in entries)
    assert all(licences.REVIEWED.values())

    added = ("python", "something-new", "1.0")
    assert licences.problems(entries, used | {added}) == [
        "python something-new 1.0 is used and not in the register"
    ]
    first = entries[0]
    gone = f"{first.ecosystem} {first.name} {first.version}".strip()
    assert licences.problems(entries, used - {(first.ecosystem, first.name, first.version)}) == [
        f"{gone} is in the register and no longer used"
    ]
    for licence in ("GPL-3.0-only", "MIT AND GPL-3.0-only", "UNKNOWN", "LGPL-3.0-only"):
        changed = licences.Entry("python", "x", "1", licence, "product")
        found = licences.problems([*entries, changed], used | {("python", "x", "1")})
        assert len(found) == 1 and licence in found[0]
    assert licences.permitted(licences.Entry("python", "x", "1", "GPL-3.0-only OR MIT", "product"))
