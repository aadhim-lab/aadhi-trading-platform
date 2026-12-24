"""Halts: the kill switch.

A halt refuses every new order in its scope from the moment it is stored. It is signed by
the risk service, repeated requests give the same halt, and it stays until a person with
the authority lifts it after confirming reconciliation: nothing resumes by itself. Each
halt takes the next kill epoch; an approval given under an earlier epoch is rechecked
before its order is sent.

A halt does not close positions and does not claim to. Cancelling resting orders is the
order manager's part, on the ``risk.halt/v1`` event; what is still open is reported here as
unresolved exposure. Forced liquidation is a separate, authorised procedure.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import ID_PATTERN, PREFIXES, new_id
from aadhi_sdk.service import trace_id
from fastapi import APIRouter, Query, Request, Response

from aadhi_risk import audit, engine
from aadhi_risk.context import (
    LIMIT_SETTERS,
    OVERSEERS,
    Risk,
    RiskDep,
    decode_cursor,
    encode_cursor,
    queue_event,
    require_id,
    require_user,
    sees_account,
)

router = APIRouter()
log = logging.getLogger("aadhi.risk.halts")

R = models.Role
_SCOPE_ENTITY = {"ACCOUNT": "account", "STRATEGY": "strategy_version", "BOT": "bot"}
_SCOPE_COLUMN = {"ACCOUNT": "account_id", "STRATEGY": "strategy_version_id", "BOT": "bot_id"}
_LIVE = "('HELD', 'WORKING', 'LOCKED_UNKNOWN')"


def _in_scope(row: dict[str, Any]) -> tuple[str, list[Any]]:
    """SQL condition for the reservations of this tenant that the halt covers."""
    column = _SCOPE_COLUMN.get(row["scope"])
    return (f"{column} = %s", [row["scope_id"]]) if column else ("true", [])


async def _halt_model(conn: Connection, row: dict[str, Any]) -> models.Halt:
    """The halt with what is known now about the orders it covers, for this tenant."""
    where, params = _in_scope(row)
    counts = await (
        await conn.execute(
            f"""
            SELECT count(*) FILTER (WHERE status = 'RELEASED' AND updated_at >= %s) AS canceled,
                   count(*) FILTER (WHERE status IN {_LIVE}) AS open
            FROM reservations WHERE {where} AND created_at <= %s
            """,  # noqa: S608 - the condition is one of three fixed column names
            [row["created_at"], *params, row["created_at"]],
        )
    ).fetchone()
    return models.Halt.model_validate(
        {
            "halt_id": row["halt_id"],
            "tenant_id": row["tenant_id"],
            "scope": row["scope"],
            "scope_id": row["scope_id"],
            "status": row["status"],
            "reason": row["reason"],
            "kill_epoch": row["kill_epoch"],
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "cancel_open_orders": row["cancel_open_orders"],
            "open_orders_at_halt": row["open_orders_at_halt"],
            "cancel_requests_sent": int(counts["canceled"]) if counts else 0,
            "unresolved_exposure": bool(counts and counts["open"]) and row["status"] == "ACTIVE",
            "resumed_by": row["resumed_by"],
            "resumed_at": row["resumed_at"],
            "resume_note": row["resume_note"],
            "signing_key_id": row["signing_key_id"],
            "signature": row["signature"],
        }
    )


async def active_halts(conn: Connection) -> list[engine.HaltFacts]:
    """Every active halt that can apply to the current tenant, platform halts included."""
    rows = await (
        await conn.execute(
            "SELECT halt_id, scope, scope_id, kill_epoch FROM halts WHERE status = 'ACTIVE'"
        )
    ).fetchall()
    return [
        engine.HaltFacts(r["halt_id"], r["scope"], r["scope_id"], int(r["kill_epoch"]))
        for r in rows
    ]


async def current_epoch(conn: Connection) -> int:
    row = await (await conn.execute("SELECT coalesce(max(kill_epoch), 0) AS e FROM halts")).fetchone()  # fmt: skip
    return int(row["e"]) if row else 0


def _authorise_create(principal: Principal, body: models.HaltCreate) -> None:
    """Stopping is easy on purpose: whoever can act in a scope can halt it."""
    scope = body.scope.value
    service = principal.actor_type == "SERVICE"
    entity = _SCOPE_ENTITY.get(scope)
    if entity is None:
        if body.scope_id is not None:
            raise ApiError.validation(f"A {scope} halt has no scope_id.")
    elif body.scope_id is None or not (
        ID_PATTERN.match(body.scope_id) and body.scope_id.startswith(PREFIXES[entity] + "_")
    ):
        what = {"account": "an account", "strategy_version": "a strategy version", "bot": "a bot"}
        raise ApiError.validation(f"scope_id must be the ID of {what[entity]}.")
    if scope == "PLATFORM":
        if service or not principal.has_any_role({R.PLATFORM_SUPPORT}) or not principal.mfa:
            raise ApiError.forbidden("Only platform support halts the whole platform.")
    elif scope == "TENANT":
        if not (service or principal.has_any_role(LIMIT_SETTERS)):
            raise ApiError.forbidden("Only a workspace administrator or risk officer halts the workspace.")  # fmt: skip
    elif scope == "ACCOUNT":
        if not (service or sees_account(principal, body.scope_id or "")):
            raise ApiError.forbidden("You cannot halt this account.")
    elif not (service or principal.roles):
        raise ApiError.forbidden()


@router.get("/v1/risk/halts", response_model=models.HaltPage)
async def list_halts(
    principal: CurrentPrincipal,
    risk: RiskDep,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    status: Annotated[Literal["ACTIVE", "RESUMED"] | None, Query()] = None,
) -> models.HaltPage:
    async with risk.db.tenant(principal.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT * FROM halts WHERE (%(before)s::text IS NULL OR halt_id < %(before)s)
                  AND (%(all)s OR scope <> 'ACCOUNT' OR scope_id = ANY(%(mine)s))
                  AND (%(status)s::text IS NULL OR status = %(status)s)
                ORDER BY halt_id DESC LIMIT %(limit)s
                """,
                {
                    "before": decode_cursor(cursor),
                    "limit": limit + 1,
                    "status": status,
                    # A halt on one account names that account, so a person sees it only with
                    # access to the account. Wider halts stay visible: they explain why
                    # orders stop. Overseers and platform services see every halt.
                    "all": principal.actor_type == "SERVICE" or principal.has_any_role(OVERSEERS),
                    "mine": sorted(principal.account_ids),
                },
            )
        ).fetchall()
        page = rows[:limit]
        items = [await _halt_model(conn, row) for row in page]
    return models.HaltPage(
        items=items,
        next_cursor=encode_cursor(page[-1]["halt_id"]) if len(rows) > limit else None,
    )


def _audited(row: dict[str, Any]) -> dict[str, Any]:
    """A halt as the audit trail keeps it."""
    return {
        "status": row["status"],
        "scope": row["scope"],
        "scope_id": row["scope_id"],
        "reason": row["reason"],
        "kill_epoch": row["kill_epoch"],
        "cancel_open_orders": row["cancel_open_orders"],
        "created_by": row["created_by"],
        "resumed_by": row.get("resumed_by"),
        "resume_note": row.get("resume_note"),
    }


async def create(risk: Risk, conn: Connection, principal: Principal, body: models.HaltCreate) -> models.Halt:  # fmt: skip
    """Store the halt in ``conn``'s transaction, or return the one already active there."""
    scope = body.scope.value
    tenant = None if scope == "PLATFORM" else principal.tenant_id
    now = risk.clock()
    halt_id = new_id("halt")
    where, params = _in_scope({"scope": scope, "scope_id": body.scope_id})
    open_orders = 0
    if scope != "PLATFORM":
        counted = await (
            await conn.execute(
                f"SELECT count(*) AS n FROM reservations WHERE {where} AND status IN {_LIVE}",  # noqa: S608
                params,
            )
        ).fetchone()
        open_orders = int(counted["n"]) if counted else 0
    row = await (
        await conn.execute(
            """
            INSERT INTO halts (halt_id, tenant_id, scope, scope_id, status, reason, kill_epoch,
                               cancel_open_orders, open_orders_at_halt, created_by, created_at)
            VALUES (%s, %s, %s, %s, 'ACTIVE', %s, nextval('kill_epoch_seq'), %s, %s, %s, %s)
            ON CONFLICT DO NOTHING RETURNING *
            """,
            [
                halt_id,
                tenant,
                scope,
                body.scope_id,
                body.reason,
                body.cancel_open_orders is not False,
                open_orders,
                principal.subject,
                now,
            ],
        )
    ).fetchone()
    if row is None:
        # Already halted: the same halt answers, and nothing new is published.
        existing = await (
            await conn.execute(
                """
                SELECT * FROM halts WHERE status = 'ACTIVE' AND scope = %s
                  AND coalesce(scope_id, '') = coalesce(%s, '')
                  AND coalesce(tenant_id, '') = coalesce(%s, '')
                """,
                [scope, body.scope_id, tenant],
            )
        ).fetchone()
        if existing is None:
            raise ApiError.conflict("The halt could not be stored. Try again.")
        return await _halt_model(conn, existing)
    halt = await _halt_model(conn, row)
    if risk.signer is None:
        log.error("halt stored unsigned: no signing key", extra={"fields": {"halt_id": halt_id}})
    else:
        signature = risk.signer.sign(halt.to_wire())
        row = await (
            await conn.execute(
                "UPDATE halts SET signing_key_id = %s, signature = %s WHERE halt_id = %s RETURNING *",
                [risk.signer.key_id, signature, halt_id],
            )
        ).fetchone()
        if row is None:
            raise RuntimeError("the halt was not updated")
        halt = await _halt_model(conn, row)
    await queue_event(
        conn,
        new_event("risk.halt/v1", halt, producer="risk", correlation_id=trace_id() or halt_id,
                  sequence=0, tenant_id=tenant, event_time=now, simulated=True),
    )  # fmt: skip
    # Stored with the halt, delivered afterwards: the halt never waits for the audit store.
    await audit.note(
        conn, risk, principal, action="risk.halt.created", resource_type="halt",
        resource_id=halt_id, before=None, after=_audited(row),
    )  # fmt: skip
    return halt


@router.post("/v1/risk/halts", status_code=201, response_model=models.Halt)
async def create_halt(
    body: models.HaltCreate, request: Request, principal: CurrentPrincipal, risk: RiskDep
) -> Response:
    _authorise_create(principal, body)
    key = idempotency.key_of(request)
    tenant = principal.tenant_id
    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(conn, tenant, key, "createHalt", body)
        if replay is not None:
            return replay.response()
        halt = await create(risk, conn, principal, body)
        return await idempotency.complete(conn, tenant, key, 201, halt)


@router.post("/v1/risk/halts/{halt_id}/resume", response_model=models.Halt)
async def resume_halt(
    halt_id: str,
    body: models.HaltResume,
    request: Request,
    principal: CurrentPrincipal,
    risk: RiskDep,
) -> Response:
    """Lift a halt. A person with the authority, a note, and reconciliation confirmed."""
    require_id(halt_id, "halt", "Halt")
    require_user(principal)
    if not body.reconciliation_confirmed:
        raise ApiError.validation("Confirm that orders and positions are reconciled before resuming.")  # fmt: skip
    key = idempotency.key_of(request)
    tenant, now = principal.tenant_id, risk.clock()
    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(
            conn, tenant, key, "resumeHalt", {"halt_id": halt_id, "body": body.to_wire()}
        )
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute("SELECT * FROM halts WHERE halt_id = %s FOR UPDATE", [halt_id])
        ).fetchone()
        if row is None:
            raise ApiError.not_found("Halt")
        needed = {R.PLATFORM_SUPPORT} if row["scope"] == "PLATFORM" else LIMIT_SETTERS
        if not principal.has_any_role(needed):
            raise ApiError.forbidden("You do not have the authority to lift this halt.")
        if row["status"] == "ACTIVE":
            where, params = _in_scope(row)
            unknown = await (
                await conn.execute(
                    f"SELECT count(*) AS n FROM reservations WHERE {where} AND status = 'LOCKED_UNKNOWN'",  # noqa: S608
                    params,
                )
            ).fetchone()
            if unknown and unknown["n"]:
                raise ApiError(
                    models.ErrorCode.CONFLICT, 409, "Conflict",
                    "Orders with an unknown outcome must be reconciled before this halt is lifted.",
                    reason_codes=["UNKNOWN_ORDER"],
                )  # fmt: skip
            active = row
            row = await (
                await conn.execute(
                    """
                    UPDATE halts SET status = 'RESUMED', resumed_by = %s, resumed_at = %s,
                                     resume_note = %s
                    WHERE halt_id = %s RETURNING *
                    """,
                    [principal.subject, now, body.approval_note, halt_id],
                )
            ).fetchone()
            if row is None:
                raise RuntimeError("the halt was not updated")
            halt = await _halt_model(conn, row)
            await audit.note(
                conn, risk, principal, action="risk.halt.resumed", resource_type="halt",
                resource_id=halt_id, before=_audited(active), after=_audited(row),
            )  # fmt: skip
            await queue_event(
                conn,
                new_event("risk.halt/v1", halt, producer="risk", correlation_id=trace_id() or halt_id,
                          sequence=1, tenant_id=row["tenant_id"], event_time=now, simulated=True),
            )  # fmt: skip
        else:
            halt = await _halt_model(conn, row)
        return await idempotency.complete(conn, tenant, key, 200, halt)
