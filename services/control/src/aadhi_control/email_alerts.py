"""Alerts by email: what a person chose, their proven address, and what they are to be told
(ADR 0087).

Everything is off until the person switches it on and types back a code that was sent to their
address. An email never holds a figure worked out from prices whose provider forbids passing
them on, and a subject line never holds a figure or a name. Sending is ``mailer``'s work: here
an item is only stored, in the transaction of the event that caused it.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, time, timedelta
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo, available_timezones

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from aadhi_control import policy
from aadhi_control.context import now_utc

__all__ = [
    "CODE_TRIES",
    "KINDS",
    "bot_stopped",
    "confirm",
    "forget",
    "limit_reached",
    "next_summary",
    "price_reached",
    "save",
    "send_code",
    "state",
]

NOTICE: Final = (
    "We send these to the address you sign in with, only after you confirm it with a code, and "
    "only the kinds you switch on. They pass through an email provider, so keep in mind that "
    "email is less private than this app. The daily summary shows what your simulated accounts "
    "are worth. You can switch everything off here at any time."
)
CODE_LIFETIME: Final = timedelta(minutes=15)
CODE_TRIES: Final = 5
CODES_PER_HOUR: Final = 3
CODE_PAUSE: Final = timedelta(minutes=1)
SUMMARY_AT: Final = time(8, 0)
"""When a daily summary is made, on the person's own clock."""

KINDS: Final = {
    "BOT_STOPPED": "bot_stopped",
    "LOSS_LIMIT": "loss_limit",
    "PRICE_REACHED": "price_reached",
}


def _digest(user_id: str, address: str, code: str) -> str:
    """A code proves the one address it was sent to."""
    return hashlib.sha256(f"email-code:{user_id}:{address}:{code}".encode()).hexdigest()


def next_summary(zone: str, now: datetime) -> datetime:
    """The next 08:00 on the clock of ``zone`` after ``now``."""
    local = now.astimezone(ZoneInfo(zone))
    day = local.date() if local.time() < SUMMARY_AT else local.date() + timedelta(days=1)
    return datetime.combine(day, SUMMARY_AT, tzinfo=ZoneInfo(zone)).astimezone(now.tzinfo)


async def _load(conn: Connection, tenant_id: str, user_id: str) -> dict[str, Any]:
    """The person's row, locked, made on first use."""
    await conn.execute(
        "INSERT INTO email_choices (tenant_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        [tenant_id, user_id],
    )
    row = await (
        await conn.execute(
            "SELECT c.*, u.email FROM email_choices c JOIN users u USING (user_id) "
            "WHERE c.user_id = %s FOR UPDATE OF c",
            [user_id],
        )
    ).fetchone()
    if row is None:
        raise RuntimeError("the choices were not stored")
    return row


async def state(conn: Connection, user_id: str, *, available: bool) -> models.EmailAlerts:
    row = await (
        await conn.execute(
            "SELECT u.email, c.* FROM users u LEFT JOIN email_choices c USING (user_id) "
            "WHERE u.user_id = %s",
            [user_id],
        )
    ).fetchone()
    if row is None:
        raise ApiError.not_found("Person")
    return models.EmailAlerts(
        available=available,
        address=row["email"],
        confirmed=row["confirmed_email"] == row["email"],
        bot_stopped=bool(row["bot_stopped"]),
        loss_limit=bool(row["loss_limit"]),
        price_reached=bool(row["price_reached"]),
        daily_summary=bool(row["daily_summary"]),
        time_zone=row["time_zone"] or "UTC",
        notice=NOTICE,
    )


async def save(
    conn: Connection, tenant_id: str, user_id: str, choice: models.EmailAlertsChoice
) -> None:
    if choice.time_zone not in available_timezones():
        raise ApiError.validation("This time zone is not known.")
    before = await _load(conn, tenant_id, user_id)
    due = before["summary_due_at"]
    if not choice.daily_summary:
        due = None
    elif due is None or before["time_zone"] != choice.time_zone:
        due = next_summary(choice.time_zone, now_utc())
    await conn.execute(
        """
        UPDATE email_choices SET bot_stopped = %s, loss_limit = %s, price_reached = %s,
               daily_summary = %s, time_zone = %s, summary_due_at = %s
        WHERE user_id = %s
        """,
        [
            choice.bot_stopped, choice.loss_limit, choice.price_reached, choice.daily_summary,
            choice.time_zone, due, user_id,
        ],
    )  # fmt: skip
    # What waits is not sent any more once its kind is off.
    off = [kind for kind, name in KINDS.items() if not getattr(choice, name)]
    await conn.execute(
        "DELETE FROM email_items WHERE user_id = %s AND kind = ANY(%s) AND gathered_at IS NULL",
        [user_id, off],
    )
    if not choice.daily_summary:
        await conn.execute("DELETE FROM summary_values WHERE user_id = %s", [user_id])


async def send_code(conn: Connection, tenant_id: str, user_id: str, *, product: str) -> None:
    """Put a new code on its way to the person's address. Earlier codes stop working."""
    row = await _load(conn, tenant_id, user_id)
    if row["confirmed_email"] == row["email"]:
        raise ApiError.conflict("Your address is confirmed already.")
    now = now_utc()
    sent = await (
        await conn.execute(
            "SELECT count(*) AS n, max(created_at) AS last, min(created_at) AS first FROM emails "
            "WHERE user_id = %s AND kind = 'CODE' AND created_at > %s",
            [user_id, now - timedelta(hours=1)],
        )
    ).fetchone()
    if sent and sent["n"]:
        free = sent["last"] + CODE_PAUSE
        if sent["n"] >= CODES_PER_HOUR:
            free = sent["first"] + timedelta(hours=1)
        if free > now:
            raise ApiError.rate_limited(int((free - now).total_seconds()) + 1)
    code = f"{secrets.randbelow(1_000_000):06d}"
    digest = _digest(user_id, row["email"], code)
    await conn.execute(
        "UPDATE email_choices SET code_hash = %s, code_expires_at = %s, code_tries = 0 "
        "WHERE user_id = %s",
        [digest, now + CODE_LIFETIME, user_id],
    )
    await conn.execute(
        "INSERT INTO emails (email_id, tenant_id, user_id, kind, subject, body, code_hash, "
        "created_at, next_try_at) VALUES (%s, %s, %s, 'CODE', %s, %s, %s, %s, %s)",
        [
            new_id("email"), tenant_id, user_id, "Confirm your email address",
            f"Your code is {code}\n\nType it in {product}, under Settings, to get alerts at this "
            "address. It works for 15 minutes.\n\nIf you did not ask for this, ignore this email. "
            "Nothing more will be sent to you.\n",
            digest, now, now,
        ],
    )  # fmt: skip


async def confirm(
    conn: Connection, tenant_id: str, user_id: str, code: str
) -> Literal["CONFIRMED", "ALREADY", "WRONG"]:
    """Confirm the address if the code is right. A wrong one is counted, so the caller must let
    the transaction commit before it refuses."""
    row = await _load(conn, tenant_id, user_id)
    if row["confirmed_email"] == row["email"]:
        return "ALREADY"
    usable = (
        row["code_hash"] is not None
        and row["code_tries"] < CODE_TRIES
        and row["code_expires_at"] > now_utc()
    )
    if not usable or not hmac.compare_digest(
        row["code_hash"], _digest(user_id, row["email"], code)
    ):
        await conn.execute(
            "UPDATE email_choices SET code_tries = code_tries + 1 WHERE user_id = %s", [user_id]
        )
        return "WRONG"
    await conn.execute(
        """
        UPDATE email_choices SET confirmed_email = %s, confirmed_at = %s, code_hash = NULL,
               code_expires_at = NULL, summary_due_at = %s
        WHERE user_id = %s
        """,
        [
            row["email"], now_utc(),
            next_summary(row["time_zone"], now_utc()) if row["daily_summary"] else None, user_id,
        ],
    )  # fmt: skip
    return "CONFIRMED"


async def forget(conn: Connection, user_id: str) -> None:
    """A person leaves the workspace: nothing that waits is sent, and their choices go too."""
    for table in ("email_items", "emails", "summary_values", "email_choices"):
        await conn.execute(f"DELETE FROM {table} WHERE user_id = %s", [user_id])  # noqa: S608


# What people are told ------------------------------------------------------------------------


async def _tell(
    conn: Connection, tenant_id: str, *, kind: str, key: str, title: str, detail: str,
    at: datetime, account_id: str | None = None, user_id: str | None = None,
) -> None:  # fmt: skip
    """Store an item for everyone who asked for this kind and may see the account, by the same
    rule as the list in the app, or for the one person it belongs to."""
    await conn.execute(
        f"""
        INSERT INTO email_items
          (tenant_id, user_id, kind, dedupe_key, account_id, title, detail, happened_at)
        SELECT m.tenant_id, m.user_id, %(kind)s, %(key)s, %(account)s, %(title)s, %(detail)s, %(at)s
        FROM email_choices c
        JOIN memberships m USING (tenant_id, user_id)
        JOIN users u USING (user_id)
        WHERE c.{KINDS[kind]} AND c.confirmed_email = u.email
          AND m.status = 'ACTIVE' AND u.status = 'ACTIVE'
          AND (m.user_id = %(user)s
               OR (%(user)s::text IS NULL
                   AND (m.roles && %(overseers)s
                        OR EXISTS (SELECT 1 FROM membership_accounts ma
                                   WHERE ma.user_id = m.user_id AND ma.account_id = %(account)s))))
        ON CONFLICT DO NOTHING
        """,  # noqa: S608 - the column is one of three fixed names
        {
            "kind": kind, "key": key, "title": title, "detail": detail, "at": at,
            "account": account_id, "user": user_id,
            "overseers": [role.value for role in policy.ACCOUNT_OVERSEERS],
        },
    )  # fmt: skip


async def _account_name(conn: Connection, account_id: str) -> str:
    row = await (
        await conn.execute("SELECT name FROM accounts WHERE account_id = %s", [account_id])
    ).fetchone()
    return f"“{row['name']}”" if row else "one of your accounts"


async def bot_stopped(
    conn: Connection, tenant_id: str, bot: models.Bot, sequence: int, at: datetime
) -> None:
    await _tell(
        conn, tenant_id, kind="BOT_STOPPED", key=f"bot:{bot.bot_id}:{sequence}",
        title="A bot stopped by itself",
        detail=(
            f"“{bot.name}” in the account {await _account_name(conn, bot.account_id)}: "
            f"{bot.state_reason or 'No reason was given.'} It does nothing more until you start "
            "it again."
        ),
        at=at, account_id=bot.account_id,
    )  # fmt: skip


_LIMITS: Final = {
    "MAX_DAILY_LOSS": (
        "A daily loss limit was reached",
        "reached its daily loss limit. Waiting orders that would add to a position are being "
        "cancelled.",
    ),
    "MAX_LOSING_STREAK": (
        "An account paused after losing trades in a row",
        "lost on several trades in a row. New positions are refused for 24 hours after the last "
        "loss.",
    ),
    "MARGIN_SHORT": (
        "An account no longer covers its margin",
        "has too little free cash for its futures and options. New positions are refused. Nothing "
        "is closed for you: closing a position frees its margin.",
    ),
    "MAX_DRAWDOWN_PCT": (
        "A drawdown limit was reached",
        "fell from its highest value by as much as its limit allows. Waiting orders that would "
        "add to a position are being cancelled.",
    ),
}


async def limit_reached(conn: Connection, tenant_id: str, breach: models.LimitBreach) -> None:
    """Without the amounts: they can come from prices that may not be passed on, and the event
    does not say whether they do."""
    title, what = _LIMITS[str(breach.limit)]
    await _tell(
        conn, tenant_id, kind="LOSS_LIMIT", key=f"limit:{breach.breach_id}", title=title,
        detail=f"The account {await _account_name(conn, breach.account_id)} {what}",
        at=breach.reached_at, account_id=breach.account_id,
    )  # fmt: skip


async def price_reached(
    conn: Connection, tenant_id: str, alert: models.PriceAlert, event_id: str, at: datetime
) -> None:
    """With the level the person set, never the market price that reached it."""
    side = "at or above" if alert.condition == "ABOVE" else "at or below"
    kind = "generated" if alert.simulated else "real"
    await _tell(
        conn, tenant_id, kind="PRICE_REACHED", key=f"price:{event_id}",
        title="A price alert was reached",
        detail=(
            f"{alert.symbol} is {side} the level you set, {alert.price:f} {alert.currency} "
            f"({kind} prices)." + (f" Your note: {alert.note}" if alert.note else "")
        ),
        at=at, user_id=alert.user_id,
    )  # fmt: skip
