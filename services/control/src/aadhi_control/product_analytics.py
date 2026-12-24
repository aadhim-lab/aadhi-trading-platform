"""Which screens people use, counted only for those who allowed it (ADR 0038).

Off until a person says yes, and off again when the notice they agreed to changes. What can be
recorded is a closed list of screen names: no free text, no ID and nothing about trading fits
in. It stays in this database.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.db import Connection

from aadhi_control.context import now_utc

__all__ = ["NOTICE", "NOTICE_VERSION", "answer", "forget", "record", "state"]

# Raise the version with every change of the text: everybody is then asked again.
NOTICE_VERSION: Final = 1
NOTICE: Final = (
    "May we count which screens you open? It helps us see what is useful and what is hard to find. "
    "We store the day, the screen's name and whether you use the web or a phone app, for at most "
    "180 days. We never store what you trade, search for or type. It stays on our own server, "
    "nobody else receives it, and your workspace does not see it. You can say no, now or later, "
    "and everything works the same. When you switch it off, what was counted is deleted."
)
KEPT_FOR: Final = timedelta(days=180)


async def _lock(conn: Connection, user_id: str) -> None:
    """One at a time per person, so nothing is recorded behind a withdrawal's back."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('product-analytics:' || %s, 0))", [user_id]
    )


async def state(conn: Connection, user_id: str) -> models.ProductAnalytics:
    row = await (
        await conn.execute(
            "SELECT allowed, notice_version, decided_at FROM product_consents "
            "WHERE user_id = %s ORDER BY answer DESC LIMIT 1",
            [user_id],
        )
    ).fetchone()
    current = row is not None and row["notice_version"] == NOTICE_VERSION
    return models.ProductAnalytics(
        allowed=bool(row and current and row["allowed"]),
        notice_version=NOTICE_VERSION,
        notice=NOTICE,
        decided_at=row["decided_at"] if row and current else None,
    )


async def answer(
    conn: Connection, tenant_id: str, user_id: str, allowed: bool
) -> models.ProductAnalytics:
    """Keep a person's answer to the current notice. A no deletes what was counted."""
    await _lock(conn, user_id)
    await conn.execute(
        "INSERT INTO product_consents (tenant_id, user_id, allowed, notice_version, decided_at) "
        "VALUES (%s, %s, %s, %s, %s)",
        [tenant_id, user_id, allowed, NOTICE_VERSION, now_utc()],
    )
    if not allowed:
        await conn.execute("DELETE FROM product_use WHERE user_id = %s", [user_id])
    return await state(conn, user_id)


async def record(
    conn: Connection,
    tenant_id: str,
    user_id: str,
    client: models.ProductClient,
    screens: Sequence[models.ProductScreen],
) -> int:
    """Count opened screens for today. Returns how many were counted: none without consent."""
    await _lock(conn, user_id)
    if not (await state(conn, user_id)).allowed:
        return 0
    today = now_utc().date()
    await conn.execute("DELETE FROM product_use WHERE day < %s", [today - KEPT_FOR])
    for screen, opened in sorted(Counter(s.value for s in screens).items()):
        await conn.execute(
            """
            INSERT INTO product_use (tenant_id, user_id, day, client, screen, opened)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, user_id, day, client, screen)
            DO UPDATE SET opened = product_use.opened + excluded.opened
            """,
            [tenant_id, user_id, today, client.value, screen, opened],
        )
    return len(screens)


async def forget(conn: Connection, user_id: str) -> None:
    """A person leaves the workspace: their counts and their answers go too."""
    await _lock(conn, user_id)
    await conn.execute("DELETE FROM product_use WHERE user_id = %s", [user_id])
    await conn.execute("DELETE FROM product_consents WHERE user_id = %s", [user_id])
