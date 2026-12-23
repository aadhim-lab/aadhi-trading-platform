"""Where watchlists and price alerts are kept: in memory for development and tests, in
PostgreSQL otherwise. Both stores behave the same; the tests run against both.

Every method names the tenant and the owner. One person never reads or changes another
person's watchlist or alert, in the same tenant or any other.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from aadhi_contracts import models
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from psycopg.types.json import Jsonb

__all__ = [
    "MAX_ACTIVE_ALERTS",
    "MAX_WATCHLISTS",
    "LimitReached",
    "MemoryPersonalStore",
    "PersonalStore",
    "PostgresPersonalStore",
    "UnavailablePersonalStore",
    "VersionMismatch",
]

MAX_WATCHLISTS = 50
MAX_ACTIVE_ALERTS = 200
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

Status = models.PriceAlertStatus
MakeEvent = Callable[[models.PriceAlert, int], models.EventEnvelope]
"""Builds the event for a settled alert from the alert and its sequence number: 0 for the
first event of an alert, one more each time it was re-armed."""
Page = tuple[datetime, str]  # (created_at, price_alert_id) of the last alert already returned


class LimitReached(Exception):
    pass


class VersionMismatch(Exception):
    pass


class PersonalStore(Protocol):
    async def list_watchlists(self, tenant_id: str, user_id: str) -> list[models.Watchlist]: ...

    async def create_watchlist(
        self, tenant_id: str, user_id: str, watchlist: models.Watchlist, key: str
    ) -> models.Watchlist: ...

    async def get_watchlist(
        self, tenant_id: str, user_id: str, watchlist_id: str
    ) -> models.Watchlist | None: ...

    async def replace_watchlist(
        self,
        tenant_id: str,
        user_id: str,
        watchlist_id: str,
        *,
        name: str,
        instrument_ids: Sequence[str],
        expected_version: int,
        now: datetime,
    ) -> models.Watchlist | None: ...

    async def delete_watchlist(self, tenant_id: str, user_id: str, watchlist_id: str) -> bool: ...

    async def create_alert(
        self, tenant_id: str, alert: models.PriceAlert, key: str
    ) -> models.PriceAlert: ...

    async def get_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str
    ) -> models.PriceAlert | None: ...

    async def list_alerts(
        self,
        tenant_id: str,
        user_id: str,
        *,
        status: Status | None,
        after: Page | None,
        limit: int,
    ) -> list[models.PriceAlert]: ...

    async def delete_alert(self, tenant_id: str, user_id: str, price_alert_id: str) -> bool: ...

    async def rearm_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str, expires_at: datetime | None
    ) -> models.PriceAlert | None: ...

    async def active_alerts(self, limit: int) -> list[tuple[str, models.PriceAlert]]:
        """Active alerts of every tenant, oldest first, each with its tenant."""
        ...

    async def settle_alert(
        self, tenant_id: str, settled: models.PriceAlert, make_event: MakeEvent
    ) -> bool:
        """Move an alert from ACTIVE to the state in ``settled`` and record its event, both
        or neither. False when the alert is no longer active: someone else settled it."""
        ...

    async def ready(self) -> bool: ...


def _rearmed(alert: models.PriceAlert, expires_at: datetime | None) -> models.PriceAlert:
    return alert.model_copy(
        update={
            "status": Status.ACTIVE,
            "expires_at": expires_at,
            "triggered_at": None,
            "triggered_price": None,
        }
    )


class MemoryPersonalStore:
    def __init__(
        self, *, max_watchlists: int = MAX_WATCHLISTS, max_active_alerts: int = MAX_ACTIVE_ALERTS
    ) -> None:
        self._max_watchlists = max_watchlists
        self._max_active = max_active_alerts
        self._watchlists: dict[tuple[str, str], dict[str, tuple[models.Watchlist, str]]] = {}
        self._alerts: dict[str, dict[str, tuple[models.PriceAlert, str, int]]] = {}
        self.outbox: list[models.EventEnvelope] = []

    # -- watchlists --------------------------------------------------------------------

    async def list_watchlists(self, tenant_id: str, user_id: str) -> list[models.Watchlist]:
        mine = self._watchlists.get((tenant_id, user_id), {})
        return sorted(
            (copy.deepcopy(w) for w, _ in mine.values()),
            key=lambda w: (w.created_at, w.watchlist_id),
        )

    async def create_watchlist(
        self, tenant_id: str, user_id: str, watchlist: models.Watchlist, key: str
    ) -> models.Watchlist:
        mine = self._watchlists.setdefault((tenant_id, user_id), {})
        for existing, used in mine.values():
            if used == key:
                return copy.deepcopy(existing)
        if len(mine) >= self._max_watchlists:
            raise LimitReached
        mine[watchlist.watchlist_id] = (copy.deepcopy(watchlist), key)
        return watchlist

    async def get_watchlist(
        self, tenant_id: str, user_id: str, watchlist_id: str
    ) -> models.Watchlist | None:
        found = self._watchlists.get((tenant_id, user_id), {}).get(watchlist_id)
        return copy.deepcopy(found[0]) if found else None

    async def replace_watchlist(
        self,
        tenant_id: str,
        user_id: str,
        watchlist_id: str,
        *,
        name: str,
        instrument_ids: Sequence[str],
        expected_version: int,
        now: datetime,
    ) -> models.Watchlist | None:
        mine = self._watchlists.get((tenant_id, user_id), {})
        found = mine.get(watchlist_id)
        if found is None:
            return None
        current, key = found
        if current.version != expected_version:
            raise VersionMismatch
        changed = current.model_copy(
            update={
                "name": name,
                "instrument_ids": list(instrument_ids),
                "version": current.version + 1,
                "updated_at": now,
            }
        )
        mine[watchlist_id] = (changed, key)
        return copy.deepcopy(changed)

    async def delete_watchlist(self, tenant_id: str, user_id: str, watchlist_id: str) -> bool:
        return self._watchlists.get((tenant_id, user_id), {}).pop(watchlist_id, None) is not None

    # -- alerts ------------------------------------------------------------------------

    def _mine(self, tenant_id: str, user_id: str) -> list[models.PriceAlert]:
        return [a for a, _, _ in self._alerts.get(tenant_id, {}).values() if a.user_id == user_id]

    async def create_alert(
        self, tenant_id: str, alert: models.PriceAlert, key: str
    ) -> models.PriceAlert:
        rows = self._alerts.setdefault(tenant_id, {})
        for existing, used, _ in rows.values():
            if existing.user_id == alert.user_id and used == key:
                return copy.deepcopy(existing)
        active = [a for a in self._mine(tenant_id, alert.user_id) if a.status is Status.ACTIVE]
        if len(active) >= self._max_active:
            raise LimitReached
        rows[alert.price_alert_id] = (copy.deepcopy(alert), key, 1)
        return alert

    async def get_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str
    ) -> models.PriceAlert | None:
        found = self._alerts.get(tenant_id, {}).get(price_alert_id)
        if found is None or found[0].user_id != user_id:
            return None
        return copy.deepcopy(found[0])

    async def list_alerts(
        self,
        tenant_id: str,
        user_id: str,
        *,
        status: Status | None,
        after: Page | None,
        limit: int,
    ) -> list[models.PriceAlert]:
        mine = sorted(
            self._mine(tenant_id, user_id),
            key=lambda a: (a.created_at, a.price_alert_id),
            reverse=True,
        )
        return [
            copy.deepcopy(a)
            for a in mine
            if (status is None or a.status is status)
            and (after is None or (a.created_at, a.price_alert_id) < after)
        ][:limit]

    async def delete_alert(self, tenant_id: str, user_id: str, price_alert_id: str) -> bool:
        if await self.get_alert(tenant_id, user_id, price_alert_id) is None:
            return False
        del self._alerts[tenant_id][price_alert_id]
        return True

    async def rearm_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str, expires_at: datetime | None
    ) -> models.PriceAlert | None:
        current = await self.get_alert(tenant_id, user_id, price_alert_id)
        if current is None:
            return None
        if current.status is Status.ACTIVE:
            return current
        active = [a for a in self._mine(tenant_id, user_id) if a.status is Status.ACTIVE]
        if len(active) >= self._max_active:
            raise LimitReached
        _, key, arming = self._alerts[tenant_id][price_alert_id]
        changed = _rearmed(current, expires_at)
        self._alerts[tenant_id][price_alert_id] = (changed, key, arming + 1)
        return copy.deepcopy(changed)

    async def active_alerts(self, limit: int) -> list[tuple[str, models.PriceAlert]]:
        found = [
            (tenant_id, copy.deepcopy(alert))
            for tenant_id, rows in self._alerts.items()
            for alert, _, _ in rows.values()
            if alert.status is Status.ACTIVE
        ]
        found.sort(key=lambda pair: (pair[1].created_at, pair[1].price_alert_id))
        return found[:limit]

    async def settle_alert(
        self, tenant_id: str, settled: models.PriceAlert, make_event: MakeEvent
    ) -> bool:
        found = self._alerts.get(tenant_id, {}).get(settled.price_alert_id)
        if found is None or found[0].status is not Status.ACTIVE:
            return False
        _, key, arming = found
        event = make_event(settled, arming - 1)
        self._alerts[tenant_id][settled.price_alert_id] = (copy.deepcopy(settled), key, arming)
        self.outbox.append(event)
        return True

    async def ready(self) -> bool:
        return True


def _watchlist(row: dict[str, Any]) -> models.Watchlist:
    return models.Watchlist(
        watchlist_id=row["watchlist_id"],
        name=row["name"],
        instrument_ids=row["instrument_ids"],
        version=row["version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


_WATCHLIST = "watchlist_id, name, instrument_ids, version, created_at, updated_at"


class PostgresPersonalStore:
    def __init__(
        self,
        database: Database,
        *,
        max_watchlists: int = MAX_WATCHLISTS,
        max_active_alerts: int = MAX_ACTIVE_ALERTS,
    ) -> None:
        self._db = database
        self._max_watchlists = max_watchlists
        self._max_active = max_active_alerts

    @property
    def database(self) -> Database:
        return self._db

    async def _lock_owner(self, conn: Any, tenant_id: str, user_id: str) -> None:
        """One change at a time per person, so a limit cannot be overshot."""
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 2))", (f"{tenant_id}/{user_id}",)
        )

    # -- watchlists --------------------------------------------------------------------

    async def list_watchlists(self, tenant_id: str, user_id: str) -> list[models.Watchlist]:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                f"SELECT {_WATCHLIST} FROM watchlists WHERE user_id = %s "  # noqa: S608
                "ORDER BY created_at, watchlist_id",
                (user_id,),
            )
            return [_watchlist(row) for row in await cur.fetchall()]

    async def create_watchlist(
        self, tenant_id: str, user_id: str, watchlist: models.Watchlist, key: str
    ) -> models.Watchlist:
        async with self._db.tenant(tenant_id) as conn:
            await self._lock_owner(conn, tenant_id, user_id)
            cur = await conn.execute(
                f"SELECT {_WATCHLIST} FROM watchlists WHERE user_id = %s "  # noqa: S608
                "AND idempotency_key = %s",
                (user_id, key),
            )
            existing = await cur.fetchone()
            if existing:
                return _watchlist(existing)
            cur = await conn.execute(
                "SELECT count(*) AS n FROM watchlists WHERE user_id = %s", (user_id,)
            )
            row = await cur.fetchone()
            if row and int(row["n"]) >= self._max_watchlists:
                raise LimitReached
            await conn.execute(
                "INSERT INTO watchlists (tenant_id, user_id, watchlist_id, name, instrument_ids, "
                "version, idempotency_key, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    tenant_id,
                    user_id,
                    watchlist.watchlist_id,
                    watchlist.name,
                    Jsonb(list(watchlist.instrument_ids)),
                    watchlist.version,
                    key,
                    watchlist.created_at,
                    watchlist.updated_at,
                ),
            )
            return watchlist

    async def get_watchlist(
        self, tenant_id: str, user_id: str, watchlist_id: str
    ) -> models.Watchlist | None:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                f"SELECT {_WATCHLIST} FROM watchlists "  # noqa: S608
                "WHERE user_id = %s AND watchlist_id = %s",
                (user_id, watchlist_id),
            )
            row = await cur.fetchone()
            return _watchlist(row) if row else None

    async def replace_watchlist(
        self,
        tenant_id: str,
        user_id: str,
        watchlist_id: str,
        *,
        name: str,
        instrument_ids: Sequence[str],
        expected_version: int,
        now: datetime,
    ) -> models.Watchlist | None:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "UPDATE watchlists SET name = %s, instrument_ids = %s, version = version + 1, "  # noqa: S608
                "updated_at = %s WHERE user_id = %s AND watchlist_id = %s AND version = %s "
                f"RETURNING {_WATCHLIST}",
                (name, Jsonb(list(instrument_ids)), now, user_id, watchlist_id, expected_version),
            )
            row = await cur.fetchone()
            if row:
                return _watchlist(row)
            cur = await conn.execute(
                "SELECT 1 AS found FROM watchlists WHERE user_id = %s AND watchlist_id = %s",
                (user_id, watchlist_id),
            )
            if await cur.fetchone():
                raise VersionMismatch
            return None

    async def delete_watchlist(self, tenant_id: str, user_id: str, watchlist_id: str) -> bool:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "DELETE FROM watchlists WHERE user_id = %s AND watchlist_id = %s",
                (user_id, watchlist_id),
            )
            return cur.rowcount > 0

    # -- alerts ------------------------------------------------------------------------

    async def _active_count(self, conn: Any, user_id: str) -> int:
        cur = await conn.execute(
            "SELECT count(*) AS n FROM price_alerts WHERE user_id = %s AND status = 'ACTIVE'",
            (user_id,),
        )
        row = await cur.fetchone()
        return int(row["n"]) if row else 0

    async def create_alert(
        self, tenant_id: str, alert: models.PriceAlert, key: str
    ) -> models.PriceAlert:
        async with self._db.tenant(tenant_id) as conn:
            await self._lock_owner(conn, tenant_id, alert.user_id)
            cur = await conn.execute(
                "SELECT alert FROM price_alerts WHERE user_id = %s AND idempotency_key = %s",
                (alert.user_id, key),
            )
            existing = await cur.fetchone()
            if existing:
                return models.PriceAlert.model_validate(existing["alert"])
            if await self._active_count(conn, alert.user_id) >= self._max_active:
                raise LimitReached
            await conn.execute(
                "INSERT INTO price_alerts (tenant_id, user_id, price_alert_id, status, created_at, "
                "alert, idempotency_key) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    tenant_id,
                    alert.user_id,
                    alert.price_alert_id,
                    alert.status.value,
                    alert.created_at,
                    Jsonb(alert.to_wire()),
                    key,
                ),
            )
            return alert

    async def get_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str
    ) -> models.PriceAlert | None:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "SELECT alert FROM price_alerts WHERE user_id = %s AND price_alert_id = %s",
                (user_id, price_alert_id),
            )
            row = await cur.fetchone()
            return models.PriceAlert.model_validate(row["alert"]) if row else None

    async def list_alerts(
        self,
        tenant_id: str,
        user_id: str,
        *,
        status: Status | None,
        after: Page | None,
        limit: int,
    ) -> list[models.PriceAlert]:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "SELECT alert FROM price_alerts WHERE user_id = %s "
                "AND (%s::text IS NULL OR status = %s) "
                "AND (%s::timestamptz IS NULL OR (created_at, price_alert_id) < (%s, %s)) "
                "ORDER BY created_at DESC, price_alert_id DESC LIMIT %s",
                (
                    user_id,
                    status.value if status else None,
                    status.value if status else None,
                    after[0] if after else None,
                    after[0] if after else None,
                    after[1] if after else None,
                    limit,
                ),
            )
            return [models.PriceAlert.model_validate(r["alert"]) for r in await cur.fetchall()]

    async def delete_alert(self, tenant_id: str, user_id: str, price_alert_id: str) -> bool:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "DELETE FROM price_alerts WHERE user_id = %s AND price_alert_id = %s",
                (user_id, price_alert_id),
            )
            return cur.rowcount > 0

    async def rearm_alert(
        self, tenant_id: str, user_id: str, price_alert_id: str, expires_at: datetime | None
    ) -> models.PriceAlert | None:
        async with self._db.tenant(tenant_id) as conn:
            await self._lock_owner(conn, tenant_id, user_id)
            cur = await conn.execute(
                "SELECT alert FROM price_alerts WHERE user_id = %s AND price_alert_id = %s FOR UPDATE",
                (user_id, price_alert_id),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            current = models.PriceAlert.model_validate(row["alert"])
            if current.status is Status.ACTIVE:
                return current
            if await self._active_count(conn, user_id) >= self._max_active:
                raise LimitReached
            changed = _rearmed(current, expires_at)
            await conn.execute(
                "UPDATE price_alerts SET status = 'ACTIVE', alert = %s, arming = arming + 1 "
                "WHERE user_id = %s AND price_alert_id = %s",
                (Jsonb(changed.to_wire()), user_id, price_alert_id),
            )
            return changed

    async def active_alerts(self, limit: int) -> list[tuple[str, models.PriceAlert]]:
        async with self._db.no_tenant() as conn:
            await conn.execute("SELECT set_config('app.alert_evaluator', 'on', true)")
            cur = await conn.execute(
                "SELECT tenant_id, alert FROM price_alerts WHERE status = 'ACTIVE' "
                "ORDER BY created_at, price_alert_id LIMIT %s",
                (limit,),
            )
            return [
                (row["tenant_id"], models.PriceAlert.model_validate(row["alert"]))
                for row in await cur.fetchall()
            ]

    async def settle_alert(
        self, tenant_id: str, settled: models.PriceAlert, make_event: MakeEvent
    ) -> bool:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "UPDATE price_alerts SET status = %s, alert = %s "
                "WHERE price_alert_id = %s AND status = 'ACTIVE' RETURNING arming",
                (settled.status.value, Jsonb(settled.to_wire()), settled.price_alert_id),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            event = make_event(settled, int(row["arming"]) - 1)
            await conn.execute(
                "INSERT INTO outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
                (tenant_id, event.event_id, Jsonb(event.to_wire())),
            )
            return True

    async def ready(self) -> bool:
        return await self._db.ping()


class UnavailablePersonalStore:
    """Production without a database: every request is refused, nothing is kept in memory."""

    def __getattr__(self, name: str) -> Any:
        async def refuse(*_: Any, **__: Any) -> Any:
            if name == "ready":
                return False
            if name == "active_alerts":
                return []
            raise ApiError.dependency_unavailable("The database")

        return refuse
