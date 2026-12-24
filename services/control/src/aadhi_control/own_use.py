"""Prices that a provider licenses for one person's own use (ADR 0044).

The platform operator allows them for one personal workspace, on the server. Nobody else has
them, and no API changes that. A second person must never see these prices or anything made
with them, and nobody can be invited to a personal workspace. As a second line, the scope is
worked out again for every token and given only while the workspace has exactly one person.
"""

from __future__ import annotations

from aadhi_sdk.db import Connection

__all__ = ["OWN_USE_SCOPE", "allow", "one_person_only", "scopes_of", "withdraw"]

OWN_USE_SCOPE = "marketdata:exchange-internal"
"""The data service checks this scope (``aadhi_data.entitlements``)."""


async def one_person_only(conn: Connection) -> bool:
    """Whether the transaction's workspace has exactly one person and no open invitation."""
    row = await (
        await conn.execute(
            """
            SELECT (SELECT count(*) FROM memberships
                    WHERE tenant_id = shared.current_tenant_id() AND status = 'ACTIVE') = 1
               AND NOT EXISTS (SELECT 1 FROM invitations
                               WHERE tenant_id = shared.current_tenant_id()
                                 AND status = 'PENDING' AND expires_at > now()) AS alone
            """
        )
    ).fetchone()
    return row is not None and bool(row["alone"])


async def scopes_of(conn: Connection) -> list[str]:
    """The extra scopes that the tokens of the transaction's workspace carry right now."""
    rows = await (
        await conn.execute(
            "SELECT scope FROM workspace_permissions "
            "WHERE tenant_id = shared.current_tenant_id() ORDER BY scope"
        )
    ).fetchall()
    if not rows or not await one_person_only(conn):
        return []
    return [str(row["scope"]) for row in rows]


async def allow(conn: Connection, tenant_id: str) -> bool:
    """Allow the workspace own-use prices. False if it already had them."""
    done = await conn.execute(
        "INSERT INTO workspace_permissions (tenant_id, scope) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        [tenant_id, OWN_USE_SCOPE],
    )
    return done.rowcount == 1


async def withdraw(conn: Connection, tenant_id: str) -> bool:
    """Withdraw own-use prices from the workspace. False if it did not have them."""
    done = await conn.execute(
        "DELETE FROM workspace_permissions WHERE tenant_id = %s AND scope = %s",
        [tenant_id, OWN_USE_SCOPE],
    )
    return done.rowcount == 1
