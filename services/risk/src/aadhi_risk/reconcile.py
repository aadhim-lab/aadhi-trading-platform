"""Books that do not reconcile stop new exposure (V3-12.02).

The ledger compares its books with what happened and announces every difference it cannot
explain as ``reconcile.exception/v1``, and the same case once more as
``reconcile.resolved/v1`` when it is resolved. Risk keeps the cases here.

- While an account has an open case, the check ``books_reconciled`` refuses every order
  that would add exposure in that account: risk does not add to a position it cannot trust.
- An order that only reduces a position still passes, and so does the emergency stop.
- The loss limit watch names the account's resting orders that would add exposure, so the
  order manager cancels them.
- A case moves one way only, from OPEN to RESOLVED. Delivery is idempotent by case ID, and
  a late OPEN never reopens a resolved case. Risk never resolves a case itself: only the
  ledger's word lifts the block.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from pydantic import ValidationError

from aadhi_risk.reservations import lock_account

__all__ = ["OWNER", "RESOLVED", "TOPIC", "TOPICS", "apply", "open_accounts", "parse"]

TOPIC: Final = "reconcile.exception/v1"
RESOLVED: Final = "reconcile.resolved/v1"
TOPICS: Final = (TOPIC, RESOLVED)
OWNER: Final = "ledger"


def parse(envelope: models.EventEnvelope) -> tuple[str, models.ReconciliationCase]:
    try:
        case = models.ReconciliationCase.model_validate(envelope.payload)
    except ValidationError:
        raise ApiError.validation("An event does not carry a reconciliation case.") from None
    # The topic and the case must say the same thing: a block is not lifted on a mix-up.
    if (envelope.event_type == RESOLVED) != (case.status.value == "RESOLVED"):
        raise ApiError.validation("The case's status does not match the event that carries it.")
    return envelope.event_id, case


async def apply(
    conn: Connection,
    tenant: str,
    cases: list[tuple[str, models.ReconciliationCase]],
    now: datetime,
) -> tuple[int, int]:
    """Record the cases. Returns how many changed something and how many were known already."""
    for account_id in sorted({c.account_id for _, c in cases}):
        await lock_account(conn, tenant, account_id, now)  # a decision in flight sees it or waits
    applied = duplicates = 0
    for event_id, case in cases:
        resolved = case.status.value == "RESOLVED"
        row = await (
            await conn.execute(
                """
                INSERT INTO reconciliation_cases (tenant_id, case_id, account_id, kind, status,
                    event_id, opened_at, received_at, resolved_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, case_id) DO UPDATE
                   SET status = 'RESOLVED', resolved_at = EXCLUDED.received_at,
                       event_id = EXCLUDED.event_id
                 WHERE reconciliation_cases.status = 'OPEN' AND EXCLUDED.status = 'RESOLVED'
                   AND reconciliation_cases.account_id = EXCLUDED.account_id
                RETURNING case_id
                """,
                [
                    tenant,
                    case.case_id,
                    case.account_id,
                    case.kind.value,
                    "RESOLVED" if resolved else "OPEN",
                    event_id,
                    case.opened_at,
                    now,
                    now if resolved else None,
                ],
            )
        ).fetchone()
        if row is None:
            duplicates += 1
        else:
            applied += 1
    return applied, duplicates


async def open_accounts(conn: Connection) -> set[str]:
    """The tenant's accounts that have an open case."""
    rows = await (
        await conn.execute(
            "SELECT DISTINCT account_id FROM reconciliation_cases WHERE status = 'OPEN'"
        )
    ).fetchall()
    return {r["account_id"] for r in rows}
