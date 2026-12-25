"""Connectors and legal rules, and until when each may be relied on (ADR 0049).

A connector is suspended when the partner behind it or our contract with them is in doubt; a
legal rule ends on the date somebody gave for it. From that moment risk refuses every order
that would add exposure and depends on it, whichever client sent it. Orders that only reduce a
position, cancels and reconciliation go on. An end date needs nobody to act on the day: the
date is compared with the clock at every decision.

The register belongs to the platform and is changed by its operator, with a command on the
server (``python -m aadhi_risk.cli permits``). No request can change it. Every change is a new
version with who, why and on what evidence; what is not on record permits nothing.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.ids import new_id

from aadhi_risk.engine import PermitFacts

__all__ = ["CONNECTOR", "LEGAL_RULE", "PermitError", "allow", "current", "latest", "suspend"]

CONNECTOR: Final = "CONNECTOR"
LEGAL_RULE: Final = "LEGAL_RULE"
_VENUE = re.compile(r"^[A-Z][A-Z0-9_]{1,31}$")
_LATEST: Final = "SELECT DISTINCT ON (kind, subject) * FROM permits ORDER BY kind, subject, version DESC"  # fmt: skip


class PermitError(ValueError):
    """The operator asked for something that cannot be recorded. The text says what to do."""


def facts(row: dict[str, Any]) -> PermitFacts:
    return PermitFacts(row["kind"], row["subject"], row["suspended"], row["valid_until"])


async def latest(conn: Connection) -> list[dict[str, Any]]:
    """The newest version of every record."""
    return list(await (await conn.execute(_LATEST)).fetchall())


async def current(conn: Connection) -> list[PermitFacts]:
    return [facts(row) for row in await latest(conn)]


def _checked(kind: str, subject: str) -> str:
    subject = subject.strip().upper()
    if kind == CONNECTOR:
        if not _VENUE.match(subject):
            raise PermitError("A connector is named by its venue, for example SIM.")
        return subject
    market, _, prices = subject.partition(":")
    if market not in {a.value for a in models.AssetClass} or prices not in {p.value for p in models.PriceKind}:  # fmt: skip
        raise PermitError("A legal rule is named by market and prices, for example EQUITY:GENERATED.")  # fmt: skip
    return subject


async def _add(
    db: Database, kind: str, subject: str, *, suspended: bool, valid_until: datetime | None,
    keep_end: bool, new: bool, reason: str, evidence: str | None, by: str, now: datetime,
) -> dict[str, Any]:  # fmt: skip
    subject = _checked(kind, subject)
    if not reason.strip() or not by.strip():
        raise PermitError("Say why, and who decided it.")
    async with db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.risk_operator', 'on', true)")
        # One change at a time, so two operators never write the same version.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('aadhi_risk.permits'))")
        rows = {row["subject"]: row for row in await latest(conn) if row["kind"] == kind}
        before = rows.get(subject)
        if before is None and not new:
            # A mistyped name must not look like a connector that was stopped.
            raise PermitError(f"{subject} is not on record. On record: {', '.join(sorted(rows))}.")
        row = await (
            await conn.execute(
                """
                INSERT INTO permits (permit_id, kind, subject, version, suspended, valid_until,
                                     reason, evidence_ref, decided_by, decided_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                [
                    new_id("permit"),
                    kind,
                    subject,
                    before["version"] + 1 if before else 1,
                    suspended,
                    before["valid_until"] if keep_end and before else valid_until,
                    reason.strip(),
                    evidence,
                    by.strip(),
                    now,
                ],
            )
        ).fetchone()
    assert row is not None
    return row


async def suspend(
    db: Database, kind: str, subject: str, *, reason: str, by: str, now: datetime
) -> dict[str, Any]:
    """Stop new exposure that depends on this at once. Its end date stays as it was."""
    return await _add(db, kind, subject, suspended=True, valid_until=None, keep_end=True, new=False,
                      reason=reason, evidence=None, by=by, now=now)  # fmt: skip


async def allow(
    db: Database, kind: str, subject: str, *, valid_until: datetime | None, reason: str,
    evidence: str, by: str, now: datetime, new: bool = False,
) -> dict[str, Any]:  # fmt: skip
    """Put a connector or a legal rule in force, until a date or with no end date. It lifts a
    suspension, so it needs the evidence it rests on. It opens nothing that the eligibility
    table (``aadhi_sdk.eligibility``) refuses."""
    if not evidence.strip():
        raise PermitError("Say what this rests on, for example the contract or the opinion.")
    if valid_until is not None:
        if valid_until.tzinfo is None:
            raise PermitError("Give the end date with its time zone, for example 2027-03-31T23:59:59+05:30.")  # fmt: skip
        if valid_until <= now:
            raise PermitError("The end date has passed.")
    return await _add(db, kind, subject, suspended=False, valid_until=valid_until, keep_end=False,
                      new=new, reason=reason, evidence=evidence.strip(), by=by, now=now)  # fmt: skip
