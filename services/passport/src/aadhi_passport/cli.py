"""Operator command for the passport service.

    uv run python -m aadhi_passport.cli migrate

applies ``services/passport/migrations`` with the service's own role, taken from
``AADHI_DATABASE_URL``. Run it before the service starts and after every upgrade.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from aadhi_sdk.db import migrate

SERVICE = "passport"


def migrations_directory() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "migrations"
        if (candidate / "0001_passport.sql").is_file():
            return candidate
    raise RuntimeError("the passport service's migrations folder was not found")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aadhi_passport.cli")
    parser.add_subparsers(dest="command", required=True).add_parser("migrate")
    parser.parse_args(argv)
    dsn = os.environ.get("AADHI_DATABASE_URL", "").strip()
    if not dsn:
        sys.stderr.write("AADHI_DATABASE_URL is not set\n")
        return 2
    applied = asyncio.run(migrate(dsn, service=SERVICE, directory=migrations_directory()))
    sys.stdout.write(f"applied: {', '.join(applied) or 'nothing new'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
