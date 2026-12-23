"""Audit records of what people change in risk: limits, mandates and halts.

``note`` stores a record in the transaction of the change itself, so there is never a
change without its record or a record without its change. ``deliver`` then hands the stored
records to the audit trail of the control service (``recordAuditEvent``) and tries again for
as long as it takes. Nothing here is awaited by a request: a halt is in force as soon as its
transaction commits, whether or not the audit store can be reached.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.service import request_id, trace_id
from fastapi import FastAPI
from psycopg.types.json import Jsonb

from aadhi_risk.context import Risk
from aadhi_risk.ports import Refused, Unavailable

__all__ = ["attach_deliverer", "deliver", "note", "waiting"]

log = logging.getLogger("aadhi.risk.audit")
TENANTS_PER_ROUND: Final = 200
RECORDS_PER_TENANT: Final = 100
FIRST_RETRY: Final = timedelta(seconds=2)
LONGEST_RETRY: Final = timedelta(minutes=5)


async def note(
    conn: Connection,
    risk: Risk,
    principal: Principal,
    *,
    action: str,
    resource_type: str,
    resource_id: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    """Store one record in ``conn``'s transaction. The actor is the verified caller and the
    tenant is the caller's own; neither is ever taken from what was sent."""
    draft = models.AuditEventDraft.model_validate(
        {
            "actor_id": principal.subject,
            "actor_type": "SERVICE" if principal.actor_type == "SERVICE" else "USER",
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "correlation_id": request_id() or trace_id() or resource_id,
            "before": before,
            "after": after,
        }
    )
    await conn.execute(
        "INSERT INTO audit_outbox (tenant_id, draft, created_at) VALUES (%s, %s, %s)",
        [principal.tenant_id, Jsonb(draft.to_wire()), risk.clock()],
    )


async def waiting(risk: Risk) -> list[dict[str, Any]]:
    """The oldest undelivered record of every tenant whose next try is due."""
    async with risk.db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.risk_audit', 'on', true)")
        cursor = await conn.execute(
            """
            SELECT * FROM (
              SELECT DISTINCT ON (tenant_id) audit_id, tenant_id, draft, attempts, next_try_at
              FROM audit_outbox WHERE delivered_at IS NULL ORDER BY tenant_id, audit_id
            ) AS heads
            WHERE next_try_at IS NULL OR next_try_at <= %s
            ORDER BY audit_id LIMIT %s
            """,
            [risk.clock(), TENANTS_PER_ROUND],
        )
        return list(await cursor.fetchall())


async def _send(risk: Risk, row: dict[str, Any]) -> bool:
    """Try one record and store what happened. True when it reached the audit trail."""
    assert risk.audit is not None
    tenant = row["tenant_id"]
    error: str | None = None
    try:
        # The key is the record's own number, so a record sent twice is stored once.
        await risk.audit.record(tenant, row["draft"], key=f"risk-audit-{row['audit_id']:012d}")
    except Unavailable as exc:
        error = f"unavailable: {exc}"
    except Refused as exc:
        # Kept and tried again: a refusal is a fault to repair, not a record to drop.
        error = f"refused: {exc}"
        log.error("audit record %s was refused: %s", row["audit_id"], exc)
    now = risk.clock()
    async with risk.db.tenant(tenant) as conn:
        if error is None:
            await conn.execute(
                "UPDATE audit_outbox SET delivered_at = %s, attempts = attempts + 1, "
                "last_error = NULL WHERE audit_id = %s",
                [now, row["audit_id"]],
            )
        else:
            wait = min(FIRST_RETRY * (2 ** min(row["attempts"], 10)), LONGEST_RETRY)
            await conn.execute(
                "UPDATE audit_outbox SET attempts = attempts + 1, next_try_at = %s, "
                "last_error = %s WHERE audit_id = %s",
                [now + wait, error[:500], row["audit_id"]],
            )
    return error is None


async def deliver(risk: Risk) -> int:
    """One round. Returns how many records reached the audit trail. A tenant's records are
    delivered strictly in the order they were written: while its oldest one waits for its
    next try, none of its later ones is sent. One tenant's trouble never holds up another."""
    if risk.database is None or risk.audit is None:
        return 0
    delivered = 0
    for head in await waiting(risk):
        row: dict[str, Any] | None = head
        sent = 0
        while row is not None and sent < RECORDS_PER_TENANT and await _send(risk, row):
            sent += 1
            async with risk.db.tenant(head["tenant_id"]) as conn:
                row = await (
                    await conn.execute(
                        "SELECT audit_id, tenant_id, draft, attempts FROM audit_outbox "
                        "WHERE delivered_at IS NULL ORDER BY audit_id LIMIT 1"
                    )
                ).fetchone()
        delivered += sent
    return delivered


def attach_deliverer(app: FastAPI, risk: Risk, *, interval_seconds: float = 1.0) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def run() -> None:
        while True:
            try:
                await deliver(risk)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("audit delivery round failed")
            await asyncio.sleep(interval_seconds)

    async def start() -> None:
        tasks.append(asyncio.create_task(run()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
