"""Operator commands for the risk service.

python -m aadhi_risk.cli migrate
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from aadhi_sdk.db import migrate

from aadhi_risk.context import SERVICE
from aadhi_risk.main import migrations_directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aadhi_risk.cli")
    parser.add_subparsers(dest="command", required=True).add_parser(
        "migrate", help="apply the service's database migrations"
    )
    parser.parse_args(argv)
    dsn = os.environ.get("AADHI_DATABASE_URL", "").strip()
    if not dsn:
        sys.stderr.write("AADHI_DATABASE_URL is not set\n")
        return 2
    applied = asyncio.run(migrate(dsn, service=SERVICE, directory=migrations_directory()))
    sys.stdout.write(f"applied: {', '.join(applied) or 'nothing new'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
