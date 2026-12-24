"""Operator commands for the control service.

    python -m aadhi_control.cli migrate
    python -m aadhi_control.cli create-workspace --name "Acme Capital" --kind ORGANIZATION --admin-email a@example.com
    python -m aadhi_control.cli reset-mfa --email a@example.com
    python -m aadhi_control.cli allow-own-use-prices --email a@example.com
    python -m aadhi_control.cli withdraw-own-use-prices --email a@example.com

The beta is by invitation: ``create-workspace`` is how the first person of a workspace gets
in. It prints a one-time invitation token to hand to them. Every command is written to the
workspace's audit trail as the actor ``operator-cli``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from aadhi_contracts import models
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.db import migrations_directory as migrations_folder
from aadhi_sdk.ids import new_id

from aadhi_control import audit, identity, own_use, policy, security
from aadhi_control.routes.workspace import create_invitation_row
from aadhi_control.settings import Settings

OPERATOR = "operator-cli"


def migrations_directory() -> Path:
    directory = migrations_folder("control")
    if directory is None:
        raise RuntimeError("the control service's migrations folder was not found")
    return directory


async def create_workspace(
    db: Database, *, name: str, kind: str, admin_email: str, invitation_ttl_seconds: int
) -> models.InvitationIssued:
    """Create a workspace and the invitation for its first person."""
    email = security.normalise_email(admin_email)
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise ValueError("the workspace name must have 1 to 80 characters")
    roles = (
        list(policy.INDIVIDUAL_OWNER_ROLES) if kind == "INDIVIDUAL" else [models.Role.TENANT_ADMIN]
    )
    tenant_id = new_id("tenant")
    async with db.tenant(tenant_id) as conn:
        await conn.execute(
            "INSERT INTO tenants (tenant_id, name, kind) VALUES (%s, %s, %s)",
            [tenant_id, name, kind],
        )
        await audit.append(
            conn,
            tenant_id=tenant_id,
            actor_id=OPERATOR,
            actor_type="SYSTEM",
            action="tenant.created",
            resource_type="tenant",
            resource_id=tenant_id,
            after={"name": name, "kind": kind},
            correlation_id=OPERATOR,
        )
        return await create_invitation_row(
            conn,
            tenant_id=tenant_id,
            email=email,
            roles=roles,
            created_by=OPERATOR,
            ttl_seconds=invitation_ttl_seconds,
            actor_type="SYSTEM",
        )


async def reset_mfa(db: Database, *, email: str) -> bool:
    """Remove a person's authenticator and recovery codes and sign them out, after the
    operator checked who they are. They enrol again at their next sign-in."""
    email = security.normalise_email(email)
    async with db.no_tenant() as conn:
        user = await (
            await conn.execute("SELECT user_id FROM users WHERE email = %s", [email])
        ).fetchone()
        if user is None:
            return False
        user_id = user["user_id"]
        await conn.execute("SELECT set_config('app.user_id', %s, true)", [user_id])
        membership = await (
            await conn.execute(
                "SELECT tenant_id FROM memberships WHERE user_id = %s AND status = 'ACTIVE'",
                [user_id],
            )
        ).fetchone()
        await conn.execute("DELETE FROM recovery_codes WHERE user_id = %s", [user_id])
        await conn.execute("DELETE FROM mfa_totp WHERE user_id = %s", [user_id])
        if membership is not None:
            await conn.execute(
                "SELECT set_config('app.tenant_id', %s, true)", [membership["tenant_id"]]
            )
            await identity.revoke_sessions(conn, user_id, "MFA_RESET")
            await audit.append(
                conn,
                tenant_id=membership["tenant_id"],
                actor_id=OPERATOR,
                actor_type="SYSTEM",
                action="auth.mfa.reset",
                resource_type="user",
                resource_id=user_id,
                correlation_id=OPERATOR,
            )
    return True


async def set_own_use_prices(db: Database, *, email: str, allowed: bool) -> tuple[str, bool]:
    """Allow or withdraw prices licensed for one person's own use (ADR 0044) for the workspace
    of this person. Returns what to tell the operator, and whether it is now as asked."""
    unknown = ("No such person in an active workspace.", False)
    email = security.normalise_email(email)
    async with db.no_tenant() as conn:
        user = await (
            await conn.execute("SELECT user_id FROM users WHERE email = %s", [email])
        ).fetchone()
        if user is None:
            return unknown
        await conn.execute("SELECT set_config('app.user_id', %s, true)", [user["user_id"]])
        membership = await (
            await conn.execute(
                "SELECT tenant_id FROM memberships WHERE user_id = %s AND status = 'ACTIVE'",
                [user["user_id"]],
            )
        ).fetchone()
    if membership is None:
        return unknown
    tenant_id = membership["tenant_id"]
    async with db.tenant(tenant_id) as conn:
        change = own_use.allow if allowed else own_use.withdraw
        # The same lock as an invitation takes, so the two cannot pass each other.
        await conn.execute("SELECT 1 FROM tenants FOR UPDATE")
        if allowed and not await own_use.one_person_only(conn):
            return (
                "Refused: the workspace has more than one person or an open invitation, and "
                "these prices are for one person's own use.",
                False,
            )
        changed = await change(conn, tenant_id)
        if changed:
            await audit.append(
                conn,
                tenant_id=tenant_id,
                actor_id=OPERATOR,
                actor_type="SYSTEM",
                action="tenant.own_use_prices.allowed"
                if allowed
                else "tenant.own_use_prices.withdrawn",
                resource_type="tenant",
                resource_id=tenant_id,
                after={"scope": own_use.OWN_USE_SCOPE, "allowed": allowed},
                correlation_id=OPERATOR,
            )
    if not allowed:
        return ("Withdrawn." if changed else "This workspace did not have them.", True)
    return (
        "Allowed. It takes effect with the next access token, within ten minutes. From now on "
        "nobody else can be invited to this workspace.",
        True,
    )


async def _main(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    if not settings.database_url:
        sys.stderr.write("AADHI_DATABASE_URL is not set\n")
        return 2
    if args.command == "migrate":
        applied = await migrate(
            settings.database_url, service="control", directory=migrations_directory()
        )
        sys.stdout.write(f"applied: {', '.join(applied) or 'nothing new'}\n")
        return 0
    db = Database(settings.database_url, service="control", max_size=2)
    try:
        if args.command == "create-workspace":
            issued = await create_workspace(
                db,
                name=args.name,
                kind=args.kind,
                admin_email=args.admin_email,
                invitation_ttl_seconds=settings.invitation_ttl_seconds,
            )
            sys.stdout.write(
                f"Workspace created. Invitation for {issued.invitation.email}, valid until "
                f"{issued.invitation.expires_at.isoformat()}. Hand this over once, privately:\n"
                f"{issued.invitation_token}\n"
            )
            return 0
        if args.command == "reset-mfa":
            found = await reset_mfa(db, email=args.email)
            sys.stdout.write("Second factor reset.\n" if found else "No such person.\n")
            return 0 if found else 1
        if args.command in ("allow-own-use-prices", "withdraw-own-use-prices"):
            answer, as_asked = await set_own_use_prices(
                db, email=args.email, allowed=args.command == "allow-own-use-prices"
            )
            sys.stdout.write(f"{answer}\n")
            return 0 if as_asked else 1
    finally:
        await db.close()
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(prog="aadhi_control.cli", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations")
    workspace = commands.add_parser(
        "create-workspace", help="create a workspace and invite its first person"
    )
    workspace.add_argument("--name", required=True)
    workspace.add_argument("--kind", required=True, choices=["INDIVIDUAL", "ORGANIZATION"])
    workspace.add_argument("--admin-email", required=True)
    reset = commands.add_parser("reset-mfa", help="remove a person's second factor")
    reset.add_argument("--email", required=True)
    for command, text in (
        ("allow-own-use-prices", "allow prices licensed for one person's own use"),
        ("withdraw-own-use-prices", "withdraw prices licensed for one person's own use"),
    ):
        prices = commands.add_parser(command, help=text)
        prices.add_argument("--email", required=True, help="a person of the workspace")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
