"""Results from the web and mobile test runners.

Vitest, Playwright and Flutter all write JUnit XML. A test links itself to the tracker by
putting the IDs in its name, or in the name of the block around it, in square or round
brackets. An ID outside brackets is only text:

    test("[AT-02.03] [V3-03.07] a paper order placed on the web shows as simulated", ...)
    describe("home screen (V3-03.13)", ...)

A test that names a scenario is an acceptance test. IDs are checked against the tracker in
the same way as the pytest markers.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from aadhi_evidence import records, tracker
from aadhi_evidence.plugin import link_problems

_ID = r"(?:V3-\d{2}\.\d{2}|AT-\d{2}(?:\.\d{2})?)"
ID = re.compile(rf"\b{_ID}\b")
TAG = re.compile(rf"\[{_ID}\]")
BRACKETED = re.compile(r"\[([^\[\]()]*)\]|\(([^\[\]()]*)\)")


class JUnitError(ValueError):
    """A results file names IDs that do not exist, or cannot be read."""


def read(
    path: Path, runner: str, known: tracker.Tracker, build: records.Build
) -> list[records.Record]:
    try:
        root = ET.parse(path).getroot()  # noqa: S314
    except ET.ParseError as error:
        raise JUnitError(f"{path}: not a JUnit XML file ({error})") from error
    env = records.environment(runner)
    out: list[records.Record] = []
    problems: list[str] = []
    for case in root.iter("testcase"):
        name = case.get("name") or ""
        suite = case.get("classname") or case.get("file") or path.stem
        tags = tuple(
            dict.fromkeys(i for part in BRACKETED.findall(name) for i in ID.findall(" ".join(part)))
        )
        requirements = tuple(t for t in tags if t.startswith("V3-"))
        scenarios = tuple(t for t in tags if tracker.SCENARIO_ID.fullmatch(t))
        groups = tuple(
            dict.fromkeys(
                [t for t in tags if tracker.GROUP_ID.fullmatch(t)] + [s[:5] for s in scenarios]
            )
        )
        where = f"{runner}:{suite}::{name}"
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
        out.append(
            records.Record(
                test=where,
                requirements=requirements,
                groups=groups,
                scenarios=scenarios,
                expected=TAG.sub("", name).strip(),
                actual=actual,
                detail=detail,
                acceptance=bool(scenarios),
                build=build,
                environment=env,
            ).sealed()
        )
    if problems:
        raise JUnitError("evidence links are broken:\n  " + "\n  ".join(sorted(set(problems))))
    return out
