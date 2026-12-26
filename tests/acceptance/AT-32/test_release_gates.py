"""AT-32, release gates: what stops a release, and that nothing is assumed or outvoted.

The rules run on the committed tracker, with a build that proves everything unless a test says
otherwise, so what a test sees missing is what it left out.
"""

from __future__ import annotations

import datetime
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from aadhi_evidence import records, release, report, status, tracker
from aadhi_sdk import safety
from hypothesis import given, settings
from hypothesis import strategies as st

MakeRecord = Callable[..., records.Record]
TODAY = datetime.date(2027, 3, 1)
SOON = datetime.date(2027, 5, 1)
LATER, BEFORE = datetime.date(2027, 6, 1), datetime.date(2027, 2, 1)
HASH = "a" * 64
REAL = ("LIVE", "EXPANSION")

ISSUE = {
    "id": "RB-01", "kind": "legal", "what": "Counsel has not answered", "remediation": "Ask again",
    "owner": "Product owner", "found": BEFORE, "review_by": LATER,
}  # fmt: skip
RESOLVED = {"date": BEFORE, "by": "R. Counsel", "reference": "letter 1"}
APPROVALS = [
    {"kind": kind, "by": "R. Reviewer", "date": BEFORE, "expires": LATER, "reference": "file 1"}
    for kind in release.APPROVALS
]
DECISIONS = [
    {
        "gate": gate, "outcome": "go", "date": BEFORE, "vote": "3 for, 0 against", "dissent": "",
        "evidence_hash": HASH, "constraints": "", "remediation": "", "review_by": LATER,
        "rollback_owner": "R. Operator",
    }
    for gate in ("PILOT", "LIVE", "EXPANSION")
]  # fmt: skip
READY = release.Register(approvals=APPROVALS, decisions=DECISIONS)


def everything_proven() -> status.Evidence:
    """A build in which every requirement is closed and signed off."""
    known = tracker.load()
    scenario = next(iter(known.scenarios.values()))
    closing = replace(scenario, evidence=tracker.AUTOMATED, closes=tuple(known.requirements))
    group = known.groups[scenario.group]
    groups = {g.id: replace(g, scenarios=()) for g in known.groups.values()}
    groups[group.id] = replace(group, scenarios=(closing,))
    done = tracker.Tracker(
        {r.id: replace(r, status=status.PASS) for r in known.requirements.values()},
        {g.id: replace(g, status=status.SPECIFIED) for g in groups.values()},
        {r: tracker.Signoff(r, "R. Reviewer", "QA", "2027-02-01", HASH, "1") for r in known.requirements},
    )  # fmt: skip
    record = records.Record(
        test="t", requirements=tuple(known.requirements), groups=(group.id,),
        scenarios=(closing.id,), expected="", actual=records.PASSED, detail="", acceptance=True,
        build=records.Build("0" * 40, False, "main", ""), environment={},
    )  # fmt: skip
    return status.Evidence(done, [record.sealed()])


PROVEN = everything_proven()


def lacks(gate: str, register: release.Register = READY, evidence: status.Evidence = PROVEN) -> list[str]:  # fmt: skip
    return release.missing(gate, evidence, register, TODAY, HASH)


def written(folder: Path, **parts: Any) -> release.Register:
    """The register as a person would write it, read back with its checks."""
    empty: dict[str, Any] = {"issues": [], "approvals": [], "exceptions": [], "decisions": []}
    (folder / release.FILE).write_text(yaml.safe_dump({**empty, **parts}), encoding="utf-8")
    return release.load(PROVEN.known, folder)


# --- AT-32.09: the register -------------------------------------------------------------


@pytest.mark.scenario("AT-32.09")
@pytest.mark.req("V3-26.01")
def test_every_item_has_one_of_the_five_states(make_record: MakeRecord) -> None:
    """SPECIFIED without a test, IN_PROGRESS with one, FAIL when one fails, BLOCKED while an open issue names it, PASS only when signed off."""
    known = tracker.load()
    one = "V3-26.01"

    def state(*found: records.Record, register: release.Register | None = None) -> str:
        evidence = status.Evidence(known, list(found))
        return release.register_status(one, evidence, register or release.Register(), TODAY)

    passing = make_record(requirements=(one,), scenarios=("AT-32.09",), acceptance=True)
    failing = make_record("t2", requirements=(one,), actual=records.FAILED)
    blocked = release.Register(issues=[{**ISSUE, "requirements": [one]}])
    assert state() == "SPECIFIED"
    assert state(passing) == "IN_PROGRESS"
    assert state(passing, register=blocked) == state(register=blocked) == "BLOCKED"
    assert state(passing, failing) == state(passing, failing, register=blocked) == "FAIL"
    solved = release.Register(issues=[{**ISSUE, "requirements": [one], "resolved": RESOLVED}])
    assert state(passing, register=solved) == "IN_PROGRESS"
    assert release.register_status(one, PROVEN, release.Register(), TODAY) == "PASS"


@pytest.mark.scenario("AT-32.09")
@pytest.mark.req("V3-26.01")
@pytest.mark.parametrize("left_out", ["owner", "remediation", "found", "review_by", "what"])
def test_an_issue_without_an_owner_a_remedy_or_a_date_is_refused(
    tmp_path: Path, left_out: str
) -> None:
    """An issue is only accepted complete."""
    written(tmp_path, issues=[ISSUE])
    with pytest.raises(tracker.TrackerError, match=left_out):
        written(tmp_path, issues=[{k: v for k, v in ISSUE.items() if k != left_out}])


@pytest.mark.scenario("AT-32.09")
@pytest.mark.req("V3-26.01", "V3-34.17")
@settings(deadline=None)  # it asks what is missing, not how fast
@given(requirement=st.sampled_from(sorted(PROVEN.known.requirements)))
def test_one_open_item_among_all_the_others_stops_its_gate(requirement: str) -> None:
    """There is no average: 446 of 447 is not enough for the gate of the last one."""
    item = PROVEN.known.requirements[requirement]
    others = tuple(r for r in PROVEN.known.requirements if r != requirement)
    record = replace(PROVEN.records[0], requirements=others).sealed()
    evidence = status.Evidence(PROVEN.known, [record])
    for gate, last in release.GATES.items():
        if int(item.phase[0]) <= last:
            assert any(requirement in reason for reason in lacks(gate, evidence=evidence))


# --- AT-32.10: vetoes -------------------------------------------------------------------


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17")
@pytest.mark.parametrize("kind", release.VETOES)
@pytest.mark.parametrize("gate", REAL)
def test_an_open_issue_stops_real_use_whatever_the_board_decided(gate: str, kind: str) -> None:
    """With everything proven, signed, approved and voted for, one open issue is still a no."""
    assert lacks(gate) == []
    register = replace(READY, issues=[{**ISSUE, "kind": kind}])
    assert lacks(gate, register) == [f"VETO, {kind}: RB-01, Counsel has not answered"]
    solved = replace(READY, issues=[{**ISSUE, "kind": kind, "resolved": RESOLVED}])
    assert lacks(gate, solved) == []


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17")
def test_the_build_cannot_resolve_approve_or_decide(tmp_path: Path) -> None:
    """A program's name is refused wherever a person must stand."""
    for name in ("Claude", "AI assistant", "automated", "Claude,", "claude_code", "Claude.ai", "ClaudeCode", "github-actions[bot]", "GPT-5"):  # fmt: skip
        for parts in (
            {"issues": [{**ISSUE, "resolved": {**RESOLVED, "by": name}}]},
            {"approvals": [{**APPROVALS[0], "by": name}]},
            {"decisions": [{**DECISIONS[0], "rollback_owner": name}]},
        ):
            with pytest.raises(tracker.TrackerError, match="not a person"):
                written(tmp_path, **parts)


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17", "V3-00.05")
def test_false_or_altered_evidence_is_a_veto_at_every_gate() -> None:
    """An altered record and a failed test stop every gate, the simulated beta included."""
    good = PROVEN.records[0]
    for bad in (replace(good, detail="changed"), replace(good, actual=records.FAILED).sealed()):
        evidence = status.Evidence(PROVEN.known, [bad])
        for gate in release.GATES:
            assert any(r.startswith("VETO, evidence") for r in lacks(gate, evidence=evidence))


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17")
def test_a_decision_holds_for_its_evidence_and_its_time_only() -> None:
    """No decision, a decision to stop, one that is over, and one on another build are no go."""
    assert lacks("LIVE") == []
    for change in ({"outcome": "stop"}, {"outcome": "narrow"}, {"review_by": BEFORE}, {"evidence_hash": "b" * 64}):  # fmt: skip
        decisions = [{**d, **change} if d["gate"] == "LIVE" else d for d in DECISIONS]
        assert len(lacks("LIVE", replace(READY, decisions=decisions))) == 1, change
    assert lacks("LIVE", replace(READY, decisions=[])) == [
        "The release board has not decided on PILOT", "The release board has not decided on LIVE",
    ]  # fmt: skip


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17")
def test_nothing_counts_before_its_date_and_the_careful_decision_wins() -> None:
    """A go or a solution dated ahead does not hold yet, of two decisions on one day the stop does, and a stopped pilot stops live use."""
    [pilot, live, expansion] = DECISIONS
    stop, ahead = {**live, "outcome": "stop"}, {**live, "date": SOON}
    for decisions in ([stop, ahead], [ahead], [live, stop], [stop, live], [{**pilot, "outcome": "stop"}, live]):  # fmt: skip
        assert lacks("LIVE", replace(READY, decisions=[pilot, *decisions])), decisions
    assert lacks("EXPANSION", replace(READY, decisions=[pilot, expansion]))
    solved = {**ISSUE, "resolved": {**RESOLVED, "date": SOON}}
    assert lacks("LIVE", replace(READY, issues=[solved]))


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17", "V3-26.01")
def test_an_issue_stops_the_stage_whose_requirement_it_names() -> None:
    """An open issue of any kind stops the simulated beta when it names something the beta needs, and a safety issue does without naming it."""
    beta, later = (
        next(r.id for r in PROVEN.known.requirements.values() if r.phase[0] == phase)
        for phase in "15"
    )
    for kind in release.VETOES:
        issue = {**ISSUE, "kind": kind}
        assert lacks("BETA", replace(READY, issues=[{**issue, "requirements": [beta]}]))
        elsewhere = lacks("BETA", replace(READY, issues=[{**issue, "requirements": [later]}]))
        assert bool(elsewhere) == (kind in ("security", "tenant", "evidence", "safety"))


@pytest.mark.scenario("AT-32.10")
@pytest.mark.req("V3-34.17")
def test_the_hash_of_a_decision_survives_writing_it_down(tmp_path: Path) -> None:
    """The decision is kept in the repository it is about: writing it down does not change its hash, while a change to the source or to the state of one item does."""

    def git(*args: str) -> str:
        who = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *who, *args], cwd=tmp_path, capture_output=True, text=True, check=True)  # fmt: skip
        return done.stdout.strip()

    def basis(dirty: bool = False, known: tracker.Tracker = PROVEN.known, register: release.Register = READY, **states: str) -> str:  # fmt: skip
        git("add", "-A")
        git("commit", "-qm", "x", "--allow-empty")
        items = {
            "V3-00.01": {"status": status.PASS},
            **{k: {"status": v} for k, v in states.items()},
        }
        build = {"commit": git("rev-parse", "HEAD"), "dirty": dirty}
        return release.basis(
            {"build": build, "requirements": items, "groups": {}}, known, register, tmp_path
        )

    git("init", "-q")
    (tmp_path / "docs/tracker").mkdir(parents=True)
    (tmp_path / "code.py").write_text("a = 1\n")
    decided = basis()
    (tmp_path / "docs/tracker/release.yaml").write_text("decisions: [go]\n")
    assert basis() == decided and len(decided) == 64
    assert basis(V3="FAILING") != decided
    assert basis(dirty=True) == ""
    one = PROVEN.known.requirements["V3-26.01"]
    moved = {**PROVEN.known.requirements, one.id: replace(one, phase="5 · More markets")}
    assert basis(known=replace(PROVEN.known, requirements=moved)) != decided, "asked for later"
    excused = replace(READY, exceptions=[{"requirement": one.id, "date": BEFORE}])
    assert basis(register=excused) != decided
    (tmp_path / "code.py").write_text("a = 2\n")
    assert basis() != decided
    unknown = [{**d, "evidence_hash": ""} for d in DECISIONS]
    assert release.missing("LIVE", PROVEN, replace(READY, decisions=unknown), TODAY, "")


# --- AT-32.11: nothing is assumed --------------------------------------------------------


@pytest.mark.scenario("AT-32.11")
@pytest.mark.req("V3-00.05")
@pytest.mark.parametrize("kind", release.APPROVALS)
def test_an_approval_that_is_not_recorded_or_is_over_is_missing(kind: str) -> None:
    """Law, market, data rights, stores, security, risk, performance and staffing each need their record."""
    others = [a for a in APPROVALS if a["kind"] != kind]
    over = {**next(a for a in APPROVALS if a["kind"] == kind), "expires": BEFORE}
    for given_ in (others, [*others, over]):
        for gate in REAL:
            assert lacks(gate, replace(READY, approvals=given_)) == [
                f"No record of: {release.APPROVALS[kind]}"
            ]


@pytest.mark.scenario("AT-32.11")
@pytest.mark.req("V3-00.05")
def test_an_exception_is_recorded_in_full_and_ends(tmp_path: Path) -> None:
    """An exception needs where the specification calls the item preferred, why, who and until when. After its date the item blocks again."""
    exception = {
        "requirement": "V3-26.01", "preferred": "line 1", "reason": "Not needed yet",
        "accepted_by": "R. Owner", "date": BEFORE, "review_by": LATER,
    }  # fmt: skip
    others = tuple(r for r in PROVEN.known.requirements if r != "V3-26.01")
    record = replace(PROVEN.records[0], requirements=others).sealed()
    # The tracker claims what this build no longer proves; that is a problem of its own.
    honest = replace(
        PROVEN.known,
        requirements={**PROVEN.known.requirements, "V3-26.01": replace(PROVEN.known.requirements["V3-26.01"], status=status.SPECIFIED)},
    )  # fmt: skip
    evidence = status.Evidence(honest, [record])
    assert lacks("BETA", evidence=evidence) == ["V3-26.01 is SPECIFIED, and must be TESTED"]
    accepted = written(tmp_path, exceptions=[exception])
    assert lacks("BETA", accepted, evidence) == []
    over = written(tmp_path, exceptions=[{**exception, "review_by": BEFORE}])
    assert len(lacks("BETA", over, evidence)) == 1
    for left_out in exception:
        with pytest.raises(tracker.TrackerError):
            written(tmp_path, exceptions=[{k: v for k, v in exception.items() if k != left_out}])
    with pytest.raises(tracker.TrackerError, match="not a person"):
        written(tmp_path, exceptions=[{**exception, "accepted_by": "Claude"}])


@pytest.mark.scenario("AT-32.11")
@pytest.mark.req("V3-00.05")
def test_exceptions_open_no_real_use_and_excuse_no_failure(tmp_path: Path) -> None:
    """With an exception for every requirement real use still lacks them all, a failing item is never excused, and orders, risk and security take no exception."""
    nothing = replace(
        PROVEN.known,
        requirements={r.id: replace(r, status=status.SPECIFIED) for r in PROVEN.known.requirements.values()},
    )  # fmt: skip
    exceptions = [
        {"requirement": r, "preferred": "x", "reason": "x", "accepted_by": "R. Owner",
         "date": BEFORE, "review_by": LATER}
        for r in nothing.requirements
    ]  # fmt: skip
    all_of_them = replace(READY, exceptions=exceptions)
    for gate in REAL:
        due = [r for r in nothing.requirements.values() if int(r.phase[0]) <= release.GATES[gate]]
        found = lacks(gate, all_of_them, status.Evidence(nothing, []))
        assert sum("must be PASS" in reason for reason in found) == len(due)
    failing = replace(PROVEN.records[0], actual=records.FAILED).sealed()
    found = lacks("BETA", all_of_them, status.Evidence(nothing, [failing]))
    assert "V3-26.01 is FAILING, and must be TESTED" in found
    for item in ("V3-10.05", "V3-11.01", "V3-15.01"):
        with pytest.raises(tracker.TrackerError, match="nothing there can be left out"):
            written(tmp_path, exceptions=[{**exceptions[0], "requirement": item}])


@pytest.mark.scenario("AT-32.11")
@pytest.mark.req("V3-00.05", "V3-34.17")
def test_the_committed_register_opens_nothing_real() -> None:
    """Today no approval, exception or decision is recorded, so real use lacks every one of them. An open gate would still switch nothing on."""
    known = tracker.load()
    register = release.load(known)
    evidence = status.Evidence(known, [])
    for gate in REAL:
        reasons = release.missing(gate, evidence, register, TODAY)
        given_ = {approval["kind"] for approval in register.approvals}
        for kind, what in release.APPROVALS.items():
            assert (f"No record of: {what}" in reasons) == (kind not in given_)
    assert safety.LIVE_TRADING_ENABLED is False
    text = report.markdown(
        report.bundle(evidence, records.Build("0" * 40, False, "main", "")), known,
        release.summary(evidence, register, TODAY),
    )  # fmt: skip
    assert "## Release gates" in text and "| LIVE |" in text


@pytest.mark.scenario("AT-32.11")
@pytest.mark.req("V3-00.05")
def test_without_the_register_nothing_is_released(tmp_path: Path) -> None:
    """A missing register, or one with a part left out, is an error and not an empty list."""
    with pytest.raises(tracker.TrackerError, match="missing"):
        release.load(PROVEN.known, tmp_path)
    twice = "issues: []\napprovals: []\nexceptions: []\ndecisions: []\nissues: []\n"
    (tmp_path / release.FILE).write_text(twice, encoding="utf-8")
    with pytest.raises(tracker.TrackerError, match="issues is written twice"):
        release.load(PROVEN.known, tmp_path)
    (tmp_path / release.FILE).write_text("issues: []\n", encoding="utf-8")
    with pytest.raises(tracker.TrackerError, match="needs exactly"):
        release.load(PROVEN.known, tmp_path)


# --- AT-32.12: what comes before live execution -------------------------------------------


@pytest.mark.scenario("AT-32.12")
@pytest.mark.req("V3-33.12")
def test_what_makes_the_product_different_comes_before_live_execution(platform: Any) -> None:
    """Epics E2 and E3 run now, on their own services; of E4 only the simulated part does, and live use waits for every requirement of the phases before it."""
    built = platform.implemented(public=True)
    for operation in (
        "createStrategyVersion", "createBacktest",  # research
        "submitOpportunity", "getDecisionPassport", "verifyPassportManifest",  # VORO, Passport
        "createImport", "createReplay", "listOrderTca",
    ):  # fmt: skip
        assert operation in built, operation
    assert safety.LIVE_TRADING_ENABLED is False

    # A build that has proven all of the live phase and nothing that comes before it.
    known = PROVEN.known.requirements.values()
    only_live = tuple(r.id for r in known if r.phase.startswith("3"))
    earlier = {r.id for r in known if int(r.phase[0]) < 3}
    record = replace(PROVEN.records[0], requirements=only_live).sealed()
    open_ = "\n".join(lacks("LIVE", evidence=status.Evidence(PROVEN.known, [record])))
    assert earlier and all(f"{requirement} is " in open_ for requirement in earlier)
