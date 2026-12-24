"""Sessions and the people behind them: the database work shared by the sign-in routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from aadhi_control import own_use, policy
from aadhi_control.context import Control, new_token_id, now_utc
from aadhi_control.security import new_opaque_token

__all__ = [
    "REFRESH_KIND",
    "Member",
    "issue_session",
    "load_member",
    "revoke_sessions",
    "tokens_for",
    "user_model",
]

REFRESH_KIND = "rt1"
INVITATION_KIND = "inv1"
INVALID_CREDENTIALS = "Email or password is not correct."


class Member:
    """An active person in an active workspace, with what their tokens will carry."""

    def __init__(self, user: dict[str, Any], tenant: dict[str, Any], membership: dict[str, Any], account_ids: list[str], mfa_enrolled: bool, scopes: list[str]) -> None:  # fmt: skip
        self.user = user
        self.tenant = tenant
        self.membership = membership
        self.account_ids = account_ids
        self.mfa_enrolled = mfa_enrolled
        self.scopes = scopes

    @property
    def user_id(self) -> str:
        return str(self.user["user_id"])

    @property
    def tenant_id(self) -> str:
        return str(self.tenant["tenant_id"])

    @property
    def roles(self) -> list[models.Role]:
        return [models.Role(role) for role in self.membership["roles"]]


def user_model(user: dict[str, Any], *, mfa_enrolled: bool) -> models.User:
    return models.User(
        user_id=user["user_id"],
        display_name=user["display_name"],
        email=user["email"],
        mfa_enrolled=mfa_enrolled,
    )


def tenant_model(tenant: dict[str, Any]) -> models.Tenant:
    return models.Tenant(
        tenant_id=tenant["tenant_id"],
        name=tenant["name"],
        kind=tenant["kind"],
        created_at=tenant["created_at"],
    )


async def load_member(conn: Connection, user_id: str) -> Member | None:
    """The person as a member of the transaction's tenant, or None if they are not an
    active member of an active workspace. ``conn`` must be scoped to the tenant."""
    row = await (
        await conn.execute(
            """
            SELECT to_jsonb(u) AS "user", to_jsonb(t) AS tenant, to_jsonb(m) AS membership,
                   u.created_at AS user_created_at, t.created_at AS tenant_created_at,
                   EXISTS (SELECT 1 FROM mfa_totp x WHERE x.user_id = u.user_id AND x.status = 'ACTIVE') AS mfa_enrolled,
                   ARRAY(SELECT a.account_id FROM membership_accounts ma
                         JOIN accounts a ON a.account_id = ma.account_id AND a.status = 'ACTIVE'
                         WHERE ma.tenant_id = m.tenant_id AND ma.user_id = m.user_id
                         ORDER BY a.account_id) AS account_ids
            FROM memberships m
            JOIN users u ON u.user_id = m.user_id
            JOIN tenants t ON t.tenant_id = m.tenant_id
            WHERE m.user_id = %s AND m.tenant_id = shared.current_tenant_id()
              AND m.status = 'ACTIVE' AND u.status = 'ACTIVE' AND t.status = 'ACTIVE'
            """,
            [user_id],
        )
    ).fetchone()
    if row is None:
        return None
    tenant = dict(row["tenant"])
    tenant["created_at"] = row["tenant_created_at"]
    return Member(dict(row["user"]), tenant, dict(row["membership"]), list(row["account_ids"]), bool(row["mfa_enrolled"]), await own_use.scopes_of(conn))  # fmt: skip


def tokens_for(
    control: Control, member: Member, session_id: str, refresh_token: str
) -> models.TokenPair:
    """Sign the access token from the member's current roles and assignments."""
    roles = member.roles
    trading = bool(policy.TRADING_ROLES.intersection(roles))
    access_token, expires_in = control.access_token(
        subject=member.user_id,
        tenant_id=member.tenant_id,
        token_id=new_token_id(session_id),
        roles=roles,
        # Accounts a session may act on. A person without a trading role acts on none.
        account_ids=member.account_ids if trading else [],
        scopes=member.scopes,
        mode_ceiling=policy.mode_ceiling(roles),
    )
    return models.TokenPair(
        access_token=access_token,
        token_type="Bearer",  # noqa: S106 - the token type, not a secret
        expires_in=expires_in,
        refresh_token=refresh_token,
        refresh_expires_in=control.settings.refresh_idle_ttl_seconds,
        session_id=session_id,
    )


async def issue_session(
    conn: Connection, control: Control, member: Member, device_name: str | None
) -> models.TokenPair:
    """Start a session after both factors were verified."""
    if not member.mfa_enrolled:
        raise ApiError.mfa_required()
    session_id = new_id("session")
    refresh_token, refresh_hash = new_opaque_token(REFRESH_KIND, member.tenant_id, session_id)
    now = now_utc()
    absolute = now + timedelta(seconds=control.settings.session_max_ttl_seconds)
    idle = min(absolute, now + timedelta(seconds=control.settings.refresh_idle_ttl_seconds))
    await conn.execute(
        """
        INSERT INTO sessions (session_id, tenant_id, user_id, device_name, refresh_hash,
                              idle_expires_at, absolute_expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        [session_id, member.tenant_id, member.user_id, device_name, refresh_hash, idle, absolute],
    )
    return tokens_for(control, member, session_id, refresh_token)


async def revoke_sessions(
    conn: Connection, user_id: str, reason: str, *, keep_session_id: str | None = None
) -> int:
    """Revoke the person's sessions in the transaction's tenant. Returns how many."""
    result = await conn.execute(
        """
        UPDATE sessions SET revoked_at = now(), revoked_reason = %s
        WHERE user_id = %s AND revoked_at IS NULL AND session_id IS DISTINCT FROM %s::text
        """,
        [reason, user_id, keep_session_id],
    )
    return result.rowcount
