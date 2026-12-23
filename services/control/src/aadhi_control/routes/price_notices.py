"""Price notices: the list their owner sees, and marking one as seen."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import APIRouter, Query, Request, Response

from aadhi_control import audit, price_notices, stream
from aadhi_control.context import ControlDep, CurrentCaller, now_utc
from aadhi_control.routes.workspace import decode_cursor, encode_cursor

router = APIRouter()


@router.get("/v1/price-notices", response_model=models.PriceNoticePage)
async def list_price_notices(
    caller: CurrentCaller,
    control: ControlDep,
    status: Annotated[models.AlertStatus | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.PriceNoticePage:
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT * FROM price_notices
                WHERE user_id = %(user)s
                  AND (%(open)s::boolean IS NULL OR (acknowledged_at IS NULL) = %(open)s)
                  AND (%(before)s::text IS NULL OR notice_id < %(before)s)
                ORDER BY notice_id DESC LIMIT %(limit)s
                """,
                {
                    "user": caller.user_id,
                    "open": None if status is None else status is models.AlertStatus.OPEN,
                    "before": decode_cursor(cursor),
                    "limit": limit + 1,
                },
            )
        ).fetchall()
        total = await (
            await conn.execute(
                "SELECT count(*) AS fresh FROM price_notices "
                "WHERE user_id = %s AND acknowledged_at IS NULL",
                [caller.user_id],
            )
        ).fetchone()
    page = rows[:limit]
    return models.PriceNoticePage(
        items=[price_notices.model(row) for row in page],
        next_cursor=encode_cursor(page[-1]["notice_id"]) if len(rows) > limit else None,
        unacknowledged_count=int(total["fresh"]) if total else 0,
    )


@router.post("/v1/price-notices/{notice_id}/acknowledge", response_model=models.PriceNotice)
async def acknowledge_price_notice(
    notice_id: str, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    if not ID_PATTERN.match(notice_id):
        raise ApiError.not_found("Price notice")
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "acknowledgePriceNotice", {"notice_id": notice_id}
        )
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute(
                "SELECT * FROM price_notices WHERE notice_id = %s AND user_id = %s FOR UPDATE",
                [notice_id, caller.user_id],
            )
        ).fetchone()
        if row is None:
            raise ApiError.not_found("Price notice")
        if row["acknowledged_at"] is None:
            now = now_utc()
            await conn.execute(
                "UPDATE price_notices SET acknowledged_at = %s WHERE notice_id = %s",
                [now, notice_id],
            )
            row = row | {"acknowledged_at": now}
            changed = stream.Hint(models.StreamTopic.alerts, user_id=caller.user_id)
            await stream.hint(conn, caller.tenant_id, [changed])
            await audit.append(
                conn,
                tenant_id=caller.tenant_id,
                actor_id=caller.user_id,
                action="price_notice.acknowledged",
                resource_type="price_notice",
                resource_id=notice_id,
                after={"price_alert_id": row["price_alert_id"]},
            )
        body = price_notices.model(row)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, body)
