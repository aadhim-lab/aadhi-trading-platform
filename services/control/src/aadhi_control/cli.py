"""Operator commands for the control service.

    python -m aadhi_control.cli migrate
    python -m aadhi_control.cli create-workspace --name "Acme Capital" --kind ORGANIZATION --admin-email a@example.com
    python -m aadhi_control.cli invite-testers --web <address of the web app> a@example.com b@example.com
    python -m aadhi_control.cli reset-mfa --email a@example.com
    python -m aadhi_control.cli make-personal --email a@example.com
    python -m aadhi_control.cli allow-own-use-prices --email a@example.com
    python -m aadhi_control.cli withdraw-own-use-prices --email a@example.com
    python -m aadhi_control.cli connect-sign-in --email admin@example.com --issuer <its address> --client-id aadhi < secret
    python -m aadhi_control.cli disconnect-sign-in --email admin@example.com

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

from aadhi_control import audit, identity, openid, own_use, policy, security
from aadhi_control.routes import organization
from aadhi_control.routes.workspace import create_invitation_row
from aadhi_control.settings import Settings

OPERATOR = "operator-cli"
UNKNOWN = "No such person in an active workspace."


def migrations_directory() -> Path:
    directory = migrations_folder("control")
    if directory is None:
        raise RuntimeError("the control service's migrations folder was not found")
    return directory


async def create_workspace(
    db: Database,
    *,
    name: str,
    kind: str,
    admin_email: str,
    invitation_ttl_seconds: int,
    tester: bool = False,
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
            notice_required=tester,
        )


async def invite_testers(
    db: Database, *, emails: list[str], invitation_ttl_seconds: int
) -> list[tuple[str, models.InvitationIssued | None]]:
    """A personal workspace and an invitation for each person (ADR 0045), in the order given.
    None for somebody who already has an account. No email is sent."""
    # All addresses are checked first, so a typing error creates nothing.
    wanted = list(dict.fromkeys(security.normalise_email(email) for email in emails))
    issued: list[tuple[str, models.InvitationIssued | None]] = []
    for email in wanted:
        async with db.no_tenant() as conn:
            known = await (
                await conn.execute("SELECT 1 FROM users WHERE email = %s", [email])
            ).fetchone()
        invitation = None
        if known is None:
            invitation = await create_workspace(
                db,
                name="My test workspace",
                kind="INDIVIDUAL",
                admin_email=email,
                invitation_ttl_seconds=invitation_ttl_seconds,
                tester=True,
            )
        issued.append((email, invitation))
    return issued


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


async def _person_and_tenant(db: Database, email: str) -> tuple[str, str] | None:
    """The user and the workspace of the active member with this email address."""
    async with db.no_tenant() as conn:
        user = await (
            await conn.execute(
                "SELECT user_id FROM users WHERE email = %s", [security.normalise_email(email)]
            )
        ).fetchone()
        if user is None:
            return None
        await conn.execute("SELECT set_config('app.user_id', %s, true)", [user["user_id"]])
        membership = await (
            await conn.execute(
                "SELECT tenant_id FROM memberships WHERE user_id = %s AND status = 'ACTIVE'",
                [user["user_id"]],
            )
        ).fetchone()
    return None if membership is None else (user["user_id"], membership["tenant_id"])


async def make_personal(db: Database, *, email: str) -> tuple[str, bool]:
    """Turn an organization with one person into that person's own workspace, in which they
    trade in simulation themselves. Returns what to tell the operator, and whether it is now a
    personal workspace. The person signs in again, with the same password and authenticator."""
    found = await _person_and_tenant(db, email)
    if found is None:
        return UNKNOWN, False
    user_id, tenant_id = found
    async with db.tenant(tenant_id) as conn:
        # The same lock as an invitation takes, so the two cannot pass each other.
        tenant = await (await conn.execute("SELECT kind FROM tenants FOR UPDATE")).fetchone()
        if tenant is not None and tenant["kind"] == "INDIVIDUAL":
            return "This is a personal workspace already.", True
        if not await own_use.one_person_only(conn):
            return "Refused: the workspace has more than one person or an open invitation.", False
        before = await (
            await conn.execute("SELECT roles FROM memberships WHERE user_id = %s", [user_id])
        ).fetchone()
        roles = [role.value for role in policy.INDIVIDUAL_OWNER_ROLES]
        await conn.execute(
            "UPDATE tenants SET kind = 'INDIVIDUAL' WHERE tenant_id = %s", [tenant_id]
        )
        await conn.execute("UPDATE memberships SET roles = %s WHERE user_id = %s", [roles, user_id])
        # Accounts opened as an administrator belong to nobody yet.
        await conn.execute(
            "INSERT INTO membership_accounts (tenant_id, user_id, account_id) "
            "SELECT tenant_id, %s, account_id FROM accounts WHERE tenant_id = %s "
            "ON CONFLICT DO NOTHING",
            [user_id, tenant_id],
        )
        await identity.revoke_sessions(conn, user_id, "ROLES_CHANGED")
        await audit.append(
            conn,
            tenant_id=tenant_id,
            actor_id=OPERATOR,
            actor_type="SYSTEM",
            action="tenant.made_personal",
            resource_type="tenant",
            resource_id=tenant_id,
            before={"kind": "ORGANIZATION", "roles": list(before["roles"]) if before else []},
            after={"kind": "INDIVIDUAL", "roles": roles},
            correlation_id=OPERATOR,
        )
    return "This is a personal workspace now. Sign in again to use it.", True


async def set_own_use_prices(db: Database, *, email: str, allowed: bool) -> tuple[str, bool]:
    """Allow or withdraw prices licensed for one person's own use (ADR 0044) for the workspace
    of this person. Returns what to tell the operator, and whether it is now as asked."""
    found = await _person_and_tenant(db, email)
    if found is None:
        return UNKNOWN, False
    _, tenant_id = found
    async with db.tenant(tenant_id) as conn:
        change = own_use.allow if allowed else own_use.withdraw
        tenant = await (await conn.execute("SELECT kind FROM tenants")).fetchone()
        if allowed and (tenant is None or tenant["kind"] != "INDIVIDUAL"):
            return (
                "Refused: these prices are for one person's own use, and this workspace is an "
                "organization. See make-personal.",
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
        "Allowed. It takes effect with the next access token, within ten minutes.",
        True,
    )


async def connect_sign_in(
    db: Database,
    box: security.SecretBox,
    *,
    email: str,
    issuer: str,
    client_id: str,
    client_secret: str,
    emails_verified: bool = False,
    local: bool = False,
) -> tuple[str, str | None]:
    """Connect the identity provider of an organization to its workspace (ADR 0065), in place of
    the one before. Returns what to tell the operator, and the code for the members."""
    try:
        openid.checked_address(issuer, local=local)
    except openid.ProviderRefused:
        return "Refused: the issuer must be a plain https address.", None
    if not client_id.strip() or not client_secret.strip():
        return "Refused: the client ID and the client secret are both needed.", None
    found = await _person_and_tenant(db, email)
    if found is None:
        return UNKNOWN, None
    _, tenant_id = found
    provider_id = new_id("identity_provider")
    async with db.tenant(tenant_id) as conn:
        tenant = await (await conn.execute("SELECT kind FROM tenants FOR UPDATE")).fetchone()
        if tenant is None or tenant["kind"] != "ORGANIZATION":
            return "Refused: only an organization has its own identity provider.", None
        await conn.execute("DELETE FROM identity_providers")
        await conn.execute(
            """
            INSERT INTO identity_providers
              (provider_id, tenant_id, issuer, client_id, client_secret_enc, emails_verified)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                provider_id, tenant_id, issuer, client_id.strip(),
                box.seal(client_secret.strip().encode(), owner=provider_id), emails_verified,
            ],
        )  # fmt: skip
        await audit.append(
            conn,
            tenant_id=tenant_id,
            actor_id=OPERATOR,
            actor_type="SYSTEM",
            action="tenant.identity_provider.connected",
            resource_type="identity_provider",
            resource_id=provider_id,
            after={"issuer": issuer, "client_id": client_id.strip(),
                   "emails_verified": emails_verified},
            correlation_id=OPERATOR,
        )  # fmt: skip
    return "Connected.", organization.organization_code(tenant_id, provider_id)


async def disconnect_sign_in(db: Database, *, email: str) -> tuple[str, bool]:
    """Members use their password again. Sessions that are open stay open."""
    found = await _person_and_tenant(db, email)
    if found is None:
        return UNKNOWN, False
    _, tenant_id = found
    async with db.tenant(tenant_id) as conn:
        removed = await (
            await conn.execute("DELETE FROM identity_providers RETURNING provider_id")
        ).fetchone()
        if removed is None:
            return "No identity provider was connected.", True
        await audit.append(
            conn,
            tenant_id=tenant_id,
            actor_id=OPERATOR,
            actor_type="SYSTEM",
            action="tenant.identity_provider.disconnected",
            resource_type="identity_provider",
            resource_id=removed["provider_id"],
            correlation_id=OPERATOR,
        )
    return "Disconnected.", True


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
        if args.command == "invite-testers":
            for email, invited in await invite_testers(
                db, emails=args.emails, invitation_ttl_seconds=settings.invitation_ttl_seconds
            ):
                if invited is None:
                    sys.stdout.write(f"{email}\n  has an account already\n\n")
                    continue
                until = invited.invitation.expires_at.strftime("%d %B %Y, %H:%M UTC")
                sys.stdout.write(
                    f"{email}  (until {until})\n"
                    f"  {args.web}/accept-invitation?token={invited.invitation_token}\n\n"
                )
            sys.stdout.write(
                "Send each person their own link privately. A link works once. No email was sent.\n"
            )
            return 0
        if args.command == "reset-mfa":
            found = await reset_mfa(db, email=args.email)
            sys.stdout.write("Second factor reset.\n" if found else "No such person.\n")
            return 0 if found else 1
        if args.command == "make-personal":
            answer, as_asked = await make_personal(db, email=args.email)
            sys.stdout.write(f"{answer}\n")
            return 0 if as_asked else 1
        if args.command in ("allow-own-use-prices", "withdraw-own-use-prices"):
            answer, as_asked = await set_own_use_prices(
                db, email=args.email, allowed=args.command == "allow-own-use-prices"
            )
            sys.stdout.write(f"{answer}\n")
            return 0 if as_asked else 1
        if args.command == "connect-sign-in":
            if settings.data_key is None:
                sys.stderr.write("AADHI_CONTROL_DATA_KEY is not set\n")
                return 2
            answer, code = await connect_sign_in(
                db,
                security.SecretBox(settings.data_key),
                email=args.email,
                issuer=args.issuer,
                client_id=args.client_id,
                client_secret=sys.stdin.readline(),
                emails_verified=args.emails_verified,
                local=settings.development,
            )
            sys.stdout.write(f"{answer}\n")
            if code is None:
                return 1
            web = (settings.web_url or "<address of the web app>").rstrip("/")
            back = f"{web}{organization.RETURN_PAGE}/{code.rpartition('.')[2]}"
            sys.stdout.write(
                f"Return address to register at the provider, and no other: {back}\n"
                f"Code for the members: {code}\n"
                f"Or as a link: {web}/sign-in?organization={code}\n"
                "The provider's hosts must be in AADHI_SIGN_IN_HOSTS.\n"
            )
            return 0
        if args.command == "disconnect-sign-in":
            answer, as_asked = await disconnect_sign_in(db, email=args.email)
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
    testers = commands.add_parser(
        "invite-testers", help="a personal workspace and a private link for each person"
    )
    testers.add_argument("--web", required=True, help="the address of the web app")
    testers.add_argument("emails", nargs="+")
    reset = commands.add_parser("reset-mfa", help="remove a person's second factor")
    reset.add_argument("--email", required=True)
    for command, text in (
        ("make-personal", "turn an organization with one person into their own workspace"),
        ("allow-own-use-prices", "allow prices licensed for one person's own use"),
        ("withdraw-own-use-prices", "withdraw prices licensed for one person's own use"),
    ):
        prices = commands.add_parser(command, help=text)
        prices.add_argument("--email", required=True, help="a person of the workspace")
    connect = commands.add_parser(
        "connect-sign-in",
        help="connect an organization's identity provider; the client secret is read from input",
    )
    connect.add_argument("--email", required=True, help="a person of the workspace")
    connect.add_argument("--issuer", required=True)
    connect.add_argument("--client-id", required=True)
    connect.add_argument(
        "--emails-verified",
        action="store_true",
        help="only administrators of the provider can set an address, and it does not say so",
    )
    disconnect = commands.add_parser("disconnect-sign-in", help="back to passwords")
    disconnect.add_argument("--email", required=True, help="a person of the workspace")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
