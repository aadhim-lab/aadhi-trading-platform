"""Reading and checking the audit trail, and the internal endpoints other services use."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime
from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import idempotency, tokens
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from aadhi_control import audit, own_use, policy
from aadhi_control.context import (
    ControlDep,
    CurrentCaller,
    require_any_role,
    throttle_check,
    throttle_failure,
    throttle_key,
)
from aadhi_control.routes.workspace import decode_cursor, encode_cursor

router = APIRouter()
log = logging.getLogger("aadhi.control.internal")


@router.get("/v1/audit/events", response_model=models.AuditEventPage)
async def list_audit_events(
    caller: CurrentCaller,
    control: ControlDep,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    action: Annotated[str | None, Query(max_length=80)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
) -> Response:
    """Newest first. Records are served exactly as they were hashed."""
    require_any_role(caller, policy.AUDIT_READERS)
    decoded = decode_cursor(cursor)
    if decoded is not None and not decoded.isdigit():
        raise ApiError.validation("The cursor is not valid.")
    for value in (from_, to):
        if value is not None and value.tzinfo is None:
            raise ApiError.validation("Times need a time zone, for example a trailing Z.")
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT seq, record FROM audit_events
                WHERE (%(before)s::bigint IS NULL OR seq < %(before)s)
                  AND (%(action)s::text IS NULL OR action = %(action)s)
                  AND (%(from)s::timestamptz IS NULL OR occurred_at >= %(from)s)
                  AND (%(to)s::timestamptz IS NULL OR occurred_at < %(to)s)
                ORDER BY seq DESC LIMIT %(limit)s
                """,
                {
                    "before": int(decoded) if decoded else None,
                    "action": action,
                    "from": from_,
                    "to": to,
                    "limit": limit + 1,
                },
            )
        ).fetchall()
    page = rows[:limit]
    return JSONResponse(
        {
            "items": [row["record"] for row in page],
            "next_cursor": encode_cursor(str(page[-1]["seq"])) if len(rows) > limit else None,
        }
    )


@router.get("/v1/audit/integrity", response_model=models.AuditIntegrity)
async def verify_audit_trail(caller: CurrentCaller, control: ControlDep) -> models.AuditIntegrity:
    require_any_role(caller, policy.AUDIT_READERS)
    async with control.db.tenant(caller.tenant_id) as conn:
        return await audit.verify(conn, caller.tenant_id)


# Internal: service to service only ---------------------------------------------------------


async def internal_only(request: Request) -> None:
    """Internal paths are not routed from outside. As a second lock, a request that came
    through a proxy (which always adds a forwarding header) is treated as not found."""
    if any(header in request.headers for header in ("x-forwarded-for", "forwarded", "x-real-ip")):
        raise ApiError.not_found()


internal = APIRouter(dependencies=[Depends(internal_only)])


@internal.post("/internal/v1/service-tokens", response_model=models.ServiceToken)
async def issue_service_token(
    body: models.ServiceTokenGrant, control: ControlDep
) -> models.ServiceToken:
    """A platform service proves its identity with its own secret and gets a short-lived
    token for one tenant. This is the only place a tenant is named in a request; the caller
    is a service on the private network, and the result is still a token like any other.

    Wrong guesses are slowed down, but never for the service that has the right secret:
    the secret is 256 random bits, so letting it through helps nobody guess it, while
    locking it out would let anyone on that network stop a service from working."""
    refused = ApiError.unauthenticated("Service credentials are not valid.")
    expected = control.settings.service_secret_hashes.get(body.service)
    presented = hashlib.sha256(body.service_secret.encode("utf-8")).hexdigest()
    # Compare against a value of the same shape even for an unknown service.
    matches = hmac.compare_digest(presented, expected or secrets.token_hex(32))
    key = throttle_key("service", body.service)
    tenant: dict[str, Any] | None = None
    own_use_scopes: list[str] = []
    async with control.db.tenant(body.tenant_id) as conn:
        if expected is not None and matches:
            tenant = await (
                await conn.execute("SELECT tenant_id FROM tenants WHERE status = 'ACTIVE'")
            ).fetchone()
            own_use_scopes = await own_use.scopes_of(conn)
        else:
            await throttle_check(conn, key)
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
    if expected is None or not matches:
        log.warning("service token refused", extra={"fields": {"claimed_service": body.service}})
        raise refused
    if tenant is None:
        raise ApiError.not_found("Tenant")
    access_token, expires_in = control.access_token(
        subject=tokens.service_subject(body.service),
        tenant_id=body.tenant_id,
        token_id=f"svc.{secrets.token_hex(12)}",
        roles=[],
        account_ids=[],
        scopes=[tokens.service_scope(body.service), *own_use_scopes],
        mode_ceiling=models.ExecutionMode.PAPER,
        actor_type="SERVICE",
        mfa=False,
        lifetime_seconds=control.settings.service_token_ttl_seconds,
    )
    return models.ServiceToken(
        access_token=access_token,
        token_type="Bearer",  # noqa: S106 - the token type, not a secret
        expires_in=expires_in,
    )


@internal.post("/internal/v1/audit/events", status_code=201, response_model=models.AuditEvent)
async def record_audit_event(
    body: models.AuditEventDraft, request: Request, principal: CurrentPrincipal, control: ControlDep
) -> Response:
    """Another service appends to the audit trail of the tenant in its own token. A service
    writes only actions in its own namespace, so it cannot forge another service's records."""
    service = next(
        (scope.split(":", 1)[1] for scope in sorted(principal.scopes) if scope.startswith("service:")),
        None,
    )  # fmt: skip
    if principal.actor_type != "SERVICE" or service is None or service == "control":
        raise ApiError.forbidden()
    if not body.action.startswith(f"{service}."):
        raise ApiError.forbidden(f"{service} records only actions that start with '{service}.'.")
    key = idempotency.key_of(request)
    async with control.db.tenant(principal.tenant_id) as conn:
        replay = await idempotency.begin(conn, principal.tenant_id, key, "recordAuditEvent", body)
        if replay is not None:
            return replay.response()
        record = await audit.append(
            conn,
            tenant_id=principal.tenant_id,
            actor_id=body.actor_id,
            actor_type=body.actor_type.value,
            action=body.action,
            resource_type=body.resource_type,
            resource_id=body.resource_id,
            before=body.before,
            after=body.after,
            correlation_id=body.correlation_id,
        )
        return await idempotency.complete(conn, principal.tenant_id, key, 201, record)
