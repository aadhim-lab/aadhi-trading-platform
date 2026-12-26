"""The requirement tracker export and the acceptance scenario lists.

`docs/tracker/requirements.csv` and `acceptance-tests.csv` are the export of the tracker
sheet. Each acceptance group also has `tests/acceptance/AT-NN/scenarios.yaml`: the separate
things that group must prove, taken clause by clause from Version 3.0 sections 18 and 33.2.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[4]
TRACKER = REPO / "docs" / "tracker"
ACCEPTANCE = REPO / "tests" / "acceptance"

REQUIREMENT_ID = re.compile(r"V3-\d{2}\.\d{2}")
GROUP_ID = re.compile(r"AT-\d{2}")
SCENARIO_ID = re.compile(r"AT-\d{2}\.\d{2}")

AUTOMATED = "automated"
EXTERNAL = "external"
EVIDENCE_KINDS = (AUTOMATED, EXTERNAL)
DUE = ("beta", "later")


class TrackerError(ValueError):
    """The tracker export or a scenario list is malformed."""


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    in_beta: str
    phase: str
    who_acts: str
    groups: tuple[str, ...]
    status: str
    evidence: str


@dataclass(frozen=True)
class Scenario:
    id: str
    group: str
    proves: str
    evidence: str
    """`automated`: a test in this repository can prove it. `external`: it needs people,
    partners or real-world data, and no automated test may stand in for that."""
    due: str
    """`beta`: automated evidence is due by the Day 30 beta. `later`: a later phase."""
    needs: str = ""
    closes: tuple[str, ...] = ()
    """Requirements this scenario is needed to close. A requirement is TESTED only when
    every scenario that lists it is proven by a passing test that names the requirement."""


@dataclass(frozen=True)
class Group:
    id: str
    area: str
    must_prove: str
    by_day_30: str
    still_needed: str
    status: str
    scenarios: tuple[Scenario, ...] = field(default=())


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _groups(cell: str) -> tuple[str, ...]:
    """`AT-01, AT-05` or a range such as `AT-01 to AT-32`."""
    span = re.fullmatch(r"\s*AT-(\d{2}) to AT-(\d{2})\s*", cell)
    if span:
        return tuple(f"AT-{n:02d}" for n in range(int(span[1]), int(span[2]) + 1))
    return tuple(GROUP_ID.findall(cell))


def load_requirements(tracker: Path = TRACKER) -> dict[str, Requirement]:
    out: dict[str, Requirement] = {}
    for row in _rows(tracker / "requirements.csv"):
        out[row["ID"]] = Requirement(
            id=row["ID"],
            text=row["Requirement"],
            in_beta=row["In the 30-day beta"],
            phase=row["Phase that completes it"],
            who_acts=row["Who acts"],
            groups=_groups(row["Acceptance tests"]),
            status=row["Status"].strip(),
            evidence=row["Evidence"].strip(),
        )
    return out


def load_scenarios(group: str, acceptance: Path = ACCEPTANCE) -> tuple[Scenario, ...]:
    path = acceptance / group / "scenarios.yaml"
    if not path.exists():
        raise TrackerError(f"{group} has no scenarios.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if data.get("group") != group:
        raise TrackerError(f"{path}: group must be {group}")
    scenarios: list[Scenario] = []
    for number, item in enumerate(data.get("scenarios") or [], start=1):
        expected = f"{group}.{number:02d}"
        unknown = set(item) - {"id", "proves", "evidence", "due", "needs", "closes"}
        if unknown:
            raise TrackerError(f"{path}: {item.get('id')} has unknown keys {sorted(unknown)}")
        if item.get("id") != expected:
            raise TrackerError(f"{path}: scenario {number} must have id {expected}")
        if not str(item.get("proves") or "").strip():
            raise TrackerError(f"{path}: {expected} must say what it proves")
        kind, due = item.get("evidence", AUTOMATED), item.get("due", "beta")
        if kind not in EVIDENCE_KINDS or due not in DUE:
            raise TrackerError(f"{path}: {expected} has an unknown evidence kind or due phase")
        needs = str(item.get("needs") or "").strip()
        if kind == EXTERNAL and not needs:
            raise TrackerError(f"{path}: {expected} is external and must say what it needs")
        closes = tuple(item.get("closes") or ())
        if any(not REQUIREMENT_ID.fullmatch(str(r)) for r in closes):
            raise TrackerError(f"{path}: {expected} closes something that is not a requirement ID")
        scenarios.append(
            Scenario(expected, group, str(item["proves"]).strip(), kind, due, needs, closes)
        )
    if not scenarios:
        raise TrackerError(f"{path}: a group needs at least one scenario")
    return tuple(scenarios)


def load_groups(tracker: Path = TRACKER, acceptance: Path = ACCEPTANCE) -> dict[str, Group]:
    out: dict[str, Group] = {}
    for row in _rows(tracker / "acceptance-tests.csv"):
        out[row["Test"]] = Group(
            id=row["Test"],
            area=row["Area"],
            must_prove=row["What must be proven"],
            by_day_30=row["By Day 30"],
            still_needed=row["Still needed for a pass"],
            status=row["Status"].strip(),
            scenarios=load_scenarios(row["Test"], acceptance),
        )
    return out


@dataclass(frozen=True)
class Signoff:
    id: str
    reviewer: str
    role: str
    date: str
    bundle_hash: str
    reference: str


def load_signoffs(tracker: Path = TRACKER) -> dict[str, Signoff]:
    """Independent reviewers' sign-offs, by requirement or acceptance-group ID."""
    path = tracker / "signoffs.csv"
    if not path.exists():
        return {}
    out: dict[str, Signoff] = {}
    for row in _rows(path):
        out[row["ID"]] = Signoff(
            row["ID"], row["Reviewer"].strip(), row["Role"].strip(), row["Date"].strip(),
            row["Evidence bundle hash"].strip(), row["Reference"].strip(),
        )  # fmt: skip
    return out


@dataclass(frozen=True)
class Tracker:
    requirements: dict[str, Requirement]
    groups: dict[str, Group]
    signoffs: dict[str, Signoff]

    @cached_property
    def scenarios(self) -> dict[str, Scenario]:
        return {s.id: s for g in self.groups.values() for s in g.scenarios}

    @cached_property
    def closing(self) -> dict[str, tuple[Scenario, ...]]:
        """For each requirement, the scenarios that must all be proven to close it."""
        out: dict[str, list[Scenario]] = {}
        for scenario in self.scenarios.values():
            for requirement in scenario.closes:
                out.setdefault(requirement, []).append(scenario)
        return {requirement: tuple(found) for requirement, found in out.items()}


def load(tracker: Path = TRACKER, acceptance: Path = ACCEPTANCE) -> Tracker:
    known = Tracker(
        load_requirements(tracker), load_groups(tracker, acceptance), load_signoffs(tracker)
    )
    unknown = sorted(set(known.closing) - set(known.requirements))
    if unknown:
        raise TrackerError(f"scenario lists close requirements that do not exist: {unknown}")
    return known


@cache
def repository_tracker() -> Tracker:
    return load()
