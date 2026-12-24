"""Known vulnerabilities in the packages of the lock files and in container images.

    make vulnerabilities
    uv run python tools/vulnerabilities.py images <our image>... [--theirs <image>...]

Uses OSV-Scanner (https://google.github.io/osv-scanner/), which must be on the path or named
by ``AADHI_OSV_SCANNER``. The databases of known vulnerabilities are downloaded and compared
on this machine, so no list of our packages is sent to anybody.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
LOCK_FILES = [REPO / "uv.lock", REPO / "pnpm-lock.yaml", REPO / "apps/mobile/pubspec.lock"]
HIGH = Decimal(7)
"""From this CVSS score a vulnerability is high; from 9 it is critical."""


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    advisory: str
    score: Decimal | None
    fix: bool = True
    """There is a version without it, in the same release of the same system."""

    @property
    def refused(self) -> bool:
        """High or critical. One without a score counts too: malware often has none."""
        return self.score is None or self.score >= HIGH

    def __str__(self) -> str:
        return f"{self.package} {self.version}: {self.advisory}, score {self.score or 'not given'}"


def scanner() -> str | None:
    return os.environ.get("AADHI_OSV_SCANNER") or shutil.which("osv-scanner")


def scan(lock_files: Sequence[Path]) -> list[Finding]:
    """Every known vulnerability, the worst first. A scan that did not run is an error."""
    command = ["source", "--all-packages"]
    for lock_file in lock_files:
        command += ["--lockfile", str(lock_file)]
    results = _run(command)
    read = {Path(r["source"]["path"]).resolve() for r in results if r["packages"]}
    if missing := [str(f) for f in lock_files if f.resolve() not in read]:
        raise RuntimeError(f"the scan read no packages from {', '.join(missing)}")
    return _findings(results)


def scan_image(image: str) -> list[Finding]:
    """The same for an image that Docker on this machine has, or one saved as a tar file."""
    saved = ["--archive"] if image.endswith(".tar") else []
    results = _run(["image", "--all-packages", *saved, image])
    if not any(result["packages"] for result in results):
        raise RuntimeError(f"the scan read no packages from {image}")
    return _findings(results)


def _run(arguments: list[str]) -> list[dict[str, Any]]:
    program = scanner()
    if not program:
        raise RuntimeError("OSV-Scanner is not installed: see tools/vulnerabilities.py")
    databases = Path(tempfile.gettempdir()) / "aadhi-osv"
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        command = [
            program, "scan", arguments[0], "--offline-vulnerabilities",
            "--download-offline-databases", "--local-db-path", str(databases),
            "--format", "json", "--output-file", str(report), *arguments[1:],
        ]  # fmt: skip
        run = subprocess.run(command, capture_output=True, text=True, timeout=600)
        # 0: nothing found. 1: something found. Anything else: it did not scan.
        if run.returncode not in (0, 1) or not report.exists():
            raise RuntimeError(f"the scan did not run ({run.returncode}): {run.stderr[-2000:]}")
        results: list[dict[str, Any]] = json.loads(report.read_text())["results"]
        return results


def _findings(results: list[dict[str, Any]]) -> list[Finding]:
    found = {
        Finding(
            entry["package"]["name"],
            entry["package"]["version"],
            group["ids"][0],
            Decimal(group["max_severity"]) if group.get("max_severity") else None,
            _has_fix(entry, group["ids"]),
        )
        for result in results
        for entry in result["packages"]
        for group in entry.get("groups") or []
    }
    return sorted(found, key=lambda f: (-(f.score or Decimal(10)), f.package, f.advisory))


def _has_fix(entry: dict[str, Any], advisories: list[str]) -> bool:
    """A fix in another release of the system (Debian 14 for a Debian 13 package) is none."""
    package = entry["package"]
    return any(
        "fixed" in event
        for advisory in entry["vulnerabilities"]
        if advisory["id"] in advisories
        for affected in advisory["affected"]
        if affected["package"]["name"] in (package["name"], package.get("os_package_name"))
        and affected["package"]["ecosystem"] == package["ecosystem"]
        for versions in affected.get("ranges") or []
        for event in versions["events"]
    )


def check_packages() -> int:
    found = scan(LOCK_FILES)
    for finding in found:
        print("REFUSED " if finding.refused else "noted   ", finding)
    refused = sum(finding.refused for finding in found)
    print(f"{refused} high or critical, {len(found) - refused} lower")
    return 1 if refused else 0


def check_images(ours: Sequence[str], theirs: Sequence[str]) -> int:
    """Refuse a high or critical finding with a fix in an image that we build. Images of other
    projects are only reported: we choose their version and cannot change what is in them.
    Findings without a score or a fix are counted, so that nobody takes them for none."""
    refused = 0
    for image in [*ours, *theirs]:
        found = scan_image(image)
        serious = [f for f in found if f.score is not None and f.refused]
        fixable = [f for f in serious if f.fix]
        unscored = sum(f.score is None for f in found)
        print(
            f"{image}: {len(fixable)} high or critical with a fix, "
            f"{len(serious) - len(fixable)} without one, {unscored} not scored"
        )
        for finding in fixable:
            print("   REFUSED " if image in ours else "   noted   ", finding)
        refused += len(fixable) if image in ours else 0
    return 1 if refused else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Known vulnerabilities in what we use")
    what = parser.add_subparsers(dest="what")
    images = what.add_parser("images")
    images.add_argument("ours", nargs="+")
    images.add_argument("--theirs", nargs="*", default=[])
    chosen = parser.parse_args()
    if chosen.what == "images":
        return check_images(chosen.ours, chosen.theirs)
    return check_packages()


if __name__ == "__main__":
    sys.exit(main())
