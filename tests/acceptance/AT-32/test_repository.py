"""AT-32, the repository itself: complete on its own, with one backlog."""

from __future__ import annotations

import re
import subprocess

import pytest
from aadhi_contracts import operations
from aadhi_evidence import tracker

pytestmark = [pytest.mark.at("AT-32"), pytest.mark.scenario("AT-32.08")]

SERVICES = sorted({operation.owner for operation in operations.OPERATIONS})


@pytest.mark.req("V3-06.17", "V3-33.13", "V3-21.09")
def test_every_service_has_its_contract_code_migrations_and_tests() -> None:
    """Applications, services, contracts, infrastructure, tests and documentation are all
    in this one repository, and each service has its own numbered migrations, which are
    never one another's."""
    for folder in ("apps/web", "apps/mobile", "services", "packages/contracts", "platform",
                   "tests/acceptance", "docs/adr", "docs/runbooks"):  # fmt: skip
        assert any((tracker.REPO / folder).iterdir()), folder
    for name in SERVICES:
        base = tracker.REPO / "services" / name
        assert (tracker.REPO / "packages/contracts/openapi" / f"{name}.yaml").is_file()
        assert (base / f"src/aadhi_{name}/main.py").is_file() and (base / "README.md").is_file()
        assert list((base / "tests").glob("test_*.py")), name
        files = sorted(p.name for p in (base / "migrations").glob("*.sql"))
        assert [int(f[:4]) for f in files] == list(range(1, len(files) + 1)) and files, name
        for file in files:
            sql = (base / "migrations" / file).read_text(encoding="utf-8")
            touched = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)\.", sql, re.I))
            assert touched <= {name}, f"{name}/{file} makes tables in {touched - {name}}"


@pytest.mark.req("V3-33.13")
def test_generated_contract_code_is_made_from_the_contract_not_kept() -> None:
    """The generated models are ignored by version control, so they can only come from the
    contract at build time, and the pipeline refuses a contract that breaks its users."""
    generated = "packages/contracts/python/src/aadhi_contracts/_generated/models.py"
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", generated], cwd=tracker.REPO, check=False
    )
    assert ignored.returncode == 0
    pipeline = (tracker.REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "tools/contract-breaking-check.sh" in pipeline and "make contracts-check" in pipeline


@pytest.mark.req("V3-26.17", "V3-26.18")
def test_one_backlog_keeps_every_original_identifier() -> None:
    """Each requirement keeps the number of its section, says where in the specification it
    comes from, when it is due, who acts and which test groups judge it, and everything
    marked as proven names its evidence. What Version 2 set out, sections 0 to 26 and
    acceptance tests 1 to 18, is still there: nothing was dropped for being later."""
    known = tracker.load()
    sections = {f"V3-{number:02d}" for number in range(35)}
    assert {name.split(".")[0] for name in known.requirements} == sections
    for name, line in known.requirements.items():
        assert re.fullmatch(r"V3-\d\d\.\d\d", name)
        assert bool(line.evidence) == (line.status != "SPECIFIED"), name
    assert len(known.requirements) == 447, "a requirement was added or dropped"
    version_2 = [line for name, line in known.requirements.items() if name < "V3-27"]
    judged_by = {group for line in version_2 for group in line.groups}
    assert {f"AT-{number:02d}" for number in range(1, 19)} <= judged_by & set(known.groups)


@pytest.mark.req("V3-19.01")
def test_what_needs_an_approval_comes_after_what_needs_none() -> None:
    """Nothing was dropped: every requirement has one of the five phases. What only a real
    broker or real money needs belongs to the third phase or a later one, is no part of the
    beta, and none of it is shown as proven. The beta itself is complete in simulation."""
    known = tracker.load().requirements
    phase = {name: int(line.phase[0]) for name, line in known.items()}
    assert set(phase.values()) == {1, 2, 3, 4, 5}
    needs_a_partner = {
        "V3-10.03", "V3-10.07", "V3-14.11", "V3-14.12", "V3-17.13", "V3-19.05", "V3-23.12",
        "V3-25.05", "V3-30.08", "V3-30.14",
    }  # fmt: skip
    for name in needs_a_partner:
        assert phase[name] >= 3 and known[name].in_beta == "Later", name
        assert known[name].status != "TESTED", name
    # Section 30 holds the approvals themselves: none of them is due before live trading.
    assert min(phase[name] for name in known if name.startswith("V3-30.")) == 3
    for name, line in known.items():
        assert (phase[name] == 1) == (line.in_beta == "Full, in simulation"), name
