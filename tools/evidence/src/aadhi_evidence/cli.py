"""Command line for the evidence tools.

    python -m aadhi_evidence report  [--strict]   write the bundle and reports of this build
    python -m aadhi_evidence verify  FILE         check that a bundle was not altered
    python -m aadhi_evidence sync                 set the tracker export from the evidence
    python -m aadhi_evidence release [GATE]       say what each release gate still lacks

`report` reads the pytest records (`--records`, default `.evidence/pytest.json`)
any JUnit results of the web runners (`--junit web=path/to/results.xml`) and the events of
the phone app's tests (`--flutter mobile=path/to/events.json`).
With `--strict` it fails when a linked test failed or did not run, when a record was altered,
or when the tracker export says more than the tests prove. `release` takes the same results and
fails while the named gate is not open.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from aadhi_evidence import junit, records, release, report, status, tracker

DEFAULT_OUT = tracker.REPO / ".evidence"


def _evidence(args: argparse.Namespace) -> tuple[status.Evidence, records.Build]:
    if args.promised and os.environ.get("CI"):
        raise SystemExit("--promised is for a developer's machine: the pipeline has the results")
    known = tracker.load()
    build = records.Build.current(tracker.REPO)
    found = report.load_records([Path(p) for p in args.records])
    for option, items, read in (
        ("--junit", args.junit, junit.read),
        ("--flutter", args.flutter, junit.read_flutter),
        ("--promised", args.promised, junit.read_promised),
    ):
        for item in items:
            runner, _, path = item.partition("=")
            if not path:
                raise SystemExit(f"{option} takes RUNNER=FILE, got {item!r}")
            found += read(Path(path), runner, known, build)
    return status.Evidence(known, found), build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evidence", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("report", "sync", "release"):
        sub = commands.add_parser(name)
        sub.add_argument("--records", action="append", default=None)
        sub.add_argument("--junit", action="append", default=[])
        sub.add_argument("--flutter", action="append", default=[])
        sub.add_argument("--promised", action="append", default=[])
        sub.add_argument("--out", default=str(DEFAULT_OUT))
        sub.add_argument("--strict", action="store_true")
    commands.choices["release"].add_argument("gate", nargs="?", choices=release.GATES)
    commands.add_parser("verify").add_argument("file")
    args = parser.parse_args(argv)

    if args.command == "verify":
        ok = report.verify_bundle(json.loads(Path(args.file).read_text(encoding="utf-8")))
        sys.stdout.write(
            "bundle is intact\n" if ok else "bundle was altered after it was written\n"
        )
        return 0 if ok else 1

    args.records = args.records or [str(DEFAULT_OUT / "pytest.json")]
    try:
        evidence, build = _evidence(args)
        register = release.load(evidence.known)
    except (junit.JUnitError, tracker.TrackerError) as error:
        sys.stderr.write(f"{error}\n")
        return 2

    if args.command == "sync":
        blocking = evidence.run_problems()
        if blocking:
            sys.stderr.write("not syncing the tracker from a run with problems:\n  ")
            sys.stderr.write("\n  ".join(blocking) + "\n")
            return 1
        changed = report.sync_tracker(report.bundle(evidence, build))
        sys.stdout.write(f"tracker export updated: {', '.join(changed) or 'no change'}\n")
        return 0

    body = report.bundle(evidence, build)
    basis = release.basis(body, evidence.known, register)
    gates = release.summary(evidence, register, datetime.now(UTC).date(), basis)
    if args.command == "release":
        sys.stdout.write(f"evidence hash for a decision: {basis or 'none, uncommitted changes'}\n")
        for gate, lacks in gates.items():
            if args.gate in (None, gate):
                sys.stdout.write(f"{gate}: {'open' if not lacks else f'{len(lacks)} missing'}\n")
                sys.stdout.writelines(f"  {reason}\n" for reason in lacks if args.gate)
        return 1 if args.gate and gates[args.gate] else 0
    report.write(Path(args.out), body, evidence.known, gates=gates)
    totals = body["totals"]
    sys.stdout.write(
        f"{totals['tests']} tests, {totals['linked_tests']} linked to the tracker\n"
        f"requirements: {totals['requirements']}\n"
        f"acceptance groups: {totals['groups']}\n"
        f"written to {args.out}\n"
    )
    if body["problems"]:
        sys.stdout.write("problems:\n  " + "\n  ".join(body["problems"]) + "\n")
        return 1 if args.strict else 0
    return 0
