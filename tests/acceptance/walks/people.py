"""People, roles, sessions and the audit trail."""

from __future__ import annotations

import secrets

from .._platform import PASSWORD, R, Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, admin = ws.platform, ws.admin
    for name in (
        "getMe",
        "getTenant",
        "getEligibility",
        "listMembers",
        "listSessions",
        "listAccounts",
    ):
        await p.call(name, admin)
    extra = await p.call(
        "createAccount", ws.manager,
        json={"name": "Second practice", "kind": "PAPER", "base_currency": "INR"},
    )  # fmt: skip
    ws.own(extra["account_id"], account=False)
    await p.call("getAccount", ws.manager, account_id=ws.account)

    await p.step_up(admin)
    temporary = [await p.member(admin, R.TRADER_OPERATOR, accounts=(ws.account,)) for _ in range(2)]
    ws.twins[temporary[0].user_id] = temporary[1].user_id
    ws.own(*(t.user_id for t in temporary), account=False)
    invited = [
        await p.call(
            "createInvitation", admin,
            json={"email": f"{secrets.token_hex(6)}@example.com", "roles": ["RESEARCHER"]},
        )
        for _ in range(2)
    ]  # fmt: skip
    first, second = (i["invitation"]["invitation_id"] for i in invited)
    ws.twins[first] = second
    ws.own(first, second, account=False)
    await p.call("listInvitations", admin)
    await p.call("revokeInvitation", admin, invitation_id=first)
    await p.call(
        "replaceMemberRoles", admin, user_id=temporary[0].user_id,
        json={"roles": ["RESEARCHER"]},
    )  # fmt: skip
    await p.call("removeMember", admin, user_id=temporary[0].user_id)

    # A person with two sessions ends one of them. The twin is the administrator's own.
    old = {s["session_id"] for s in (await p.call("listSessions", ws.officer))["items"]}
    await p.sign_in(ws.officer)
    mine = (await p.call("listSessions", ws.officer))["items"]
    current = next(s["session_id"] for s in mine if s["current"])
    ended = next(iter(old - {current}))
    ws.twins[ended] = current
    ws.own(ended, current, account=False)
    await p.call("revokeSession", ws.officer, session_id=ended)
    someone = await p.member(admin, R.RESEARCHER)
    ws.own(someone.user_id, account=False)
    await p.step_up(someone)
    await p.call(
        "changePassword", someone,
        json={"current_password": PASSWORD, "new_password": f"{PASSWORD} changed"},
    )  # fmt: skip

    risk = await p.service("risk", ws.tenant_id)
    await p.call(
        "recordAuditEvent", risk,
        json={"actor_id": ws.officer.user_id, "actor_type": "USER", "action": "risk.reviewed",
              "resource_type": "account", "resource_id": ws.account, "correlation_id": "acceptance"},
    )  # fmt: skip
    await p.call("listAuditEvents", admin)
    assert (await p.call("verifyAuditTrail", admin))["intact"] is True


WALK = Walk(
    order=10,
    run=walk,
    everyone={
        "getMe",
        "getTenant",
        "getEligibility",
        "listSessions",
        "changePassword",
        "listAccounts",
    },
    lacks={"createAccount": R.TRADER_OPERATOR},
    keeps_own_copy={"recordAuditEvent"},
)
