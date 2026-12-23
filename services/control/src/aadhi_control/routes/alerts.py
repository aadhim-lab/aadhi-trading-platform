"""Alerts: the list a person sees, acknowledging one, and the intake for events."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk import idempotency
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import APIRouter, Depends, Query, Request, Response

from aadhi_control import alerts, audit, policy, stream
from aadhi_control.context import Caller, ControlDep, CurrentCaller, now_utc
from aadhi_control.routes.trail import internal_only
from aadhi_control.routes.workspace import decode_cursor, encode_cursor

router = APIRouter()
internal = APIRouter(dependencies=[Depends(internal_only)])

# The same rule as for accounts: an overseer sees everything; anyone else sees what concerns
# the workspace and the accounts assigned to them. A personal alert is its owner's alone.
_VISIBLE = """
    (a.user_id IS NULL OR a.user_id = %(user)s)
    AND (%(all)s OR a.account_id IS NULL
     OR EXISTS (SELECT 1 FROM membership_accounts ma
                WHERE ma.account_id = a.account_id AND ma.user_id = %(user)s))
"""


def _who(caller: Caller) -> dict[str, object]:
    return {
        "all": caller.principal.has_any_role(policy.ACCOUNT_OVERSEERS),
        "user": caller.user_id,
    }


@router.get("/v1/alerts", response_model=models.AlertPage)
async def list_alerts(
    caller: CurrentCaller,
    control: ControlDep,
    status: Annotated[models.AlertStatus | None, Query()] = None,
    account_id: Annotated[IdStr | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.AlertPage:
    params = _who(caller) | {
        "status": status.value if status else None,
        "account": account_id,
        "before": decode_cursor(cursor),
        "limit": limit + 1,
    }
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                f"""
                SELECT a.* FROM alerts a
                WHERE {_VISIBLE}
                  AND (%(status)s::text IS NULL OR a.status = %(status)s)
                  AND (%(account)s::text IS NULL OR a.account_id = %(account)s)
                  AND (%(before)s::text IS NULL OR a.alert_id < %(before)s)
                ORDER BY a.alert_id DESC LIMIT %(limit)s
                """,  # noqa: S608 - fixed text, values are parameters
                params,
            )
        ).fetchall()
        totals = await (
            await conn.execute(
                f"""
                SELECT count(*) AS open, count(*) FILTER (WHERE a.acknowledged_at IS NULL) AS fresh
                FROM alerts a WHERE a.status = 'OPEN' AND {_VISIBLE}
                """,  # noqa: S608
                params,
            )
        ).fetchone()
    page = rows[:limit]
    return models.AlertPage(
        items=[alerts.model(row) for row in page],
        next_cursor=encode_cursor(page[-1]["alert_id"]) if len(rows) > limit else None,
        open_count=int(totals["open"]) if totals else 0,
        unacknowledged_count=int(totals["fresh"]) if totals else 0,
    )


@router.post("/v1/alerts/{alert_id}/acknowledge", response_model=models.Alert)
async def acknowledge_alert(
    alert_id: str, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    if not ID_PATTERN.match(alert_id):
        raise ApiError.not_found("Alert")
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "acknowledgeAlert", {"alert_id": alert_id}
        )
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute(
                f"SELECT a.* FROM alerts a WHERE a.alert_id = %(id)s AND {_VISIBLE} FOR UPDATE",  # noqa: S608
                _who(caller) | {"id": alert_id},
            )
        ).fetchone()
        if row is None:
            # Another workspace's alert, or one about an account the caller may not see.
            raise ApiError.not_found("Alert")
        if row["acknowledged_at"] is None:
            closes = row["status"] == "OPEN" and row["kind"] in alerts.MOMENTS
            now = now_utc()
            row = await (
                await conn.execute(
                    """
                    UPDATE alerts SET acknowledged_at = %(now)s, acknowledged_by = %(user)s,
                      status = CASE WHEN %(closes)s THEN 'RESOLVED' ELSE status END,
                      resolved_at = CASE WHEN %(closes)s THEN %(now)s ELSE resolved_at END
                    WHERE alert_id = %(id)s RETURNING *
                    """,
                    {"now": now, "user": caller.user_id, "closes": closes, "id": alert_id},
                )
            ).fetchone()
            if row is None:
                raise RuntimeError("the alert was not updated")
            changed = stream.Hint(models.StreamTopic.alerts, row["account_id"], row["user_id"])
            await stream.hint(conn, caller.tenant_id, [changed])
            await audit.append(
                conn,
                tenant_id=caller.tenant_id,
                actor_id=caller.user_id,
                action="alert.acknowledged",
                resource_type="alert",
                resource_id=alert_id,
                after={"kind": row["kind"], "subject_id": row["subject_id"]},
            )
        return await idempotency.complete(conn, caller.tenant_id, key, 200, alerts.model(row))


@internal.post("/internal/v1/alerts/events", response_model=models.AlertEventResult)
async def apply_alert_events(
    body: models.AlertEventBatch, principal: CurrentPrincipal, control: ControlDep
) -> models.AlertEventResult:
    # Idempotent by event ID and sequence, so a repeated delivery needs no stored response.
    alerts.check_delivery(principal, body)
    async with control.db.tenant(principal.tenant_id) as conn:
        return await alerts.apply(conn, principal.tenant_id, body.events)
