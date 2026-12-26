"""The level each requirement, scenario and acceptance group has reached in one build.

    SPECIFIED   nothing that passes is linked to it
    IN TEST     passing tests name it, but it is not closed yet
    TESTED      closed: every scenario listed as closing it is proven by a passing acceptance
                test that names it, and no linked test fails
    FAILING     a linked test fails

A group is TESTED when every one of its automated scenarios is proven. Naming a requirement
on a test is evidence for it, not proof of all of it: a requirement is only closed through
the `closes` lists in the scenario files, which say which scenarios together cover it.
    PASS        TESTED, and an independent reviewer has signed it off in the tracker

TESTED is internal evidence. Whether that evidence is enough is exactly what the independent
review judges, so nothing computed here is ever PASS: PASS is only ever read from the
tracker and then checked against what the build proves.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from aadhi_evidence import records, tracker

SPECIFIED, IN_TEST, TESTED, FAILING, PASS = "SPECIFIED", "IN TEST", "TESTED", "FAILING", "PASS"
RANK = {FAILING: 0, SPECIFIED: 0, IN_TEST: 1, TESTED: 2, PASS: 3}

PROVEN, NO_TEST, NOT_RUN, EXTERNAL = "PROVEN", "NO TEST", "NOT RUN", "EXTERNAL"

NOT_REVIEWERS = {
    "claude", "anthropic", "ai", "gpt", "chatgpt", "gemini", "copilot", "assistant", "agent", "model",
    "bot", "github", "automated", "automation", "pipeline", "self",
}  # fmt: skip
"""A sign-off must come from a named person outside the build."""


def is_a_person(name: str) -> bool:
    """Not a program, and not the build itself. Who the person is, the register cannot know."""
    words = re.findall(r"[^\W\d_]+", name.lower())
    return bool(words) and not any(
        word in NOT_REVIEWERS or word.startswith(("claude", "chatgpt")) for word in words
    )


@dataclass
class Linked:
    passed: list[records.Record] = field(default_factory=list)
    failed: list[records.Record] = field(default_factory=list)
    skipped: list[records.Record] = field(default_factory=list)

    def add(self, record: records.Record) -> None:
        {records.PASSED: self.passed, records.FAILED: self.failed}.get(
            record.actual, self.skipped
        ).append(record)

    @property
    def level(self) -> str:
        """The level from the linked results alone. Closing a requirement is decided by
        `Evidence.requirement_level`, which also needs the scenario lists."""
        if self.failed:
            return FAILING
        return IN_TEST if self.passed else SPECIFIED

    @property
    def scenario_level(self) -> str:
        if self.failed:
            return FAILING
        if self.passed:
            return PROVEN
        return NOT_RUN if self.skipped else NO_TEST

    def summary(self) -> str:
        """The tracker's Evidence cell: what passes, in words, with one test to start from."""
        if self.failed:
            return f"{len(self.failed)} linked test(s) failing: {self.failed[0].test}"
        acceptance = [r for r in self.passed if r.acceptance]
        if not self.passed:
            return ""
        parts = []
        if acceptance:
            parts.append(f"{len(acceptance)} acceptance")
        if len(self.passed) > len(acceptance):
            parts.append(f"{len(self.passed) - len(acceptance)} supporting")
        first = (acceptance or self.passed)[0].test
        return f"{' and '.join(parts)} test(s) passing; for example {first}"


@dataclass(frozen=True)
class GroupStatus:
    level: str
    proven: int
    automated: int
    external: int
    due_in_beta: int
    proven_in_beta: int

    def words(self) -> str:
        return f"{self.proven} of {self.automated} automated scenarios proven"


@dataclass
class Evidence:
    """Everything one build's test results say about the tracker."""

    known: tracker.Tracker
    records: list[records.Record]
    requirements: dict[str, Linked] = field(default_factory=dict)
    scenarios: dict[str, Linked] = field(default_factory=dict)

    def __post_init__(self) -> None:
        by_requirement: dict[str, Linked] = defaultdict(Linked)
        by_scenario: dict[str, Linked] = defaultdict(Linked)
        for record in self.records:
            for requirement in record.requirements:
                by_requirement[requirement].add(record)
            for scenario in record.scenarios:
                by_scenario[scenario].add(record)
        self.requirements = {r: by_requirement[r] for r in self.known.requirements}
        self.scenarios = {s: by_scenario[s] for s in self.known.scenarios}

    def requirement_level(self, requirement: str) -> str:
        linked = self.requirements[requirement]
        closing = self.known.closing.get(requirement, ())
        if linked.level != IN_TEST or not closing:
            return linked.level
        closed = all(
            self.scenario_level(scenario) == PROVEN
            and any(requirement in r.requirements for r in self.scenarios[scenario.id].passed)
            for scenario in closing
        )
        return TESTED if closed else IN_TEST

    def scenario_level(self, scenario: tracker.Scenario) -> str:
        if scenario.evidence == tracker.EXTERNAL:
            return EXTERNAL
        return self.scenarios[scenario.id].scenario_level

    def group(self, group: tracker.Group) -> GroupStatus:
        automated = [s for s in group.scenarios if s.evidence == tracker.AUTOMATED]
        levels = {s.id: self.scenario_level(s) for s in automated}
        proven = [s for s in automated if levels[s.id] == PROVEN]
        if FAILING in levels.values():
            level = FAILING
        elif automated and len(proven) == len(automated):
            level = TESTED
        else:
            level = IN_TEST if proven else SPECIFIED
        beta = [s for s in automated if s.due == "beta"]
        return GroupStatus(
            level=level,
            proven=len(proven),
            automated=len(automated),
            external=len(group.scenarios) - len(automated),
            due_in_beta=len(beta),
            proven_in_beta=sum(1 for s in beta if levels[s.id] == PROVEN),
        )

    def group_evidence(self, group: tracker.Group) -> str:
        status = self.group(group)
        if not status.proven and status.level != FAILING:
            return ""
        text = status.words()
        if status.external:
            text += f"; {status.external} need outside evidence"
        return text

    def signoff_problem(self, item_id: str) -> str | None:
        signoff = self.known.signoffs.get(item_id)
        if signoff is None:
            return "no independent reviewer's sign-off is recorded in docs/tracker/signoffs.csv"
        if not (signoff.reviewer and signoff.role and signoff.date and signoff.bundle_hash):
            return "its sign-off is incomplete (reviewer, role, date and evidence hash are needed)"
        if not is_a_person(signoff.reviewer):
            return f"its sign-off names {signoff.reviewer!r}, which is not an independent person"
        return None

    def tracker_status(self, item_id: str, proven: str, claimed: str) -> str:
        """The status the tracker may show: what is proven, or PASS when also signed off."""
        if claimed == PASS and proven == TESTED and self.signoff_problem(item_id) is None:
            return PASS
        return proven

    def false_claims(self) -> list[str]:
        """Where the tracker export says more than this build's tests prove."""
        problems: list[str] = []
        proven = {r: self.requirement_level(r) for r in self.requirements}
        proven |= {g.id: self.group(g).level for g in self.known.groups.values()}
        claimed = {r.id: r.status for r in self.known.requirements.values()}
        claimed |= {g.id: g.status for g in self.known.groups.values()}
        for item_id, claim in claimed.items():
            if claim not in RANK:
                problems.append(f"{item_id}: unknown status {claim!r} in the tracker")
            elif claim == PASS:
                if proven[item_id] != TESTED:
                    problems.append(
                        f"{item_id}: the tracker says PASS but this build proves {proven[item_id]}"
                    )
                elif reason := self.signoff_problem(item_id):
                    problems.append(f"{item_id}: the tracker says PASS but {reason}")
            elif RANK[claim] > RANK[proven[item_id]]:
                problems.append(
                    f"{item_id}: the tracker says {claim} but this build proves {proven[item_id]}"
                )
        return problems

    def run_problems(self) -> list[str]:
        """Results that cannot be released as evidence: failures, skips, altered records."""
        problems = [
            f"record was altered after it was written: {r.test}"
            for r in self.records
            if not r.verify()
        ]
        for record in self.records:
            if not (record.requirements or record.groups or record.scenarios):
                continue
            if record.actual == records.FAILED:
                problems.append(f"linked test failed: {record.test}: {record.detail}")
            elif record.actual != records.PASSED:
                problems.append(f"linked test did not run: {record.test}: {record.detail}")
        return problems
