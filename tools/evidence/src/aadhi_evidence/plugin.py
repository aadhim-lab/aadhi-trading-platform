"""pytest plugin: checks every evidence link while collecting and records one result per test.

Loaded for the whole repository by the root `conftest.py`. Two markers exist everywhere:

    @pytest.mark.req("V3-11.03")     the requirements a test is evidence for
    @pytest.mark.at("AT-06")         the acceptance groups it supports

Acceptance tests live in `tests/acceptance/AT-NN/` and name the scenario they prove:

    @pytest.mark.scenario("AT-06.01")
    @pytest.mark.req("V3-11.03")
    def test_concurrent_reservations_never_overspend(): ...

Rules checked at collection, so a broken link stops the run instead of producing evidence:

- every ID exists in the tracker or in the group's `scenarios.yaml`;
- an acceptance test names at least one scenario of its own folder's group and at least one
  requirement;
- a scenario marked `external` has no test: people or partners must supply that evidence;
- `scenario` is used only under `tests/acceptance/`;
- an acceptance test is never skipped or expected to fail.

`--evidence-out FILE` writes the records of the run.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from aadhi_evidence import records, tracker

FORBIDDEN_ON_ACCEPTANCE = ("skip", "skipif", "xfail")
_LINKS = pytest.StashKey[dict[str, Any]]()
_RESULTS = pytest.StashKey[dict[str, dict[str, Any]]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("evidence").addoption(
        "--evidence-out",
        metavar="FILE",
        default=None,
        help="write one evidence record per test to FILE (JSON)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "scenario(*ids): acceptance scenarios this test proves (tests/acceptance/AT-NN/scenarios.yaml)",
    )
    config.stash[_RESULTS] = {}


def _ids(item: pytest.Item, marker: str) -> tuple[str, ...]:
    found: list[str] = []
    for mark in item.iter_markers(marker):
        found.extend(str(arg) for arg in mark.args)
    return tuple(dict.fromkeys(found))


def acceptance_group(path: Path, acceptance: Path = tracker.ACCEPTANCE) -> str | None:
    """The group whose folder holds this file, or None when it is not an acceptance test."""
    try:
        first = path.resolve().relative_to(acceptance.resolve()).parts[0]
    except (ValueError, IndexError):
        return None
    return first if tracker.GROUP_ID.fullmatch(first) else None


def link_problems(
    *,
    where: str,
    group: str | None,
    requirements: tuple[str, ...],
    groups: tuple[str, ...],
    scenarios: tuple[str, ...],
    markers: set[str],
    known: tracker.Tracker,
) -> list[str]:
    """Everything wrong with one test's evidence links. Empty when they are sound."""
    problems: list[str] = []
    problems += [
        f"{where}: unknown requirement {r}" for r in requirements if r not in known.requirements
    ]
    problems += [f"{where}: unknown acceptance group {g}" for g in groups if g not in known.groups]
    declared = known.scenarios
    for scenario in scenarios:
        if scenario not in declared:
            problems.append(f"{where}: unknown scenario {scenario}")
        elif declared[scenario].evidence == tracker.EXTERNAL:
            problems.append(
                f"{where}: {scenario} needs outside evidence ({declared[scenario].needs}); "
                "an automated test cannot stand in for it"
            )
    if group is None:
        if scenarios:
            problems.append(f"{where}: scenario markers belong in tests/acceptance/AT-NN/ only")
        return problems
    if not scenarios:
        problems.append(f"{where}: an acceptance test must name the scenario it proves")
    problems += [
        f"{where}: {s} is not a scenario of {group}, the group of this folder"
        for s in scenarios
        if not s.startswith(f"{group}.")
    ]
    if not requirements:
        problems.append(f"{where}: an acceptance test must name the requirements it proves")
    problems += [
        f"{where}: an acceptance test may not be marked {name}"
        for name in FORBIDDEN_ON_ACCEPTANCE
        if name in markers
    ]
    return problems


def _expected(item: pytest.Item) -> str:
    doc = inspect.getdoc(getattr(item, "function", None)) or ""
    first = doc.split("\n\n")[0].replace("\n", " ").strip()
    return first or item.name.removeprefix("test_").replace("_", " ")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    known = tracker.repository_tracker()
    problems: list[str] = []
    for item in items:
        group = acceptance_group(Path(str(item.path)))
        if group is not None:
            item.add_marker(pytest.mark.at(group))
        links: dict[str, Any] = {
            "requirements": _ids(item, "req"),
            "groups": _ids(item, "at"),
            "scenarios": _ids(item, "scenario"),
            "acceptance": group is not None,
            "expected": _expected(item),
        }
        item.stash[_LINKS] = links
        problems += link_problems(
            where=item.nodeid,
            group=group,
            requirements=links["requirements"],
            groups=links["groups"],
            scenarios=links["scenarios"],
            markers={mark.name for mark in item.iter_markers()},
            known=known,
        )
    if problems:
        raise pytest.UsageError(
            "evidence links are broken:\n  " + "\n  ".join(sorted(set(problems)))
        )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    outcome = yield
    report = outcome.get_result()
    results = item.config.stash[_RESULTS]
    entry = results.setdefault(
        item.nodeid, {"links": item.stash.get(_LINKS, None), "actual": None, "detail": ""}
    )
    expected_failure = hasattr(report, "wasxfail")
    if report.failed:
        entry["actual"] = records.FAILED
        entry["detail"] = f"{report.when}: {call.excinfo.exconly() if call.excinfo else 'failed'}"[
            :500
        ]
    elif entry["actual"] == records.FAILED:
        return
    elif report.skipped or expected_failure:
        entry["actual"] = records.SKIPPED
        reason = getattr(report, "wasxfail", "") or (
            report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        )
        entry["detail"] = f"did not run to a verdict: {reason}"[:500]
    elif report.when == "call" and entry["actual"] is None:
        entry["actual"] = records.PASSED


def collected_records(config: pytest.Config) -> list[records.Record]:
    build = records.Build.current(tracker.REPO)
    env = records.environment("pytest")
    out: list[records.Record] = []
    for nodeid, entry in sorted(config.stash[_RESULTS].items()):
        links = entry["links"]
        if links is None or entry["actual"] is None:
            continue
        out.append(
            records.Record(
                test=nodeid,
                requirements=links["requirements"],
                groups=links["groups"],
                scenarios=links["scenarios"],
                expected=links["expected"],
                actual=entry["actual"],
                detail=entry["detail"],
                acceptance=links["acceptance"],
                build=build,
                environment=env,
            ).sealed()
        )
    return out


def pytest_sessionfinish(session: pytest.Session) -> None:
    target = session.config.getoption("--evidence-out")
    if not target:
        return
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "schema": 1,
        "runner": "pytest",
        "records": [record.to_json() for record in collected_records(session.config)],
    }
    path.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")
