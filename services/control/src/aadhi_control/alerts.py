"""Alerts inside the product: what needs a person's attention (ADR 0026).

Alerts are made only from events the risk service and the order manager publish; nothing
here decides about an order. A halt and an order with an unknown outcome are conditions:
they stay open until the event that ends them. A refused order is a moment: repeats of the
same refusal are counted on one alert, and a person closes it by acknowledging it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aadhi_contracts import models
from aadhi_contracts.base import ContractModel
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.tokens import service_scope

from aadhi_control import account_notices, email_alerts, price_notices, stream, usage

__all__ = ["MOMENTS", "SOURCES", "apply", "check_delivery", "model"]

SOURCES = stream.SOURCES
"""The topics the intake takes, and the only service that may deliver each. Some only send
live hints and never raise an alert."""

K = models.AlertKind
T = models.StreamTopic
MOMENTS = frozenset({K.RISK_REJECTED, K.STALE_DATA})
"""Kinds with no event that ends them: acknowledging closes them."""

_ALREADY_ALERTED = {models.ReasonCode.HALTED, models.ReasonCode.UNKNOWN_ORDER}
_REASONS = {
    "STALE_DATA": "the market price was too old",
    "RISK_LIMIT": "a risk limit would be exceeded",
    "HALTED": "trading is halted",
    "UNKNOWN_ORDER": "an earlier order has an unknown outcome",
    "INELIGIBLE": "the account may not trade this",
    "EXPIRED": "the approval or the order had expired",
    "LIVE_TRADING_DISABLED": "live trading is off",
}
_SCOPES = {
    "PLATFORM": "the whole platform",
    "TENANT": "the whole workspace",
    "ACCOUNT": "one account",
    "STRATEGY": "one strategy",
    "BOT": "one bot",
}


@dataclass(frozen=True, slots=True)
class Finding:
    """What one event says about one alert."""

    key: str
    active: bool
    """True opens or repeats the alert, False ends it."""
    kind: models.AlertKind
    severity: models.AlertSeverity
    title: str
    detail: str
    reason_codes: list[str]
    account_id: str | None
    subject_type: str
    subject_id: str
    sequence: int


@dataclass(slots=True)
class Counts:
    raised: int = 0
    resolved: int = 0
    ignored: int = 0
    changed: list[stream.Hint] = field(default_factory=list)
    """What to tell open apps about the alerts that changed."""


def read(payload: ContractModel) -> Finding | None:
    """What an event means for alerts. None when it means nothing."""
    if isinstance(payload, models.Halt):
        scope = payload.scope.value
        return Finding(
            key=f"halt:{payload.halt_id}",
            active=payload.status == "ACTIVE",
            kind=K.HALT,
            severity=models.AlertSeverity.CRITICAL,
            title="Trading is halted",
            detail=f"New orders are stopped for {_SCOPES[scope]}. Reason given: {payload.reason}",
            reason_codes=["HALTED"],
            account_id=payload.scope_id if scope == "ACCOUNT" else None,
            subject_type="HALT",
            subject_id=payload.halt_id,
            sequence=0 if payload.status == "ACTIVE" else 1,
        )
    if isinstance(payload, models.Order):
        return Finding(
            key=f"order:{payload.order_id}",
            active=payload.state is models.OrderState.UNKNOWN,
            kind=K.UNKNOWN_ORDER,
            severity=models.AlertSeverity.CRITICAL,
            title="The outcome of an order is unknown",
            detail=(
                "The simulated venue did not confirm what happened to this order. It is being "
                "checked and is never sent again on its own."
            ),
            reason_codes=["UNKNOWN_ORDER"],
            account_id=payload.account_id,
            subject_type="ORDER",
            subject_id=payload.order_id,
            sequence=payload.state_sequence,
        )
    if isinstance(payload, models.RiskDecision):
        reasons = set(payload.reason_codes) - {models.ReasonCode.OK}
        if payload.outcome is not models.RiskOutcome.REJECTED or reasons <= _ALREADY_ALERTED:
            # A halt or an unknown order has its own alert; one per refused order adds nothing.
            return None
        codes = sorted(code.value for code in reasons)
        stale = models.ReasonCode.STALE_DATA in reasons
        because = " and ".join(_REASONS.get(code, code.replace("_", " ").lower()) for code in codes)
        return Finding(
            key=f"refused:{payload.account_id}:{','.join(codes)}",
            active=True,
            kind=K.STALE_DATA if stale else K.RISK_REJECTED,
            severity=models.AlertSeverity.WARNING,
            title="An order was refused: old market data" if stale else "An order was refused",
            detail=f"The risk engine refused an order because {because}.",
            reason_codes=codes,
            account_id=payload.account_id,
            subject_type="RISK_DECISION",
            subject_id=payload.risk_decision_id,
            sequence=0,
        )
    return None


def check_delivery(principal: Principal, batch: models.AlertEventBatch) -> None:
    """Every event must come from the service that owns its topic, for the token's tenant."""
    if principal.actor_type != "SERVICE":
        raise ApiError.forbidden("Only a platform service delivers events.")
    for envelope in batch.events:
        owner = SOURCES.get(envelope.event_type)
        if owner is None:
            raise ApiError.validation(f"This service does not take {envelope.event_type} events.")
        if service_scope(owner) not in principal.scopes or envelope.producer != owner:
            raise ApiError.forbidden(f"{envelope.event_type} is delivered by the {owner} service.")
        if envelope.tenant_id != principal.tenant_id:
            raise ApiError.forbidden("An event belongs to a different workspace.")


async def apply(
    conn: Connection, tenant_id: str, events: list[models.EventEnvelope]
) -> models.AlertEventResult:
    """Apply events in the order given, in the caller's transaction, and tell open apps
    what changed when it commits."""
    # One delivery at a time per workspace, so two cannot open the same alert.
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"alerts:{tenant_id}"]
    )
    counts = Counts()
    hints: list[stream.Hint] = []
    for envelope in events:
        try:
            _, payload = parse_event(envelope.to_wire())
        except ValueError as exc:
            raise ApiError.validation(f"{envelope.event_id} is not a valid event.") from exc
        hints += stream.hints_of(payload)
        if isinstance(payload, models.PriceAlert):
            if await _is_new(conn, tenant_id, envelope) and await price_notices.record(
                conn, tenant_id, envelope.event_time, payload
            ):
                counts.raised += 1
                await email_alerts.price_reached(
                    conn, tenant_id, payload, envelope.event_id, envelope.event_time
                )
            else:
                counts.ignored += 1
            continue
        if isinstance(payload, models.LimitBreach | models.Bot):
            if isinstance(payload, models.Bot):
                changed = await account_notices.apply_bot(
                    conn, tenant_id, payload, envelope.sequence, envelope.event_time
                )
                if changed is models.AlertStatus.OPEN:
                    await email_alerts.bot_stopped(
                        conn, tenant_id, payload, envelope.sequence, envelope.event_time
                    )
            else:
                changed = await account_notices.apply(conn, tenant_id, payload)
                if changed is models.AlertStatus.OPEN:
                    await email_alerts.limit_reached(conn, tenant_id, payload)
            if changed is None:
                counts.ignored += 1
            else:
                counts.raised += changed is models.AlertStatus.OPEN
                counts.resolved += changed is models.AlertStatus.RESOLVED
                counts.changed.append(stream.Hint(T.alerts, payload.account_id))
            continue
        finding = read(payload)
        if finding is None:
            counts.ignored += 1
        elif finding.kind in MOMENTS:
            await _moment(conn, tenant_id, envelope, finding, counts)
        else:
            await _condition(conn, tenant_id, envelope.event_time, finding, counts)
    await usage.count(conn, tenant_id, events)
    await stream.hint(conn, tenant_id, hints + counts.changed)
    return models.AlertEventResult(
        received=len(events),
        raised=counts.raised,
        resolved=counts.resolved,
        ignored=counts.ignored,
    )


async def _is_new(conn: Connection, tenant_id: str, envelope: models.EventEnvelope) -> bool:
    """Remember an event that is counted, so a repeated delivery changes nothing."""
    await conn.execute("DELETE FROM alert_events_seen WHERE seen_at < now() - interval '7 days'")
    new = await (
        await conn.execute(
            "INSERT INTO alert_events_seen (tenant_id, event_id) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING RETURNING 1",
            [tenant_id, envelope.event_id],
        )
    ).fetchone()
    return new is not None


async def _moment(
    conn: Connection,
    tenant_id: str,
    envelope: models.EventEnvelope,
    finding: Finding,
    counts: Counts,
) -> None:
    if not await _is_new(conn, tenant_id, envelope):
        counts.ignored += 1
        return
    repeated = await (
        await conn.execute(
            """
            UPDATE alerts SET occurrences = occurrences + 1, subject_id = %s,
                              last_at = greatest(last_at, %s)
            WHERE dedupe_key = %s AND status = 'OPEN' RETURNING 1
            """,
            [finding.subject_id, envelope.event_time, finding.key],
        )
    ).fetchone()
    if repeated is None:
        await _open(conn, tenant_id, envelope.event_time, finding)
    counts.raised += 1
    counts.changed.append(stream.Hint(T.alerts, finding.account_id))


async def _condition(
    conn: Connection, tenant_id: str, at: datetime, finding: Finding, counts: Counts
) -> None:
    latest = await (
        await conn.execute(
            "SELECT alert_id, status, source_sequence FROM alerts WHERE dedupe_key = %s "
            "ORDER BY alert_id DESC LIMIT 1",
            [finding.key],
        )
    ).fetchone()
    if latest is not None and int(latest["source_sequence"]) >= finding.sequence:
        counts.ignored += 1  # already applied, or older than what is known
        return
    is_open = latest is not None and latest["status"] == "OPEN"
    if finding.active and not is_open:
        await _open(conn, tenant_id, at, finding)
        counts.raised += 1
        counts.changed.append(stream.Hint(T.alerts, finding.account_id))
        return
    if latest is None or not is_open:
        counts.ignored += 1
        return
    if finding.active:
        await conn.execute(
            "UPDATE alerts SET source_sequence = %s, last_at = greatest(last_at, %s) "
            "WHERE alert_id = %s",
            [finding.sequence, at, latest["alert_id"]],
        )
        counts.ignored += 1
        return
    await conn.execute(
        "UPDATE alerts SET status = 'RESOLVED', resolved_at = %s, source_sequence = %s "
        "WHERE alert_id = %s",
        [at, finding.sequence, latest["alert_id"]],
    )
    counts.resolved += 1
    counts.changed.append(stream.Hint(T.alerts, finding.account_id))


async def _open(conn: Connection, tenant_id: str, at: datetime, finding: Finding) -> None:
    await conn.execute(
        """
        INSERT INTO alerts (alert_id, tenant_id, dedupe_key, kind, severity, title, detail,
                            reason_codes, account_id, subject_type, subject_id, source_sequence,
                            first_at, last_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        [
            new_id("alert"),
            tenant_id,
            finding.key,
            finding.kind.value,
            finding.severity.value,
            finding.title,
            finding.detail,
            finding.reason_codes,
            finding.account_id,
            finding.subject_type,
            finding.subject_id,
            finding.sequence,
            at,
            at,
        ],
    )


def model(row: dict[str, Any]) -> models.Alert:
    hidden = {"tenant_id", "dedupe_key", "source_sequence"}
    fields = {name: value for name, value in row.items() if name not in hidden}
    # Nothing in this build is live, so every alert is about simulated trading.
    return models.Alert.model_validate(fields | {"simulated": True})
