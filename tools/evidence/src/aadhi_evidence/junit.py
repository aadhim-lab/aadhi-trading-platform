"""Results from the web and mobile test runners.

Vitest and Playwright write JUnit XML (``read``). A test links itself to the tracker by
putting the IDs in its name, or in the name of the block around it, in square or round
brackets. An ID outside brackets is only text:

    test("[AT-02.03] [V3-03.07] a paper order placed on the web shows as simulated", ...)
    describe("home screen (V3-03.13)", ...)

A test that names a scenario is an acceptance test. IDs are checked against the tracker in
the same way as the pytest markers.

Flutter writes one JSON event a line (``flutter test --machine``, ``read_flutter``). Its
tests carry the IDs in front of their names or of the group around them, without brackets
(``V3-04.13: a stored session is sent as a bearer token``), so there every ID in a name counts.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aadhi_evidence import records, tracker
from aadhi_evidence.plugin import link_problems

_ID = r"(?:V3-\d{2}\.\d{2}|AT-\d{2}(?:\.\d{2})?)"
ID = re.compile(rf"\b{_ID}\b")
TAG = re.compile(rf"\[{_ID}\]")
BRACKETED = re.compile(r"\[([^\[\]()]*)\]|\(([^\[\]()]*)\)")


class JUnitError(ValueError):
    """A results file names IDs that do not exist, or cannot be read."""


@dataclass(frozen=True)
class Case:
    """One test as its runner reports it."""

    suite: str
    name: str
    actual: str
    detail: str


def read(
    path: Path, runner: str, known: tracker.Tracker, build: records.Build
) -> list[records.Record]:
    try:
        root = ET.parse(path).getroot()  # noqa: S314
    except ET.ParseError as error:
        raise JUnitError(f"{path}: not a JUnit XML file ({error})") from error
    cases = []
    for case in root.iter("testcase"):
        failure = case.find("failure") if case.find("failure") is not None else case.find("error")
        skipped = case.find("skipped")
        if failure is not None:
            actual = records.FAILED
            detail = (failure.get("message") or failure.text or "failed").strip()[:500]
        elif skipped is not None:
            actual = records.SKIPPED
            detail = f"did not run to a verdict: {skipped.get('message') or ''}".strip()
        else:
            actual, detail = records.PASSED, ""
        suite = case.get("classname") or case.get("file") or path.stem
        cases.append(Case(suite, case.get("name") or "", actual, detail))
    return _records(cases, runner, known, build, _bracketed)


def read_promised(
    path: Path, runner: str, known: tracker.Tracker, build: records.Build
) -> list[records.Record]:
    """What a check that only the pipeline can run says it proves: the lines ``proven "..."``
    of its script. Nothing ran, so this only fills in the tracker. The pipeline reads the
    results of the real run and refuses a tracker that says more."""
    names = re.findall(r'^\s*proven "([^"]+)"$', path.read_text(encoding="utf-8"), re.M)
    if not names:
        raise JUnitError(f"{path}: has no line that says what it proves")
    cases = [Case(path.stem, name, records.PASSED, "") for name in names]
    return _records(cases, runner, known, build, _bracketed)


def read_flutter(
    path: Path, runner: str, known: tracker.Tracker, build: records.Build
) -> list[records.Record]:
    """The events of ``flutter test --machine``. A run that did not end is refused, because
    the tests that never started would be missing without a word. A test that started and has
    no result is a failure."""
    suites: dict[int, str] = {}
    tests: dict[int, tuple[str, str]] = {}
    results: dict[int, Case | None] = {}
    errors: dict[int, str] = {}
    ended = False
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the tool prints a few lines of its own
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "suite":
            suites[event["suite"]["id"]] = Path(event["suite"]["path"]).name
        elif kind == "testStart":
            test = event["test"]
            tests[test["id"]] = (suites.get(test["suiteID"], path.stem), test["name"])
        elif kind == "error":
            errors.setdefault(event["testID"], str(event.get("error", "")).strip()[:500])
        elif kind == "testDone":
            number = event["testID"]
            suite, name = tests[number]
            if event["result"] != "success":
                results[number] = Case(
                    suite, name, records.FAILED, errors.get(number) or str(event["result"])
                )
            elif event["hidden"]:
                results[number] = None  # loading a file, not a test
            elif event["skipped"]:
                results[number] = Case(suite, name, records.SKIPPED, "did not run to a verdict:")
            else:
                results[number] = Case(suite, name, records.PASSED, "")
        elif kind == "done":
            ended = True
    if not ended:
        raise JUnitError(f"{path}: not the events of a finished Flutter test run")
    cases = [
        results.get(number, Case(suite, name, records.FAILED, "the test never finished"))
        for number, (suite, name) in tests.items()
    ]
    return _records([c for c in cases if c is not None], runner, known, build, ID.findall)


def _bracketed(name: str) -> list[str]:
    return [i for part in BRACKETED.findall(name) for i in ID.findall(" ".join(part))]


def _records(
    cases: list[Case], runner: str, known: tracker.Tracker, build: records.Build,
    ids: Callable[[str], list[str]],
) -> list[records.Record]:  # fmt: skip
    env = records.environment(runner)
    out: list[records.Record] = []
    problems: list[str] = []
    for case in cases:
        name = case.name
        tags = tuple(dict.fromkeys(ids(name)))
        requirements = tuple(t for t in tags if t.startswith("V3-"))
        scenarios = tuple(t for t in tags if tracker.SCENARIO_ID.fullmatch(t))
        groups = tuple(
            dict.fromkeys(
                [t for t in tags if tracker.GROUP_ID.fullmatch(t)] + [s[:5] for s in scenarios]
            )
        )
        where = f"{runner}:{case.suite}::{name}"
        if scenarios:
            for group in dict.fromkeys(s[:5] for s in scenarios):
                problems += link_problems(
                    where=where, group=group, requirements=requirements, groups=groups,
                    scenarios=tuple(s for s in scenarios if s.startswith(group)),
                    markers=set(), known=known,
                )  # fmt: skip
        else:
            problems += link_problems(
                where=where, group=None, requirements=requirements, groups=groups,
                scenarios=(), markers=set(), known=known,
            )  # fmt: skip
        out.append(
            records.Record(
                test=where,
                requirements=requirements,
                groups=groups,
                scenarios=scenarios,
                expected=TAG.sub("", name).strip(),
                actual=case.actual,
                detail=case.detail,
                acceptance=bool(scenarios),
                build=build,
                environment=env,
            ).sealed()
        )
    if problems:
        raise JUnitError("evidence links are broken:\n  " + "\n  ".join(sorted(set(problems))))
    return out
