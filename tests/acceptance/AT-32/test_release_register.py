"""AT-32, release register: the evidence record, and no false claim of passed evidence.

These tests prove the rules of the register itself. They run the same code the pipeline
runs (`tools/evidence`), against the committed tracker export and against copies of it
that make false claims on purpose.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from aadhi_evidence import records, report, status, tracker
from aadhi_evidence.plugin import link_problems
from aadhi_sdk import safety
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

MakeRecord = Callable[..., records.Record]
REQUIREMENT = "V3-33.10"
SCENARIO = "AT-32.01"


def set_status(folder: Path, name: str, column: str, item: str, value: str) -> None:
    path = folder / name
    with path.open(encoding="utf-8", newline="") as handle:
        table = list(csv.reader(handle))
    key, state = table[0].index(column), table[0].index("Status")
    for line in table[1:]:
        if line[key] == item:
            line[state] = value
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(table)


def sign_off(folder: Path, item: str, reviewer: str) -> None:
    (folder / "signoffs.csv").write_text(
        "ID,Reviewer,Role,Date,Evidence bundle hash,Reference\n"
        f"{item},{reviewer},Independent QA,2027-01-20,{'a' * 64},review-1\n",
        encoding="utf-8",
    )


# --- AT-32.01: what each test result records -------------------------------------------


@pytest.mark.scenario("AT-32.01")
@pytest.mark.req("V3-33.10", "V3-18.01")
def test_a_test_run_writes_one_complete_record_per_test(tmp_path: Path) -> None:
    """A real test run records requirement, build, environment, expected and actual result, reviewer and hash for each test."""
    out = tmp_path / "pytest.json"
    target = "tests/acceptance/AT-32/test_release_register.py::test_every_gate_starts_as_specified"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "--evidence-out", str(out)],
        cwd=tracker.REPO, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    (written,) = json.loads(out.read_text(encoding="utf-8"))["records"]
    record = records.Record.from_json(written)

    assert record.test == target
    assert record.requirements == ("V3-34.18", "V3-19.01")
    assert record.scenarios == ("AT-32.03",) and record.groups == ("AT-32",)
    assert record.acceptance is True
    assert len(record.build.commit) == 40 and record.build.branch
    assert record.environment["runner"] == "pytest" and record.environment["python"]
    assert record.expected.startswith("With no test results")
    assert record.actual == records.PASSED
    assert record.reviewer == "", "a test run never names its own reviewer"
    assert len(record.hash) == 64 and record.verify()


@pytest.mark.scenario("AT-32.01")
@pytest.mark.req("V3-33.10")
def test_any_later_change_to_a_record_or_bundle_is_detected(make_record: MakeRecord) -> None:
    """Changing the result, the links, the build or the reviewer of a record breaks its hash, and so does changing the bundle."""
    record = make_record(requirements=(REQUIREMENT,), scenarios=(SCENARIO,), actual=records.FAILED)
    assert record.verify()
    for altered in (
        replace(record, actual=records.PASSED),
        replace(record, requirements=(REQUIREMENT, "V3-18.01")),
        replace(record, scenarios=()),
        replace(record, reviewer="A. Reviewer"),
        replace(record, build=replace(record.build, commit="1" * 40)),
        replace(record, hash=""),
    ):
        assert not altered.verify()

    known = tracker.load()
    body = report.bundle(status.Evidence(known, [record]), record.build)
    assert report.verify_bundle(body)
    body["requirements"][REQUIREMENT]["status"] = status.TESTED
    assert not report.verify_bundle(body)

    forged = replace(record, actual=records.PASSED)
    assert any("altered" in p for p in status.Evidence(known, [forged]).run_problems())


# --- AT-32.02: no false claim of passed evidence ----------------------------------------


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10", "V3-18.01", "V3-34.18")
def test_the_committed_tracker_claims_nothing_without_a_sign_off() -> None:
    """Every PASS in the committed tracker has a complete sign-off by a named person, and every status is a known one."""
    known = tracker.load()
    evidence = status.Evidence(known, [])
    claimed = {r.id: r.status for r in known.requirements.values()}
    claimed |= {g.id: g.status for g in known.groups.values()}
    assert set(claimed.values()) <= set(status.RANK)
    for item, claim in claimed.items():
        if claim == status.PASS:
            assert evidence.signoff_problem(item) is None, item


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10", "V3-34.18", "V3-26.01", "V3-34.17", "V3-00.05")
@pytest.mark.parametrize("claim", [status.IN_TEST, status.TESTED, status.PASS])
def test_a_status_above_what_the_tests_prove_is_reported(
    tracker_copy: Path, make_record: MakeRecord, claim: str
) -> None:
    """A tracker that says more than the build proves is reported, for a requirement and for a group."""
    set_status(tracker_copy, "requirements.csv", "ID", REQUIREMENT, claim)
    set_status(tracker_copy, "acceptance-tests.csv", "Test", "AT-32", claim)
    sign_off(tracker_copy, REQUIREMENT, "A. Reviewer")
    known = tracker.load(tracker=tracker_copy)

    nothing = status.Evidence(known, []).false_claims()
    assert any(p.startswith(f"{REQUIREMENT}:") for p in nothing)
    assert any(p.startswith("AT-32:") for p in nothing)

    for outcome in (records.FAILED, records.SKIPPED):
        record = make_record(
            requirements=(REQUIREMENT,), scenarios=(SCENARIO,), actual=outcome, acceptance=True
        )
        evidence = status.Evidence(known, [record])
        assert any(p.startswith(f"{REQUIREMENT}:") for p in evidence.false_claims())
        assert evidence.run_problems(), "a failed or skipped linked test is never released"


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10", "V3-34.18", "V3-20.01", "V3-26.01")
def test_pass_needs_proof_and_a_named_independent_reviewer(
    tracker_copy: Path, make_record: MakeRecord
) -> None:
    """PASS stands only with a passing acceptance test and a complete sign-off by a named person outside the build."""
    set_status(tracker_copy, "requirements.csv", "ID", REQUIREMENT, status.PASS)
    proof = make_record(requirements=(REQUIREMENT,), scenarios=(SCENARIO,), acceptance=True)
    supporting = make_record("packages/x/test_a.py::test_b", requirements=(REQUIREMENT,))

    def claims(recs: list[records.Record]) -> list[str]:
        evidence = status.Evidence(tracker.load(tracker=tracker_copy), recs)
        return [p for p in evidence.false_claims() if p.startswith(f"{REQUIREMENT}:")]

    assert claims([proof]), "no sign-off recorded"
    for not_a_reviewer in ("Claude", "AI assistant", "automated", ""):
        sign_off(tracker_copy, REQUIREMENT, not_a_reviewer)
        assert claims([proof]), not_a_reviewer
    sign_off(tracker_copy, REQUIREMENT, "A. Reviewer")
    assert claims([supporting]), "a supporting test alone is not acceptance evidence"
    assert claims([]), "a sign-off without a passing test proves nothing"
    assert claims([proof]) == []

    known = tracker.load(tracker=tracker_copy)
    body = report.bundle(status.Evidence(known, [proof]), proof.build)
    assert body["requirements"][REQUIREMENT]["status"] == status.PASS
    without = report.bundle(status.Evidence(known, [supporting]), proof.build)
    assert without["requirements"][REQUIREMENT]["status"] == status.IN_TEST


KNOWN = tracker.load()


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10")
@given(outcomes=st.lists(st.tuples(st.sampled_from(records.OUTCOMES), st.booleans()), max_size=8))
def test_the_computed_level_never_exceeds_the_results(outcomes: list[tuple[str, bool]]) -> None:
    """Whatever mix of results is linked to a requirement, its level is no higher than those results support and is never PASS."""
    found = [
        records.Record(
            test=f"t{number}", requirements=(REQUIREMENT,), groups=(),
            scenarios=(SCENARIO,) if acceptance else (), expected="", actual=actual, detail="",
            acceptance=acceptance, build=records.Build("0" * 40, False, "main", ""), environment={},
        )
        for number, (actual, acceptance) in enumerate(outcomes)
    ]  # fmt: skip
    evidence = status.Evidence(KNOWN, found)
    level = evidence.requirement_level(REQUIREMENT)
    failed = any(actual == records.FAILED for actual, _ in outcomes)
    passed = any(actual == records.PASSED for actual, _ in outcomes)
    accepted = any(actual == records.PASSED and acceptance for actual, acceptance in outcomes)
    assert level != status.PASS
    assert (level == status.FAILING) == failed
    assert (level == status.TESTED) == (accepted and not failed)
    assert (level == status.IN_TEST) == (passed and not accepted and not failed)
    assert (level == status.SPECIFIED) == (not passed and not failed)
    assert bool(evidence.requirements[REQUIREMENT].summary()) == (passed or failed)
    assert evidence.tracker_status(REQUIREMENT, level, status.SPECIFIED) == level


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10", "V3-34.18", "V3-20.01", "V3-26.01")
def test_naming_a_requirement_on_a_test_does_not_close_it(make_record: MakeRecord) -> None:
    """A requirement is TESTED only when every scenario listed as closing it is proven by a test that names it; a passing acceptance test that merely names it leaves it IN TEST."""
    closing = {s.id for s in KNOWN.closing["V3-34.18"]}
    assert closing == {"AT-32.03", "AT-08.01"}, (
        "this test relies on a requirement closed by two scenarios"
    )
    assert "V3-13.01" not in KNOWN.closing, "this test relies on a requirement nothing closes yet"

    def level(requirement: str, *recs: records.Record) -> str:
        return status.Evidence(KNOWN, list(recs)).requirement_level(requirement)

    names_it = make_record(requirements=("V3-13.01",), scenarios=("AT-07.01",), acceptance=True)
    assert level("V3-13.01", names_it) == status.IN_TEST

    first = make_record(
        "a::one", requirements=("V3-34.18",), scenarios=("AT-32.03",), acceptance=True
    )
    second = make_record(
        "a::two", requirements=("V3-34.18",), scenarios=("AT-08.01",), acceptance=True
    )
    unnamed = make_record(
        "a::two", requirements=("V3-19.01",), scenarios=("AT-08.01",), acceptance=True
    )
    assert level("V3-34.18", first) == status.IN_TEST, "one of two closing scenarios"
    assert level("V3-34.18", first, unnamed) == status.IN_TEST, "the second never names it"
    assert level("V3-34.18", first, second) == status.TESTED
    broken = make_record("a::three", requirements=("V3-34.18",), actual=records.FAILED)
    assert level("V3-34.18", first, second, broken) == status.FAILING


@pytest.mark.scenario("AT-32.02")
@pytest.mark.req("V3-33.10", "V3-18.01")
def test_syncing_the_tracker_writes_only_what_is_proven(
    tracker_copy: Path, make_record: MakeRecord
) -> None:
    """The tracker export is set from the evidence: up when tests pass, back down when they no longer do, and never to PASS."""
    proof = make_record(requirements=(REQUIREMENT,), scenarios=(SCENARIO,), acceptance=True)

    def sync(recs: list[records.Record]) -> tracker.Requirement:
        known = tracker.load(tracker=tracker_copy)
        report.sync_tracker(report.bundle(status.Evidence(known, recs), proof.build), tracker_copy)
        return tracker.load(tracker=tracker_copy).requirements[REQUIREMENT]

    after = sync([proof])
    assert after.status == status.TESTED and proof.test in after.evidence
    assert status.Evidence(tracker.load(tracker=tracker_copy), [proof]).false_claims() == []
    others = tracker.load(tracker=tracker_copy).requirements
    assert {r.status for r in others.values() if r.id != REQUIREMENT} == {status.SPECIFIED}

    gone = sync([])
    assert gone.status == status.SPECIFIED and gone.evidence == ""


# --- AT-32.03: scenario lists, checked links, gates start as SPECIFIED --------------------


@pytest.mark.scenario("AT-32.03")
@pytest.mark.req("V3-34.18", "V3-19.01")
def test_every_gate_starts_as_specified() -> None:
    """With no test results, all 447 requirements and all 32 groups are SPECIFIED."""
    known = tracker.load()
    evidence = status.Evidence(known, [])
    assert len(known.requirements) == 447 and len(known.groups) == 32
    assert {linked.level for linked in evidence.requirements.values()} == {status.SPECIFIED}
    assert {evidence.group(group).level for group in known.groups.values()} == {status.SPECIFIED}


@pytest.mark.scenario("AT-32.03")
@pytest.mark.req("V3-18.01", "V3-33.10")
def test_every_group_lists_what_it_must_prove() -> None:
    """Each of the 32 groups has a scenario list with unique IDs, and outside evidence is named where it is needed."""
    known = tracker.load()
    assert set(known.groups) == {f"AT-{n:02d}" for n in range(1, 33)}
    seen: set[str] = set()
    for group in known.groups.values():
        assert group.scenarios, group.id
        for scenario in group.scenarios:
            assert scenario.id.startswith(f"{group.id}.") and scenario.id not in seen
            assert scenario.proves
            assert (scenario.evidence == tracker.EXTERNAL) == bool(scenario.needs), scenario.id
            seen.add(scenario.id)
        if group.by_day_30.startswith("Not possible"):
            assert not any(
                s.evidence == tracker.AUTOMATED and s.due == "beta" for s in group.scenarios
            ) or group.id in {"AT-08", "AT-18"}, group.id


@pytest.mark.scenario("AT-32.03")
@pytest.mark.req("V3-18.01", "V3-33.10")
def test_broken_evidence_links_stop_the_run() -> None:
    """A test that names an unknown ID, the wrong group's scenario, a scenario needing outside evidence, or that is skipped, is refused."""
    known = tracker.load()
    external = next(s.id for s in known.groups["AT-32"].scenarios if s.evidence == tracker.EXTERNAL)

    def problems(**changes: object) -> list[str]:
        links: dict[str, object] = {
            "where": "t", "group": "AT-32", "requirements": (REQUIREMENT,), "groups": ("AT-32",),
            "scenarios": (SCENARIO,), "markers": set(), "known": known,
        }  # fmt: skip
        return link_problems(**{**links, **changes})  # type: ignore[arg-type]

    assert problems() == []
    assert problems(requirements=("V3-99.99",))
    assert problems(requirements=())
    assert problems(groups=("AT-77",))
    assert problems(scenarios=())
    assert problems(scenarios=("AT-32.99",))
    assert problems(scenarios=("AT-06.01",)), "another group's scenario"
    assert problems(scenarios=(external,)), "outside evidence cannot be replaced by a test"
    for marker in ("skip", "skipif", "xfail"):
        assert problems(markers={marker})
    assert problems(group=None), "scenario markers are for tests/acceptance only"
    assert problems(group=None, scenarios=()) == []


# --- AT-32.04: the disabled scope is explicit ---------------------------------------------


@pytest.mark.scenario("AT-32.04")
@pytest.mark.req("V3-34.18", "V3-19.01")
def test_every_service_reports_live_trading_off(
    service_names: list[str], service_client: Callable[[str], TestClient]
) -> None:
    """All eleven services report live trading as disabled, and only simulated modes and the paper venue are accepted."""
    assert len(service_names) == 11
    for name in service_names:
        version = service_client(name).get("/version")
        assert version.status_code == 200, name
        assert version.json()["live_trading_enabled"] is False, name
    assert safety.LIVE_TRADING_ENABLED is False
    assert {mode.value for mode in safety.SIMULATED_MODES} == {"RESEARCH", "PAPER"}
    assert {"PAPER"} == safety.ALLOWED_EXECUTION_VENUES
