"""A person's own choices about alerts by email, and the confirmation of their address."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Request, Response

from aadhi_control import audit, email_alerts
from aadhi_control.context import Caller, Control, ControlDep, CurrentCaller

router = APIRouter()


def _need_mailbox(control: Control) -> None:
    if not control.settings.can_send_email:
        raise ApiError.dependency_unavailable("Email")


async def _record(
    conn: Connection, caller: Caller, action: str, chosen: models.EmailAlerts
) -> None:
    kinds = ("bot_stopped", "loss_limit", "price_reached", "daily_summary")
    await audit.append(
        conn, tenant_id=caller.tenant_id, actor_id=caller.user_id, action=action,
        resource_type="user", resource_id=caller.user_id,
        after={"confirmed": chosen.confirmed, **{kind: getattr(chosen, kind) for kind in kinds}},
    )  # fmt: skip


@router.get("/v1/me/email-alerts", response_model=models.EmailAlerts)
async def get_email_alerts(caller: CurrentCaller, control: ControlDep) -> models.EmailAlerts:
    async with control.db.tenant(caller.tenant_id) as conn:
        return await email_alerts.state(
            conn, caller.user_id, available=control.settings.can_send_email
        )


@router.put("/v1/me/email-alerts", response_model=models.EmailAlerts)
async def set_email_alerts(
    body: models.EmailAlertsChoice, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "setEmailAlerts",
            {"user_id": caller.user_id, **body.to_wire()},
        )  # fmt: skip
        if replay is not None:
            return replay.response()
        await email_alerts.save(conn, caller.tenant_id, caller.user_id, body)
        chosen = await email_alerts.state(
            conn, caller.user_id, available=control.settings.can_send_email
        )
        await _record(conn, caller, "email_alerts.changed", chosen)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, chosen)


@router.post("/v1/me/email-alerts/code", response_model=models.EmailAlerts)
async def send_email_code(request: Request, caller: CurrentCaller, control: ControlDep) -> Response:
    _need_mailbox(control)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "sendEmailCode", {"user_id": caller.user_id}
        )
        if replay is not None:
            return replay.response()
        await email_alerts.send_code(
            conn, caller.tenant_id, caller.user_id, product=control.brand().product_name
        )
        chosen = await email_alerts.state(conn, caller.user_id, available=True)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, chosen)


@router.post("/v1/me/email-alerts/confirm", response_model=models.EmailAlerts)
async def confirm_email(
    body: models.EmailCode, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    key = idempotency.key_of(request)
    available = control.settings.can_send_email
    # In a transaction of its own, so that a wrong try stays counted when it is refused. Asked
    # again after a yes, the address is confirmed already and the answer is the same.
    async with control.db.tenant(caller.tenant_id) as conn:
        found = await email_alerts.confirm(conn, caller.tenant_id, caller.user_id, body.code)
        if found == "CONFIRMED":
            chosen = await email_alerts.state(conn, caller.user_id, available=available)
            await _record(conn, caller, "email_alerts.address_confirmed", chosen)
    if found == "WRONG":
        raise ApiError.validation("This code is wrong or has expired. Ask for a new one.")
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "confirmEmail", {"user_id": caller.user_id}
        )
        if replay is not None:
            return replay.response()
        chosen = await email_alerts.state(conn, caller.user_id, available=available)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, chosen)
