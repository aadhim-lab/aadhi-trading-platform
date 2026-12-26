"""The evidence bundle of one build and the reports made from it.

evidence.json          every record, the status of every requirement, scenario and group,
                       and one hash over the whole bundle
evidence.md            the same for people: the page a pull request or daily update links
requirements.csv       the tracker export with Status and Evidence filled from the tests
acceptance-tests.csv   the same for the 32 groups
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aadhi_sdk import canonical

from aadhi_evidence import records, status, tracker

LEVELS = (status.PASS, status.TESTED, status.IN_TEST, status.FAILING, status.SPECIFIED)


def load_records(paths: list[Path]) -> list[records.Record]:
    """The records of several runs. A test that is in more than one of them counts once, with
    its worst result: a pass elsewhere does not undo a failure."""
    worst = ["passed", "skipped", "failed"].index
    out: dict[str, records.Record] = {}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["records"]:
            record = records.Record.from_json(item)
            earlier = out.get(record.test)
            if earlier is None or worst(record.actual) > worst(earlier.actual):
                out[record.test] = record
    return list(out.values())


def bundle(evidence: status.Evidence, build: records.Build) -> dict[str, Any]:
    known = evidence.known
    requirement_rows = {
        r.id: {
            "status": evidence.tracker_status(r.id, evidence.requirement_level(r.id), r.status),
            "closed_by": [s.id for s in known.closing.get(r.id, ())],
            "evidence": evidence.requirements[r.id].summary(),
            "passing": [x.test for x in evidence.requirements[r.id].passed],
            "failing": [x.test for x in evidence.requirements[r.id].failed],
        }
        for r in known.requirements.values()
    }
    group_rows = {}
    for group in known.groups.values():
        state = evidence.group(group)
        group_rows[group.id] = {
            "status": evidence.tracker_status(group.id, state.level, group.status),
            "evidence": evidence.group_evidence(group),
            "automated_scenarios": state.automated,
            "proven_scenarios": state.proven,
            "external_scenarios": state.external,
            "still_needed_for_a_pass": group.still_needed,
            "scenarios": {
                s.id: {
                    "proves": s.proves,
                    "status": evidence.scenario_level(s),
                    "due": s.due,
                    "needs": s.needs,
                    "closes": list(s.closes),
                    "passing": [x.test for x in evidence.scenarios[s.id].passed],
                    "failing": [x.test for x in evidence.scenarios[s.id].failed],
                }
                for s in group.scenarios
            },
        }
    body: dict[str, Any] = {
        "schema": 1,
        "simulated": True,
        "build": build.__dict__,
        "totals": {
            "tests": len(evidence.records),
            "linked_tests": sum(1 for r in evidence.records if r.requirements or r.groups),
            "requirements": dict(Counter(row["status"] for row in requirement_rows.values())),
            "groups": dict(Counter(row["status"] for row in group_rows.values())),
        },
        "requirements": requirement_rows,
        "groups": group_rows,
        "problems": evidence.run_problems() + evidence.false_claims(),
        "records": [r.to_json() for r in sorted(evidence.records, key=lambda r: r.test)],
    }
    body["hash"] = canonical.sha256_hex(body)
    return body


def verify_bundle(body: dict[str, Any]) -> bool:
    """True when neither the bundle nor any record in it changed after it was written."""
    if body.get("hash") != canonical.hash_excluding(body, "hash"):
        return False
    return all(records.Record.from_json(item).verify() for item in body["records"])


def tracker_csv(source: Path, id_column: str, rows: dict[str, dict[str, Any]]) -> str:
    """The tracker export with its Status and Evidence columns set from the evidence."""
    with source.open(encoding="utf-8", newline="") as handle:
        table = list(csv.reader(handle))
    header = table[0]
    key, state, proof = header.index(id_column), header.index("Status"), header.index("Evidence")
    for line in table[1:]:
        line[state], line[proof] = rows[line[key]]["status"], rows[line[key]]["evidence"]
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows(table)
    return out.getvalue()


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def markdown(
    body: dict[str, Any], known: tracker.Tracker, gates: Mapping[str, list[str]] | None = None
) -> str:
    build = body["build"]
    totals = body["totals"]
    lines = [
        "# Acceptance evidence",
        "",
        f"Build `{build['commit'][:12]}`"
        + (" with uncommitted changes" if build["dirty"] else "")
        + f" on `{build['branch']}`. Evidence hash `{body['hash'][:16]}`.",
        "",
        "All trading results in this build are simulated. TESTED is internal evidence from "
        "automated tests; PASS also needs an independent reviewer and is never set by a test run.",
        "",
        f"{totals['tests']} tests ran, {totals['linked_tests']} of them linked to the tracker.",
        "",
        "| Status | Requirements (of 447) | Acceptance groups (of 32) |",
        "|---|---:|---:|",
    ]
    lines += [
        f"| {level} | {totals['requirements'].get(level, 0)} | {totals['groups'].get(level, 0)} |"
        for level in LEVELS
    ]
    if body["problems"]:
        lines += ["", "## Problems", ""] + [f"- {_cell(p)}" for p in body["problems"]]
    if gates:
        lines += [
            "",
            "## Release gates",
            "",
            "What still stops each stage. This is advice to people: it switches nothing on, and "
            "live trading stays off in the code.",
            "",
            "| Gate | Missing | Vetoes among them | First |",
            "|---|---:|---:|---|",
        ]
        lines += [
            f"| {gate} | {len(lacks)} | {sum(x.startswith('VETO') for x in lacks)} | "
            f"{_cell(lacks[0]) if lacks else 'Open'} |"
            for gate, lacks in gates.items()
        ]
    lines += [
        "",
        "## Acceptance groups",
        "",
        "| Group | Area | Status | Automated scenarios proven | Need outside evidence | Still needed for a pass |",
        "|---|---|---|---:|---:|---|",
    ]
    for group in known.groups.values():
        row = body["groups"][group.id]
        lines.append(
            f"| {group.id} | {_cell(group.area)} | {row['status']} | "
            f"{row['proven_scenarios']} of {row['automated_scenarios']} | "
            f"{row['external_scenarios']} | {_cell(group.still_needed)} |"
        )
    lines += ["", "## Scenarios", ""]
    for group in known.groups.values():
        lines += [
            f"### {group.id}: {group.area}",
            "",
            "| Scenario | What it proves | Due | Status | Test |",
            "|---|---|---|---|---|",
        ]
        for scenario_id, row in body["groups"][group.id]["scenarios"].items():
            tests = row["failing"] or row["passing"]
            if row["status"] == status.EXTERNAL:
                test = _cell(f"Needs: {row['needs']}")
            elif tests:
                test = f"`{tests[0]}`" + (f" and {len(tests) - 1} more" if len(tests) > 1 else "")
            else:
                test = ""
            lines.append(
                f"| {scenario_id} | {_cell(row['proves'])} | {row['due']} | {row['status']} | {test} |"
            )
        lines.append("")
    lines += [
        "## Requirements with evidence",
        "",
        "| Requirement | Status | Evidence |",
        "|---|---|---|",
    ]
    lines += [
        f"| {requirement_id} | {row['status']} | {_cell(row['evidence'])} |"
        for requirement_id, row in body["requirements"].items()
        if row["status"] != status.SPECIFIED
    ]
    return "\n".join(lines) + "\n"


def write(
    out: Path,
    body: dict[str, Any],
    known: tracker.Tracker,
    source: Path = tracker.TRACKER,
    gates: Mapping[str, list[str]] | None = None,
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "evidence.json").write_text(
        json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out / "evidence.md").write_text(markdown(body, known, gates), encoding="utf-8")
    (out / "requirements.csv").write_text(
        tracker_csv(source / "requirements.csv", "ID", body["requirements"]), encoding="utf-8"
    )
    (out / "acceptance-tests.csv").write_text(
        tracker_csv(source / "acceptance-tests.csv", "Test", body["groups"]), encoding="utf-8"
    )


def sync_tracker(body: dict[str, Any], target: Path = tracker.TRACKER) -> list[str]:
    """Bring the committed tracker export in step with the evidence. Returns what changed."""
    changed: list[str] = []
    for name, column, rows in (
        ("requirements.csv", "ID", body["requirements"]),
        ("acceptance-tests.csv", "Test", body["groups"]),
    ):
        path = target / name
        text = tracker_csv(path, column, rows)
        if text != path.read_text(encoding="utf-8"):
            path.write_text(text, encoding="utf-8")
            changed.append(name)
    return changed
