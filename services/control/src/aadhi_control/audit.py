"""The audit trail: append-only, one hash chain per tenant (Version 3.0 section 15.1).

Each record stores the hash of the record before it and its own hash over every other field,
computed with the platform's one canonical hash. Changing, removing or reordering a record
breaks the chain from that point on, and ``verify`` reports where. Records are written in
the same transaction as the change they describe, with the event that announces them.
"""

from __future__ import annotations

from typing import Any

from aadhi_contracts import models
from aadhi_sdk import canonical
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.service import trace_id
from psycopg.types.json import Jsonb

from aadhi_control.context import now_utc

__all__ = ["append", "verify"]

_PLACEHOLDER = "0" * 64
_REDACTED = ("password", "secret", "token", "otp", "recovery_code", "api_key")


def _safe(detail: dict[str, Any] | None) -> dict[str, Any] | None:
    """Audit details never carry credentials, whoever wrote them."""
    if detail is None:
        return None
    return {
        key: "[redacted]" if any(word in key.lower() for word in _REDACTED) else value
        for key, value in detail.items()
    }


async def append(
    conn: Connection,
    *,
    tenant_id: str,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    actor_type: str = "USER",
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Append one record to the tenant's chain and queue its event. Returns the record as
    it is served. ``conn`` must be a transaction scoped to ``tenant_id``."""
    await conn.execute(
        "INSERT INTO audit_heads (tenant_id, seq) VALUES (%s, 0) ON CONFLICT DO NOTHING",
        [tenant_id],
    )
    head = await (
        await conn.execute(
            "SELECT seq, record_hash FROM audit_heads WHERE tenant_id = %s FOR UPDATE", [tenant_id]
        )
    ).fetchone()
    if head is None:
        raise RuntimeError("audit head is not visible; the transaction has the wrong tenant")
    seq = int(head["seq"]) + 1
    occurred_at = now_utc()
    try:
        event = models.AuditEvent(
            audit_id=new_id("audit"),
            tenant_id=tenant_id,
            actor_id=actor_id,
            actor_type=actor_type,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            occurred_at=occurred_at,
            correlation_id=correlation_id or trace_id() or "none",
            before=_safe(before),
            after=_safe(after),
            previous_hash=head["record_hash"],
            record_hash=_PLACEHOLDER,
        )
        record = event.to_wire()
        record["record_hash"] = canonical.hash_excluding(record, "record_hash")
    except (TypeError, ValueError) as exc:
        # For example a floating-point number in the details: it has no canonical form.
        raise ApiError.validation(f"Audit details cannot be recorded: {exc}") from exc
    event = models.AuditEvent.model_validate(record)
    await conn.execute(
        """
        INSERT INTO audit_events (tenant_id, seq, audit_id, action, occurred_at, record)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        [tenant_id, seq, event.audit_id, action, occurred_at, Jsonb(record)],
    )
    await conn.execute(
        "UPDATE audit_heads SET seq = %s, record_hash = %s WHERE tenant_id = %s",
        [seq, record["record_hash"], tenant_id],
    )
    envelope = new_event(
        "audit.recorded/v1",
        event,
        producer="control",
        correlation_id=event.correlation_id,
        sequence=seq,
        tenant_id=tenant_id,
        simulated=True,
    )
    await queue_event(conn, tenant_id, envelope)
    return record


async def queue_event(conn: Connection, tenant_id: str, envelope: models.EventEnvelope) -> None:
    """Write an event to the outbox, in the caller's transaction."""
    await conn.execute(
        "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s)",
        [envelope.event_id, tenant_id, envelope.event_type, Jsonb(envelope.to_wire())],
    )


async def verify(conn: Connection, tenant_id: str) -> models.AuditIntegrity:
    """Recompute the tenant's whole chain. Reports the first record that does not fit."""
    head = await (
        await conn.execute(
            "SELECT seq, record_hash FROM audit_heads WHERE tenant_id = %s", [tenant_id]
        )
    ).fetchone()
    previous: str | None = None
    expected_seq = 1
    checked = 0
    broken: str | None = None
    async with conn.cursor(name="audit_verify") as cursor:
        await cursor.execute(
            "SELECT seq, audit_id, record FROM audit_events WHERE tenant_id = %s ORDER BY seq",
            [tenant_id],
        )
        async for row in cursor:
            record: dict[str, Any] = row["record"]
            fits = (
                int(row["seq"]) == expected_seq
                and record.get("audit_id") == row["audit_id"]
                and record.get("tenant_id") == tenant_id
                and record.get("previous_hash") == previous
                and _hash(record) == record.get("record_hash")
            )
            if not fits:
                broken = str(row["audit_id"])
                break
            previous = record["record_hash"]
            expected_seq += 1
            checked += 1
    head_seq = int(head["seq"]) if head else 0
    head_hash = head["record_hash"] if head else None
    # The head row is what detects records removed from the end of the chain.
    intact = broken is None and head_seq == checked and head_hash == previous
    return models.AuditIntegrity(
        intact=intact, records_checked=checked, head_hash=previous, first_broken_audit_id=broken
    )


def _hash(record: dict[str, Any]) -> str | None:
    try:
        return canonical.hash_excluding(record, "record_hash")
    except (TypeError, ValueError):
        return None
