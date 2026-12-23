"""The evidence plugin and the JUnit reader, run for real on small throwaway test suites."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from aadhi_evidence import junit, records, status, tracker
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
