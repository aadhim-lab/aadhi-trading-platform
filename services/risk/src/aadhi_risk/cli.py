"""Operator commands for the risk service.

python -m aadhi_risk.cli migrate
python -m aadhi_risk.cli permits list
python -m aadhi_risk.cli permits suspend --connector SIM --reason "..." --by "..."
python -m aadhi_risk.cli permits allow --legal-rule EQUITY:GENERATED --until 2027-03-31T23:59:59+05:30
    --evidence "..." --reason "..." --by "..."
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Any

from aadhi_sdk.db import Database, database_from_env, migrate

from aadhi_risk import permits
from aadhi_risk.context import SERVICE
from aadhi_risk.main import migrations_directory


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aadhi_risk.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply the service's database migrations")
    register = commands.add_parser(
        "permits", help="connectors and legal rules: which are in force, and until when"
    ).add_subparsers(dest="action", required=True)
    register.add_parser("list", help="every connector and legal rule on record")
    for name, text in (
        ("suspend", "refuse new exposure that depends on it, from now"),
        ("allow", "put it in force, until a date or with no end date"),
    ):
        action = register.add_parser(name, help=text)
        which = action.add_mutually_exclusive_group(required=True)
        which.add_argument("--connector", metavar="VENUE")
        which.add_argument("--legal-rule", metavar="MARKET:PRICES")
        action.add_argument("--reason", required=True)
        action.add_argument("--by", required=True, help="who decided it")
        if name == "allow":
            end = action.add_mutually_exclusive_group(required=True)
            end.add_argument("--until", type=datetime.fromisoformat, metavar="TIME")
            end.add_argument("--no-end-date", action="store_true")
            action.add_argument("--evidence", required=True, help="what it rests on")
            action.add_argument("--new", action="store_true", help="it is not on record yet")
    return parser


def _line(row: dict[str, Any], now: datetime) -> str:
    until = row["valid_until"].isoformat() if row["valid_until"] else "no end date"
    state = permits.facts(row).state(now)
    return f"{row['kind']} {row['subject']}: {state}, {until}. {row['reason']} ({row['decided_by']})\n"  # fmt: skip


async def _permits(db: Database, args: argparse.Namespace) -> str:
    now = datetime.now(UTC)
    try:
        if args.action == "list":
            async with db.no_tenant() as conn:
                return "".join(_line(row, now) for row in await permits.latest(conn))
        kind = permits.CONNECTOR if args.connector else permits.LEGAL_RULE
        subject = args.connector or args.legal_rule
        if args.action == "suspend":
            row = await permits.suspend(db, kind, subject, reason=args.reason, by=args.by, now=now)
        else:
            row = await permits.allow(
                db, kind, subject, valid_until=args.until, reason=args.reason,
                evidence=args.evidence, by=args.by, now=now, new=args.new,
            )  # fmt: skip
        return _line(row, now)
    finally:
        await db.close()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "permits":
        database = database_from_env(SERVICE)
        if database is None:
            sys.stderr.write("AADHI_DATABASE_URL is not set\n")
            return 2
        try:
            sys.stdout.write(asyncio.run(_permits(database, args)))
        except permits.PermitError as exc:
            sys.stderr.write(f"{exc}\n")
            return 1
        return 0
    dsn = os.environ.get("AADHI_DATABASE_URL", "").strip()
    if not dsn:
        sys.stderr.write("AADHI_DATABASE_URL is not set\n")
        return 2
    applied = asyncio.run(migrate(dsn, service=SERVICE, directory=migrations_directory()))
    sys.stdout.write(f"applied: {', '.join(applied) or 'nothing new'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
