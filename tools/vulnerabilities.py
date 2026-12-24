"""Known vulnerabilities in the packages of the lock files.

    make vulnerabilities

Uses OSV-Scanner (https://google.github.io/osv-scanner/), which must be on the path or named
by ``AADHI_OSV_SCANNER``. The databases of known vulnerabilities are downloaded and compared
on this machine, so no list of our packages is sent to anybody.
"""

from __future__ import annotations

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
    program = scanner()
    if not program:
        raise RuntimeError("OSV-Scanner is not installed: see tools/vulnerabilities.py")
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        command = [
            program, "scan", "source", "--offline-vulnerabilities", "--download-offline-databases",
            "--local-db-path", folder, "--all-packages", "--format", "json",
            "--output-file", str(report),
        ]  # fmt: skip
        for lock_file in lock_files:
            command += ["--lockfile", str(lock_file)]
        run = subprocess.run(command, capture_output=True, text=True, timeout=300)
        # 0: nothing found. 1: something found. Anything else: it did not scan.
        if run.returncode not in (0, 1) or not report.exists():
            raise RuntimeError(f"the scan did not run ({run.returncode}): {run.stderr[-2000:]}")
        results = json.loads(report.read_text())["results"]
    read = {Path(r["source"]["path"]).resolve() for r in results if r["packages"]}
    if missing := [str(f) for f in lock_files if f.resolve() not in read]:
        raise RuntimeError(f"the scan read no packages from {', '.join(missing)}")
    found = {
        Finding(
            entry["package"]["name"],
            entry["package"]["version"],
            group["ids"][0],
            Decimal(group["max_severity"]) if group.get("max_severity") else None,
        )
        for result in results
        for entry in result["packages"]
        for group in entry.get("groups") or []
    }
    return sorted(found, key=lambda f: (-(f.score or Decimal(10)), f.package, f.advisory))


def main() -> int:
    found = scan(LOCK_FILES)
    for finding in found:
        print("REFUSED " if finding.refused else "noted   ", finding)
    refused = sum(finding.refused for finding in found)
    print(f"{refused} high or critical, {len(found) - refused} lower")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
