"""The evidence plugin and the JUnit reader, run for real on small throwaway test suites."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from aadhi_evidence import junit, records, report, status, tracker
from aadhi_evidence.cli import main

SUITE = """
import pytest

@pytest.mark.req("V3-33.10")
def test_passes():
    '''It passes.'''

@pytest.mark.req("V3-33.10")
def test_fails():
    assert 1 == 2

@pytest.mark.req("V3-33.10")
@pytest.mark.skip(reason="not today")
def test_skipped():
    pass

@pytest.mark.req("V3-33.10")
@pytest.mark.xfail
def test_expected_to_fail():
    assert False

@pytest.mark.req("V3-33.10")
@pytest.mark.xfail
def test_expected_to_fail_but_passes():
    pass

@pytest.fixture
def broken():
    raise RuntimeError("setup broke")

@pytest.mark.at("AT-32")
def test_setup_error(broken):
    pass

def test_unlinked():
    pass
"""


def run(tmp_path: Path, source: str) -> tuple[int, dict[str, records.Record], str]:
    (tmp_path / "test_sample.py").write_text(source, encoding="utf-8")
    out = tmp_path / "out" / "pytest.json"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--evidence-out", str(out)],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )  # fmt: skip
    found = (
        {
            r["test"].split("::")[-1]: records.Record.from_json(r)
            for r in json.loads(out.read_text())["records"]
        }
        if out.exists()
        else {}
    )
    return done.returncode, found, done.stdout + done.stderr


def test_only_a_real_pass_is_recorded_as_passed(tmp_path: Path) -> None:
    code, found, _ = run(tmp_path, SUITE)
    assert code == 1
    assert {name: r.actual for name, r in found.items()} == {
        "test_passes": records.PASSED,
        "test_fails": records.FAILED,
        "test_skipped": records.SKIPPED,
        "test_expected_to_fail": records.SKIPPED,
        "test_expected_to_fail_but_passes": records.SKIPPED,
        "test_setup_error": records.FAILED,
        "test_unlinked": records.PASSED,
    }
    assert found["test_passes"].expected == "It passes."
    assert found["test_fails"].expected == "fails" and "assert 1 == 2" in found["test_fails"].detail
    assert "setup" in found["test_setup_error"].detail
    assert all(r.verify() and not r.acceptance for r in found.values())

    evidence = status.Evidence(tracker.load(), list(found.values()))
    assert evidence.requirements["V3-33.10"].level == status.FAILING
    assert len(evidence.run_problems()) == 5


@pytest.mark.parametrize(
    "marker",
    ['req("V3-99.99")', 'at("AT-40")', 'scenario("AT-32.01")', 'scenario("AT-32.77")'],
)
def test_a_broken_link_stops_the_run_before_any_test(tmp_path: Path, marker: str) -> None:
    code, found, output = run(
        tmp_path, f"import pytest\n\n@pytest.mark.{marker}\ndef test_x():\n    pass\n"
    )
    assert code == 4 and not found
    assert "evidence links are broken" in output


JUNIT = """<?xml version="1.0"?>
<testsuites><testsuite name="web">
 <testcase classname="orders.spec.ts" name="[AT-02.03] [V3-01.02] a paper order shows as simulated"/>
 <testcase classname="orders.spec.ts" name="[V3-01.02] the ticket refuses a float"><failure message="boom"/></testcase>
 <testcase classname="orders.spec.ts" name="[AT-02.01] [V3-01.02] sign in"><skipped/></testcase>
 <testcase classname="util.spec.ts" name="formats a date"/>
</testsuite></testsuites>
"""


def test_a_test_that_is_in_two_runs_counts_once_with_its_worst_result(tmp_path: Path) -> None:
    build = records.Build.current(tracker.REPO)

    def run(name: str, **results: str) -> Path:
        made = [
            records.Record(test, ("V3-33.10",), (), (), test, actual, "", False, build, {})
            for test, actual in results.items()
        ]
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps({"records": [record.to_json() for record in made]}))
        return path

    first = run("first", a="passed", b="failed", c="passed")
    second = run("second", a="passed", b="passed", c="failed", d="passed")
    found = report.load_records([first, second])
    assert {record.test: record.actual for record in found} == {
        "a": "passed", "b": "failed", "c": "failed", "d": "passed",
    }  # fmt: skip
    assert len(found) == 4


def test_client_results_are_read_from_junit(tmp_path: Path) -> None:
    path = tmp_path / "web.xml"
    path.write_text(JUNIT, encoding="utf-8")
    known = tracker.load()
    found = junit.read(path, "playwright", known, records.Build("0" * 40, False, "main", ""))
    assert [r.actual for r in found] == [
        records.PASSED,
        records.FAILED,
        records.SKIPPED,
        records.PASSED,
    ]
    first = found[0]
    assert first.scenarios == ("AT-02.03",) and first.groups == ("AT-02",) and first.acceptance
    assert (
        first.requirements == ("V3-01.02",) and first.expected == "a paper order shows as simulated"
    )
    assert first.environment["runner"] == "playwright" and first.verify()
    assert not found[1].acceptance and found[1].detail == "boom"

    evidence = status.Evidence(known, found)
    assert evidence.scenarios["AT-02.03"].scenario_level == status.PROVEN
    assert evidence.scenarios["AT-02.01"].scenario_level == status.NOT_RUN
    assert evidence.scenarios["AT-02.02"].scenario_level == status.NO_TEST
    assert evidence.requirements["V3-01.02"].level == status.FAILING
    assert evidence.group(known.groups["AT-02"]).level == status.IN_TEST


@pytest.mark.parametrize(
    "name",
    [
        "[V3-99.99] x",
        "[AT-02.99] [V3-01.02] x",
        "[AT-02.03] no requirement",
        "[AT-02.19] [V3-01.02] external",
    ],
)
def test_junit_results_with_broken_links_are_refused(tmp_path: Path, name: str) -> None:
    path = tmp_path / "web.xml"
    path.write_text(
        f'<testsuite><testcase classname="a" name="{name}"/></testsuite>', encoding="utf-8"
    )
    with pytest.raises(junit.JUnitError):
        junit.read(path, "vitest", tracker.load(), records.Build("0" * 40, False, "main", ""))


def test_ids_in_the_name_of_the_block_around_a_test_count_only_inside_brackets(
    tmp_path: Path,
) -> None:
    names = {
        "sign-in (V3-04.01, V3-04.10) &gt; asks for a code": ("V3-04.01", "V3-04.10"),
        "forwarding (V3-04.10: tokens stay out of the browser)": ("V3-04.10",),
        "see V3-04.01 for why (later)": (),
    }
    path = tmp_path / "web.xml"
    cases = "".join(f'<testcase classname="a" name="{name}"/>' for name in names)
    path.write_text(f"<testsuite>{cases}</testsuite>", encoding="utf-8")
    build = records.Build("0" * 40, False, "main", "")
    found = junit.read(path, "vitest", tracker.load(), build)
    assert [r.requirements for r in found] == list(names.values())
    assert not any(r.acceptance for r in found)


def test_report_command_writes_the_bundle_and_strict_mode_fails_on_problems(tmp_path: Path) -> None:
    _, found, _ = run(tmp_path, SUITE)
    source = tmp_path / "out" / "pytest.json"
    out = tmp_path / "report"
    assert main(["report", "--records", str(source), "--out", str(out)]) == 0
    assert main(["report", "--records", str(source), "--out", str(out), "--strict"]) == 1
    assert main(["verify", str(out / "evidence.json")]) == 0
    body = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
    assert body["simulated"] is True and body["totals"]["tests"] == len(found)
    assert body["requirements"]["V3-33.10"]["status"] == status.FAILING
    assert 'V3-33.10,"Each test records' in (out / "requirements.csv").read_text(encoding="utf-8")
    assert "| AT-32 |" in (out / "evidence.md").read_text(encoding="utf-8")

    body["records"][0]["actual"] = records.PASSED
    (out / "evidence.json").write_text(json.dumps(body), encoding="utf-8")
    assert main(["verify", str(out / "evidence.json")]) == 1
    assert main(["sync", "--records", str(source)]) == 1, "never sync from a run with failures"


def flutter_events(*tests: tuple[str, dict[str, object]], end: bool = True) -> str:
    """What ``flutter test --machine`` prints, with a line of its own that is not an event."""
    events: list[dict[str, object]] = [
        {"type": "suite", "suite": {"id": 0, "path": "/app/test/session_test.dart"}},
        {"type": "testStart", "test": {"id": 1, "name": "loading session_test.dart", "suiteID": 0}},
        {"type": "testDone", "testID": 1, "result": "success", "hidden": True, "skipped": False},
    ]
    for number, (name, outcome) in enumerate(tests, start=2):
        events.append({"type": "testStart", "test": {"id": number, "name": name, "suiteID": 0}})
        if "error" in outcome:
            events.append({"type": "error", "testID": number, "error": outcome["error"]})
        if outcome.get("result"):
            done = {"type": "testDone", "testID": number, "hidden": False, "skipped": False}
            events.append({**done, "result": outcome["result"], **outcome})
    if end:
        events.append({"type": "done", "success": True})
    return "Resolving dependencies...\n" + "\n".join(json.dumps(e) for e in events)


def test_phone_results_are_read_from_the_flutter_events(tmp_path: Path) -> None:
    path = tmp_path / "mobile.json"
    ok = {"result": "success"}
    path.write_text(
        flutter_events(
            ("V3-04.13: a stored session is sent as a bearer token", ok),
            ("V3-04.11 app lock asks again after a while", {"result": "failure", "error": "boom"}),
            ("V3-04.02 and V3-07.04: a chart", {"result": "success", "skipped": True}),
            ("V3-04.09: it hangs", {}),
            ("formats a date", ok),
        ),
        encoding="utf-8",
    )
    build = records.Build("0" * 40, False, "main", "")
    found = junit.read_flutter(path, "mobile", tracker.load(), build)
    assert [(r.requirements, r.actual) for r in found] == [
        (("V3-04.13",), records.PASSED),
        (("V3-04.11",), records.FAILED),
        (("V3-04.02", "V3-07.04"), records.SKIPPED),
        (("V3-04.09",), records.FAILED),
        ((), records.PASSED),
    ]
    assert found[0].test.startswith("mobile:session_test.dart::") and found[1].detail == "boom"
    assert all(r.verify() and not r.acceptance for r in found)


def test_a_phone_run_that_broke_off_or_names_an_unknown_id_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "mobile.json"
    build = records.Build("0" * 40, False, "main", "")
    ok = {"result": "success"}
    for events in (
        flutter_events(("V3-04.13: a stored session", ok), end=False),
        flutter_events(("V3-99.99: no such requirement", ok)),
        "",
    ):
        path.write_text(events, encoding="utf-8")
        with pytest.raises(junit.JUnitError):
            junit.read_flutter(path, "mobile", tracker.load(), build)


def test_what_the_pipeline_alone_can_run_is_only_a_promise_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = records.Build("0" * 40, False, "main", "")
    script = tracker.REPO / "platform" / "ci" / "stack-check.sh"
    found = junit.read_promised(script, "stack", tracker.load(), build)
    assert {s for r in found for s in r.scenarios} == {"AT-10.04", "AT-32.05"}
    empty = tmp_path / "nothing.sh"
    empty.write_text("echo proven\n", encoding="utf-8")
    with pytest.raises(junit.JUnitError):
        junit.read_promised(empty, "stack", tracker.load(), build)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SystemExit):
        main(["report", "--promised", f"stack={script}"])
