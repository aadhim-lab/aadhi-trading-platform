"""The workspace: who the caller is, its members, their roles and invitations."""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import date, timedelta
from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import eligibility, idempotency
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN, new_id
from aadhi_sdk.safety import LIVE_TRADING_ENABLED
from fastapi import APIRouter, Query, Request, Response

from aadhi_control import audit, identity, own_use, policy, product_analytics, security
from aadhi_control.context import (
    Caller,
    ControlDep,
    CurrentCaller,
    SteppedUpCaller,
    now_utc,
    require_any_role,
)

router = APIRouter()

ADMINS = frozenset({models.Role.TENANT_ADMIN})
MAX_ACCOUNTS_PER_MEMBER = 100
MAX_PENDING_INVITATIONS = 200
MAX_USAGE_PERIOD = timedelta(days=92)


def encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> str | None:
    if not cursor:
        return None
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError.validation("The cursor is not valid.") from exc


@router.get("/v1/brand", response_model=models.Brand, response_model_exclude_none=True)
async def get_brand(control: ControlDep) -> models.Brand:
    return control.brand()


@router.get("/v1/me", response_model=models.Me)
async def get_me(caller: CurrentCaller, control: ControlDep) -> models.Me:
    async with control.db.tenant(caller.tenant_id) as conn:
        member = await identity.load_member(conn, caller.user_id)
    if member is None:
        raise ApiError.unauthenticated("Sign in again.")
    return models.Me(
        user=identity.user_model(member.user, mfa_enrolled=member.mfa_enrolled),
        tenant=identity.tenant_model(member.tenant),
        membership=models.Membership(
            tenant_id=member.tenant_id, user_id=member.user_id, roles=member.roles
        ),
        mode_ceiling=policy.mode_ceiling(member.roles),
        live_trading_enabled=LIVE_TRADING_ENABLED,
        surfaces=policy.surfaces(member.roles),
    )


@router.get("/v1/eligibility", response_model=models.EligibilityMatrix)
async def get_eligibility(caller: CurrentCaller) -> models.EligibilityMatrix:
    rules = eligibility.matrix()
    confirmed = all(rule.legal_review is models.LegalReview.CONFIRMED for rule in rules)
    return models.EligibilityMatrix(
        version=eligibility.VERSION,
        legal_review=models.LegalReview.CONFIRMED if confirmed else models.LegalReview.UNCONFIRMED,
        items=[models.EligibilityRule.model_validate(asdict(rule)) for rule in rules],
    )


@router.get("/v1/usage", response_model=models.Usage, response_model_by_alias=True)
async def get_usage(
    caller: CurrentCaller,
    control: ControlDep,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
) -> models.Usage:
    require_any_role(caller, policy.AUDIT_READERS)
    if not timedelta(0) <= last - first <= MAX_USAGE_PERIOD:
        raise ApiError.validation("Choose a period of at most 92 days, with from before to.")
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                "SELECT day, meter, quantity FROM usage_daily WHERE day BETWEEN %s AND %s "
                "ORDER BY day, meter",
                [first, last],
            )
        ).fetchall()
    totals = {meter.value: 0 for meter in models.UsageMeter}
    for row in rows:
        totals[row["meter"]] += row["quantity"]
    return models.Usage.model_validate(
        {
            "from": first,
            "to": last,
            "days": rows,
            "totals": [{"meter": m, "quantity": q} for m, q in totals.items()],
        }
    )


@router.get("/v1/tenant", response_model=models.Tenant)
async def get_tenant(caller: CurrentCaller, control: ControlDep) -> models.Tenant:
    async with control.db.tenant(caller.tenant_id) as conn:
        tenant = await (await conn.execute("SELECT * FROM tenants")).fetchone()
    if tenant is None:
        raise ApiError.not_found("Workspace")
    return identity.tenant_model(tenant)


# Members ---------------------------------------------------------------------------------

_MEMBER_SQL = """
    SELECT u.user_id, u.display_name, u.email, m.roles, m.joined_at,
           EXISTS (SELECT 1 FROM mfa_totp x WHERE x.user_id = u.user_id AND x.status = 'ACTIVE') AS mfa_enrolled,
           ARRAY(SELECT ma.account_id FROM membership_accounts ma
                 WHERE ma.tenant_id = m.tenant_id AND ma.user_id = m.user_id
                 ORDER BY ma.account_id) AS account_ids
    FROM memberships m JOIN users u ON u.user_id = m.user_id
    WHERE m.tenant_id = shared.current_tenant_id() AND m.status = 'ACTIVE'
"""


def _member(row: dict[str, Any]) -> models.Member:
    return models.Member(
        user=identity.user_model(row, mfa_enrolled=bool(row["mfa_enrolled"])),
        roles=[models.Role(role) for role in row["roles"]],
        account_ids=list(row["account_ids"]),
        joined_at=row["joined_at"],
    )


async def _one_member(conn: Connection, user_id: str, *, lock: bool = False) -> dict[str, Any]:
    if not ID_PATTERN.match(user_id):
        raise ApiError.not_found("Member")
    if lock:
        await conn.execute(
            "SELECT 1 FROM memberships WHERE user_id = %s AND status = 'ACTIVE' FOR UPDATE",
            [user_id],
        )
    row = await (await conn.execute(_MEMBER_SQL + " AND m.user_id = %s", [user_id])).fetchone()
    if row is None:
        # Also the answer for a person in another workspace: their existence is not revealed.
        raise ApiError.not_found("Member")
    return row


@router.get("/v1/members", response_model=models.MemberPage)
async def list_members(
    caller: CurrentCaller,
    control: ControlDep,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.MemberPage:
    require_any_role(caller, ADMINS)
    after = decode_cursor(cursor) or ""
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                _MEMBER_SQL + " AND m.user_id > %s ORDER BY m.user_id LIMIT %s", [after, limit + 1]
            )
        ).fetchall()
    page = rows[:limit]
    return models.MemberPage(
        items=[_member(row) for row in page],
        next_cursor=encode_cursor(page[-1]["user_id"]) if len(rows) > limit else None,
    )


def _not_self(caller: Caller, user_id: str) -> None:
    if user_id == caller.user_id:
        # Nobody grants themselves a role, an account or removes the last administrator.
        raise ApiError.forbidden("Another administrator has to make this change for you.")


@router.put("/v1/members/{user_id}/roles", response_model=models.Member)
async def replace_member_roles(
    user_id: str,
    body: models.MemberRolesReplace,
    request: Request,
    caller: SteppedUpCaller,
    control: ControlDep,
) -> Response:
    require_any_role(caller, ADMINS)
    _not_self(caller, user_id)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn,
            caller.tenant_id,
            key,
            "replaceMemberRoles",
            {"user_id": user_id, "body": body.to_wire()},
        )
        if replay is not None:
            return replay.response()
        tenant = await (await conn.execute("SELECT kind FROM tenants")).fetchone()
        before = await _one_member(conn, user_id, lock=True)
        roles = policy.check_roles(tenant["kind"] if tenant else "", body.roles)
        await conn.execute(
            "UPDATE memberships SET roles = %s WHERE user_id = %s AND status = 'ACTIVE'",
            [[role.value for role in roles], user_id],
        )
        if not policy.TRADING_ROLES.intersection(roles):
            # Without a trading role a person acts on no account.
            await conn.execute("DELETE FROM membership_accounts WHERE user_id = %s", [user_id])
        # New roles take effect at once: the person signs in again.
        await identity.revoke_sessions(conn, user_id, "ROLES_CHANGED")
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="member.roles.changed",
            resource_type="membership",
            resource_id=user_id,
            before={"roles": list(before["roles"])},
            after={"roles": [role.value for role in roles]},
        )
        member = _member(await _one_member(conn, user_id))
        return await idempotency.complete(conn, caller.tenant_id, key, 200, member)


@router.put("/v1/members/{user_id}/accounts", response_model=models.Member)
async def replace_member_accounts(
    user_id: str,
    body: models.MemberAccountsReplace,
    request: Request,
    caller: SteppedUpCaller,
    control: ControlDep,
) -> Response:
    require_any_role(caller, ADMINS)
    _not_self(caller, user_id)
    key = idempotency.key_of(request)
    wanted = sorted(set(body.account_ids))
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn,
            caller.tenant_id,
            key,
            "replaceMemberAccounts",
            {"user_id": user_id, "body": body.to_wire()},
        )
        if replay is not None:
            return replay.response()
        before = await _one_member(conn, user_id, lock=True)
        if wanted and not policy.TRADING_ROLES.intersection(
            models.Role(role) for role in before["roles"]
        ):
            raise ApiError.validation("Give this person a trading role before assigning accounts.")
        known = await (
            await conn.execute(
                "SELECT account_id FROM accounts WHERE account_id = ANY(%s) AND status <> 'CLOSED'",
                [wanted],
            )
        ).fetchall()
        if len(known) != len(wanted):
            # Includes accounts of another workspace, which this transaction cannot see.
            raise ApiError.not_found("Account")
        await conn.execute("DELETE FROM membership_accounts WHERE user_id = %s", [user_id])
        for account_id in wanted:
            await conn.execute(
                "INSERT INTO membership_accounts (tenant_id, user_id, account_id) VALUES (%s, %s, %s)",
                [caller.tenant_id, user_id, account_id],
            )
        await identity.revoke_sessions(conn, user_id, "ACCOUNTS_CHANGED")
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="member.accounts.changed",
            resource_type="membership",
            resource_id=user_id,
            before={"account_ids": list(before["account_ids"])},
            after={"account_ids": wanted},
        )
        member = _member(await _one_member(conn, user_id))
        return await idempotency.complete(conn, caller.tenant_id, key, 200, member)


@router.delete("/v1/members/{user_id}", status_code=204)
async def remove_member(
    user_id: str, request: Request, caller: SteppedUpCaller, control: ControlDep
) -> Response:
    require_any_role(caller, ADMINS)
    _not_self(caller, user_id)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(conn, caller.tenant_id, key, "removeMember", user_id)
        if replay is not None:
            return replay.response()
        before = await _one_member(conn, user_id, lock=True)
        await conn.execute("DELETE FROM membership_accounts WHERE user_id = %s", [user_id])
        await conn.execute(
            "UPDATE memberships SET status = 'REMOVED' WHERE user_id = %s AND status = 'ACTIVE'",
            [user_id],
        )
        await identity.revoke_sessions(conn, user_id, "MEMBER_REMOVED")
        await product_analytics.forget(conn, user_id)
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="member.removed",
            resource_type="membership",
            resource_id=user_id,
            before={"roles": list(before["roles"])},
        )
        return await idempotency.complete(conn, caller.tenant_id, key, 204)


# Invitations -----------------------------------------------------------------------------


def _invitation(row: dict[str, Any]) -> models.Invitation:
    status = row["status"]
    if status == "PENDING" and row["expires_at"] <= now_utc():
        status = "EXPIRED"
    return models.Invitation(
        invitation_id=row["invitation_id"],
        email=row["email"],
        roles=[models.Role(role) for role in row["roles"]],
        status=status,
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


async def create_invitation_row(
    conn: Connection,
    *,
    tenant_id: str,
    email: str,
    roles: list[models.Role],
    created_by: str,
    ttl_seconds: int,
    actor_type: str = "USER",
) -> models.InvitationIssued:
    """Create an invitation and its one-time token. An earlier pending invitation for the
    same email is withdrawn, so only the newest token works."""
    await conn.execute(
        "UPDATE invitations SET status = 'REVOKED' WHERE email = %s AND status = 'PENDING'", [email]
    )
    invitation_id = new_id("invitation")
    token, token_hash = security.new_opaque_token(
        identity.INVITATION_KIND, tenant_id, invitation_id
    )
    row = await (
        await conn.execute(
            """
            INSERT INTO invitations (invitation_id, tenant_id, email, roles, token_hash, created_by, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
            [
                invitation_id,
                tenant_id,
                email,
                [role.value for role in roles],
                token_hash,
                created_by,
                now_utc() + timedelta(seconds=ttl_seconds),
            ],
        )
    ).fetchone()
    if row is None:
        raise RuntimeError("invitation was not stored")
    await audit.append(
        conn,
        tenant_id=tenant_id,
        actor_id=created_by,
        actor_type=actor_type,
        action="invitation.created",
        resource_type="invitation",
        resource_id=invitation_id,
        after={"email": email, "roles": [role.value for role in roles]},
    )
    return models.InvitationIssued(invitation=_invitation(row), invitation_token=token)


@router.post("/v1/invitations", status_code=201, response_model=models.InvitationIssued)
async def create_invitation(
    body: models.InvitationCreate, request: Request, caller: SteppedUpCaller, control: ControlDep
) -> Response:
    require_any_role(caller, ADMINS)
    email = security.normalise_email(body.email)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(conn, caller.tenant_id, key, "createInvitation", body)
        if replay is not None:
            return replay.response()
        tenant = await (await conn.execute("SELECT kind FROM tenants FOR UPDATE")).fetchone()
        roles = policy.check_roles(tenant["kind"] if tenant else "", body.roles)
        if await own_use.ever_allowed(conn):
            raise ApiError.conflict(
                "This workspace uses prices that only you may see, so nobody else can join it. "
                "Ask the platform operator for a separate workspace for your colleagues."
            )
        pending = await (
            await conn.execute(
                "SELECT count(*) AS n FROM invitations WHERE status = 'PENDING' AND expires_at > now()"
            )
        ).fetchone()
        if pending and int(pending["n"]) >= MAX_PENDING_INVITATIONS:
            raise ApiError.conflict("Too many open invitations. Withdraw some first.")
        issued = await create_invitation_row(
            conn,
            tenant_id=caller.tenant_id,
            email=email,
            roles=roles,
            created_by=caller.user_id,
            ttl_seconds=control.settings.invitation_ttl_seconds,
        )
        # The token is shown once: a replay of this request does not show it again.
        stored = issued.to_wire() | {"invitation_token": ""}
        await idempotency.complete(conn, caller.tenant_id, key, 201, stored)
    return Response(issued.model_dump_json(), status_code=201, media_type="application/json")


@router.get("/v1/invitations", response_model=models.InvitationList)
async def list_invitations(caller: CurrentCaller, control: ControlDep) -> models.InvitationList:
    require_any_role(caller, ADMINS)
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute("SELECT * FROM invitations ORDER BY created_at DESC LIMIT 500")
        ).fetchall()
    return models.InvitationList(items=[_invitation(row) for row in rows])


@router.delete("/v1/invitations/{invitation_id}", status_code=204)
async def revoke_invitation(
    invitation_id: str, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    require_any_role(caller, ADMINS)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "revokeInvitation", invitation_id
        )
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute(
                "UPDATE invitations SET status = 'REVOKED' WHERE invitation_id = %s AND status = 'PENDING' RETURNING email",
                [invitation_id],
            )
        ).fetchone()
        if row is None:
            raise ApiError.not_found("Invitation")
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="invitation.revoked",
            resource_type="invitation",
            resource_id=invitation_id,
        )
        return await idempotency.complete(conn, caller.tenant_id, key, 204)
