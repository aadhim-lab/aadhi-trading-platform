"""Guard: folder ownership and the things every work package relies on stay in place."""

from __future__ import annotations

import csv
import re

import pytest
from aadhi_contracts import operations, topics

from ._files import REPO, read, rel, tracked_files

SERVICES = [
    "control",
    "data",
    "ingress",
    "ledger",
    "tca",
    "passport",
    "research",
    "replay",
    "risk",
    "oms",
    "assistant",
]
ADAPTERS = ["paper", "coindcx", "zerodha"]


def test_every_service_has_its_package_readme_and_contract_file() -> None:
    found = sorted(p.name for p in (REPO / "services").iterdir() if p.is_dir())
    assert found == sorted(SERVICES), "adding or removing a service needs a decision record"
    for name in SERVICES:
        base = REPO / "services" / name
        for required in ["README.md", "pyproject.toml", f"src/aadhi_{name}/main.py", "tests"]:
            assert (base / required).exists(), f"services/{name}/{required} is missing"
        assert (REPO / "packages/contracts/openapi" / f"{name}.yaml").exists()
        assert operations.owned_by(name), f"{name} owns no contract operation"


def test_every_adapter_has_its_package_and_readme() -> None:
    found = sorted(p.name for p in (REPO / "adapters").iterdir() if p.is_dir())
    assert set(ADAPTERS) <= set(found)
    for name in found:
        base = REPO / "adapters" / name
        assert (base / "README.md").exists() and (base / "pyproject.toml").exists()
        assert (base / "src" / f"aadhi_adapter_{name}" / "__init__.py").exists()


def test_generated_code_is_not_committed() -> None:
    generated = [
        rel(p) for p in tracked_files()
        if "/_generated/" in rel(p) or "/src/generated/" in rel(p) or rel(p).startswith("packages/contracts/dist/")
    ]  # fmt: skip
    assert not generated, f"generated files must not be committed: {generated}"


def test_ownership_table_covers_every_top_level_folder() -> None:
    text = read(REPO / "docs" / "OWNERSHIP.md")
    for folder in sorted(p for p in REPO.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if folder.name in {"node_modules"}:
            continue
        assert f"`{folder.name}/" in text, f"{folder.name}/ has no owner in docs/OWNERSHIP.md"
    for name in SERVICES:
        assert f"`services/{name}/`" in text
    for topic in topics.TOPICS.values():
        assert topic.owner in SERVICES


def test_requirement_tracker_is_present_and_test_markers_point_at_real_ids() -> None:
    with (REPO / "docs/tracker/requirements.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    ids = {row["ID"] for row in rows}
    assert len(rows) == len(ids) == 447, "the tracker holds all 447 Version 3.0 requirements"
    sections = {row["ID"].split(".")[0] for row in rows}
    assert {f"V3-{n:02d}" for n in range(1, 35)} <= sections, "all 34 sections are present"
    with (REPO / "docs/tracker/acceptance-tests.csv").open(encoding="utf-8") as handle:
        tests = {row["Test"] for row in csv.DictReader(handle)}
    assert tests == {f"AT-{n:02d}" for n in range(1, 33)}, (
        "all 32 acceptance-test groups are present"
    )

    marker = re.compile(r"pytest\.mark\.(req|at)\(([^)]*)\)")
    used: dict[str, set[str]] = {"req": set(), "at": set()}
    for path in tracked_files():
        if path.suffix == ".py":
            for kind, args in marker.findall(read(path)):
                used[kind] |= set(re.findall(r'"([^"]+)"', args))
    assert used["req"] <= ids, f"unknown requirement IDs in tests: {sorted(used['req'] - ids)}"
    assert used["at"] <= tests, f"unknown acceptance tests in tests: {sorted(used['at'] - tests)}"
    for operation in operations.OPERATIONS:
        assert set(operation.requirements) <= ids, operation.operation_id


@pytest.mark.parametrize("folder", [f"AT-{n:02d}" for n in range(1, 33)])
def test_one_acceptance_folder_per_group(folder: str) -> None:
    assert (REPO / "tests" / "acceptance" / folder / "README.md").exists()
