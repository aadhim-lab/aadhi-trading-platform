"""Account notices: the list a person sees, and marking one as seen."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk import idempotency
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import APIRouter, Query, Request, Response

from aadhi_control import account_notices, audit, stream
from aadhi_control.context import ControlDep, CurrentCaller, now_utc
from aadhi_control.routes.alerts import VISIBLE, who
from aadhi_control.routes.workspace import decode_cursor, encode_cursor

router = APIRouter()


@router.get("/v1/account-notices", response_model=models.AccountNoticePage)
async def list_account_notices(
    caller: CurrentCaller,
    control: ControlDep,
    status: Annotated[models.AlertStatus | None, Query()] = None,
    account_id: Annotated[IdStr | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.AccountNoticePage:
    params = who(caller) | {
        "open": None if status is None else status is models.AlertStatus.OPEN,
        "account": account_id,
        "before": decode_cursor(cursor),
        "limit": limit + 1,
    }
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                f"""
                SELECT a.* FROM account_notices a
                WHERE {VISIBLE}
                  AND (%(open)s::boolean IS NULL OR (a.resolved_at IS NULL) = %(open)s)
                  AND (%(account)s::text IS NULL OR a.account_id = %(account)s)
                  AND (%(before)s::text IS NULL OR a.notice_id < %(before)s)
                ORDER BY a.notice_id DESC LIMIT %(limit)s
                """,  # noqa: S608 - fixed text, values are parameters
                params,
            )
        ).fetchall()
        total = await (
            await conn.execute(
                f"""
                SELECT count(*) AS fresh FROM account_notices a
                WHERE a.resolved_at IS NULL AND a.acknowledged_at IS NULL AND {VISIBLE}
                """,  # noqa: S608
                params,
            )
        ).fetchone()
    page = rows[:limit]
    return models.AccountNoticePage(
        items=[account_notices.model(row) for row in page],
        next_cursor=encode_cursor(page[-1]["notice_id"]) if len(rows) > limit else None,
        unacknowledged_count=int(total["fresh"]) if total else 0,
    )


@router.post("/v1/account-notices/{notice_id}/acknowledge", response_model=models.AccountNotice)
async def acknowledge_account_notice(
    notice_id: str, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    if not ID_PATTERN.match(notice_id):
        raise ApiError.not_found("Notice")
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "acknowledgeAccountNotice", {"notice_id": notice_id}
        )
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute(
                f"SELECT a.* FROM account_notices a WHERE a.notice_id = %(id)s AND {VISIBLE} FOR UPDATE",  # noqa: S608
                who(caller) | {"id": notice_id},
            )
        ).fetchone()
        if row is None:
            # Another workspace's notice, or one about an account the caller may not see.
            raise ApiError.not_found("Notice")
        if row["acknowledged_at"] is None:
            seen = {"acknowledged_at": now_utc(), "acknowledged_by": caller.user_id}
            await conn.execute(
                "UPDATE account_notices SET acknowledged_at = %(acknowledged_at)s, "
                "acknowledged_by = %(acknowledged_by)s WHERE notice_id = %(id)s",
                seen | {"id": notice_id},
            )
            row = row | seen
            changed = stream.Hint(models.StreamTopic.alerts, str(row["account_id"]))
            await stream.hint(conn, caller.tenant_id, [changed])
            await audit.append(
                conn,
                tenant_id=caller.tenant_id,
                actor_id=caller.user_id,
                action="account_notice.acknowledged",
                resource_type="account_notice",
                resource_id=notice_id,
                after={"kind": row["kind"], "subject_id": row["subject_id"]},
            )
        body = account_notices.model(row)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, body)
