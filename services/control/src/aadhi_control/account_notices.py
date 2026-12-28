"""What needs attention about an account: a loss limit that was reached, or a bot that
stopped by itself (ADR 0026, ADR 0051).

The risk engine decides when a limit is reached and when that ends. This only keeps what it
said, for the people who may see the account.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.ids import new_id

__all__ = ["apply", "apply_bot", "model"]

_ENDED = {
    "NEW_DAY": "a new trading day began",
    "RECOVERED": "the account is back inside the limit",
    "LIMIT_CHANGED": "the limit was changed",
}

_COVERED = "the free cash covers the margin again"
_RUN_OVER = "a trade did not lose, or 24 hours passed since the last loss"


def _words(breach: models.LimitBreach) -> tuple[str, str]:
    unit = f" {breach.currency}" if breach.currency else "%"
    seen, limit = f"{breach.observed:f}{unit}", f"{breach.limit_value:f}{unit}"
    if breach.limit == "MAX_DAILY_LOSS":
        title = "An account reached its daily loss limit"
        detail = f"The loss today was {seen} and the limit is {limit}."
    elif breach.limit == "MAX_LOSING_STREAK":
        title = "An account paused after losing trades in a row"
        detail = (
            f"The last {breach.observed:f} closed trades lost money and the limit is "
            f"{breach.limit_value:f}. New positions are refused for 24 hours after the last loss."
        )
    elif breach.limit == "MARGIN_SHORT":
        title = "An account no longer covers its margin"
        detail = (
            f"Its futures and options need {limit} and {seen} is free. New positions are "
            "refused. Nothing is closed for you: closing a position frees its margin."
        )
    else:
        title = "An account reached its drawdown limit"
        detail = f"The fall from the highest value was {seen} and the limit is {limit}."
    if breach.cleared_at is None:
        detail += " Waiting orders that would add to a position are being cancelled."
    else:
        over = {"MAX_LOSING_STREAK": _RUN_OVER, "MARGIN_SHORT": _COVERED}.get(str(breach.limit))
        ended = _ENDED | ({"RECOVERED": over} if over else {})
        reason = ended.get(str(breach.to_wire()["cleared_reason"]), "the risk engine cleared it")
        detail += f" It ended because {reason}."
    return title, detail


async def apply(
    conn: Connection, tenant_id: str, breach: models.LimitBreach
) -> models.AlertStatus | None:
    """Open or close the notice of a breach. None when the event is old or a repeat."""
    title, detail = _words(breach)
    row = await (
        await conn.execute(
            """
            INSERT INTO account_notices (notice_id, tenant_id, account_id, subject_id,
                                         source_sequence, kind, title, detail, first_at,
                                         resolved_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, subject_id) DO UPDATE
              SET source_sequence = excluded.source_sequence, detail = excluded.detail,
                  resolved_at = excluded.resolved_at
              WHERE account_notices.source_sequence < excluded.source_sequence
            RETURNING resolved_at
            """,
            [
                new_id("alert"),
                tenant_id,
                breach.account_id,
                breach.breach_id,
                breach.sequence,
                str(breach.limit),
                title,
                detail,
                breach.reached_at,
                breach.cleared_at,
            ],
        )
    ).fetchone()
    return None if row is None else _status(row)


_STOPPED_ITSELF = frozenset({models.BotState.HALTED, models.BotState.ERROR})


async def apply_bot(
    conn: Connection, tenant_id: str, bot: models.Bot, sequence: int, at: datetime
) -> models.AlertStatus | None:
    """Open a notice when a bot stopped without a person asking, and close it once a person
    started, resumed or stopped the bot. None when nothing changed. A bot that stops again
    has its notice opened anew, unread."""
    if bot.state not in _STOPPED_ITSELF:
        ended = await (
            await conn.execute(
                "UPDATE account_notices SET resolved_at = %s, source_sequence = %s "
                "WHERE subject_id = %s AND resolved_at IS NULL AND source_sequence < %s RETURNING 1",
                [at, sequence, bot.bot_id, sequence],
            )
        ).fetchone()
        return None if ended is None else models.AlertStatus.RESOLVED
    detail = (
        f"“{bot.name}”: {bot.state_reason or 'No reason was given.'} "
        "It does nothing more until a person starts it again."
    )
    opened = await (
        await conn.execute(
            """
            INSERT INTO account_notices (notice_id, tenant_id, account_id, subject_id,
                                         source_sequence, kind, title, detail, first_at)
            VALUES (%s, %s, %s, %s, %s, 'BOT_STOPPED', 'A bot stopped by itself', %s, %s)
            ON CONFLICT (tenant_id, subject_id) DO UPDATE
              SET source_sequence = excluded.source_sequence, detail = excluded.detail,
                  first_at = excluded.first_at, resolved_at = NULL,
                  acknowledged_at = NULL, acknowledged_by = NULL
              WHERE account_notices.source_sequence < excluded.source_sequence
            RETURNING 1
            """,
            [new_id("alert"), tenant_id, bot.account_id, bot.bot_id, sequence, detail, at],
        )
    ).fetchone()
    return None if opened is None else models.AlertStatus.OPEN


def _status(row: dict[str, Any]) -> models.AlertStatus:
    return models.AlertStatus.OPEN if row["resolved_at"] is None else models.AlertStatus.RESOLVED


def model(row: dict[str, Any]) -> models.AccountNotice:
    hidden = {"tenant_id", "subject_id", "source_sequence"}
    fields = {name: value for name, value in row.items() if name not in hidden}
    # Nothing in this build is live, so every notice is about simulated trading.
    return models.AccountNotice.model_validate(fields | {"status": _status(row), "simulated": True})
