"""Report, per service, how much of its contract is built.

    make conformance            table for people
    make conformance ARGS=--json   machine-readable, for the daily tracker update

A service is counted as serving an operation when its app has a route with that method and
path. This says the route exists, not that it is accepted: acceptance needs the tests and
evidence in the tracker.
"""

from __future__ import annotations

import importlib
import json
import sys

from aadhi_contracts import operations
from aadhi_sdk import conformance

SERVICES = sorted({op.owner for op in operations.OPERATIONS})


def report() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for service in SERVICES:
        app = importlib.import_module(f"aadhi_{service}.main").create_app()
        beta = operations.owned_by(service, phase="beta")
        missing = conformance.missing_operations(app, service, phase="beta")
        rows.append(
            {
                "service": service,
                "beta_operations": len(beta),
                "built": len(beta) - len(missing),
                "later_operations": len(operations.owned_by(service)) - len(beta),
                "missing": [f"{op.method} {op.path}" for op in missing],
                "undeclared": sorted(
                    f"{m} {p}" for m, p in conformance.unexpected_routes(app, service)
                ),
            }
        )
    return rows


def main() -> int:
    rows = report()
    if "--json" in sys.argv:
        json.dump(rows, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    sys.stdout.write(f"{'service':<10} {'built':>5} / {'beta':<5} {'later':>5}\n")
    for row in rows:
        sys.stdout.write(
            f"{row['service']:<10} {row['built']:>5} / {row['beta_operations']:<5} "
            f"{row['later_operations']:>5}\n"
        )
    built = sum(int(str(r["built"])) for r in rows)
    total = sum(int(str(r["beta_operations"])) for r in rows)
    sys.stdout.write(f"{'total':<10} {built:>5} / {total:<5}\n")
    undeclared = [u for r in rows for u in r["undeclared"]]  # type: ignore[attr-defined]
    if undeclared:
        sys.stdout.write("routes not in the contract:\n  " + "\n  ".join(undeclared) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
