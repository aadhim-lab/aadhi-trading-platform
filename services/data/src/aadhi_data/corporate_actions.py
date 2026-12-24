"""Corporate actions: splits, bonus issues and dividends (Version 3.0 section 2.2).

Two origins, never mixed up:

- ``SCHEDULED``: the simulated market's own published schedule, read from the seed. It is
  the same for everyone and is marked simulated.
- ``USER_RECORDED``: what someone in a workspace entered from their own statements for an
  NSE or BSE security, so that imported history can be carried across a split. It is seen
  by that workspace only. It is not an exchange feed, is not checked against one and may
  be incomplete; the response says so through ``origin``.

No exchange's corporate-action list is copied: none may be used without a licence.

The effect on a holding is given as an exact fraction (``factor_numerator`` over
``factor_denominator``, lowest terms). This module does not adjust positions or prices;
the ledger owns positions.
"""

from __future__ import annotations

import copy
import json
import unicodedata
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from math import gcd
from pathlib import Path
from typing import Any, Protocol

from aadhi_contracts import models, topics
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import is_valid_id, new_id
from psycopg.types.json import Jsonb

from aadhi_data.adjustment import ShareChanges, share_changes
from aadhi_data.calendars import get_calendar
from aadhi_data.clock import Clock, system_clock
from aadhi_data.market import MarketService

__all__ = [
    "MAX_PER_TENANT",
    "ActionStore",
    "CorporateActions",
    "MemoryActionStore",
    "PostgresActionStore",
    "UnavailableActionStore",
    "factor",
    "load_schedule",
]

SERVICE = "data"
MAX_PER_TENANT = 5000
EARLIEST = date(1990, 1, 1)
SCHEDULE = Path(__file__).parent / "seed" / "corporate_actions.json"
Type = models.CorporateActionType
MakeEvent = Callable[[int], models.EventEnvelope]


class Duplicate(Exception):
    """An action of this kind is already recorded for that security and ex-date."""

    def __init__(self, existing: models.CorporateAction) -> None:
        super().__init__(existing.corporate_action_id)
        self.existing = existing


class LimitReached(Exception):
    pass


def factor(kind: Type, ratio_new: int | None, ratio_old: int | None) -> tuple[int, int]:
    """Shares after over shares before, in lowest terms."""
    if kind is Type.DIVIDEND:
        return 1, 1
    if ratio_new is None or ratio_old is None or ratio_new < 1 or ratio_old < 1:
        raise ValueError("a split or bonus needs both ratios")
    numerator = ratio_new if kind is Type.SPLIT else ratio_old + ratio_new
    divisor = gcd(numerator, ratio_old)
    return numerator // divisor, ratio_old // divisor


def load_schedule(path: Path = SCHEDULE) -> dict[str, list[models.CorporateAction]]:
    """The simulated market's schedule, by instrument. Refuses a record that is not
    simulated, has a wrong factor or reuses an ID."""
    by_instrument: dict[str, list[models.CorporateAction]] = {}
    seen: set[str] = set()
    for raw in json.loads(path.read_text(encoding="utf-8"))["corporate_actions"]:
        action = models.CorporateAction.model_validate(raw)
        where = action.corporate_action_id
        if not is_valid_id(where, "corporate_action") or where in seen:
            raise ValueError(f"{where}: not a unique corporate action ID")
        seen.add(where)
        if action.origin.value != "SCHEDULED" or not action.simulated:
            raise ValueError(f"{where}: the schedule holds simulated actions only")
        if action.data_source is not models.DataSource.SYNTHETIC:
            raise ValueError(f"{where}: the schedule is for the simulated market only")
        expected = factor(action.type, action.ratio_new, action.ratio_old)
        if (action.factor_numerator, action.factor_denominator) != expected:
            raise ValueError(f"{where}: factor does not follow from the ratio")
        by_instrument.setdefault(action.instrument_id, []).append(action)
    return by_instrument


class ActionStore(Protocol):
    async def list(self, tenant_id: str, instrument_id: str) -> list[models.CorporateAction]: ...

    async def record(
        self,
        tenant_id: str,
        user_id: str,
        action: models.CorporateAction,
        key: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> models.CorporateAction:
        """Store the action and its event together. The same key returns the first result."""
        ...

    async def remove(
        self,
        tenant_id: str,
        user_id: str,
        corporate_action_id: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> bool: ...


Row = tuple[models.CorporateAction, str, str]  # action, recorded_by, idempotency key


class MemoryActionStore:
    def __init__(self, *, limit: int = MAX_PER_TENANT) -> None:
        self._limit = limit
        self._rows: dict[str, dict[str, Row]] = {}
        self._sequences: dict[tuple[str, str], int] = {}
        self.outbox: list[models.EventEnvelope] = []

    def _next(self, tenant_id: str, instrument_id: str) -> int:
        number = self._sequences.get((tenant_id, instrument_id), -1) + 1
        self._sequences[(tenant_id, instrument_id)] = number
        return number

    async def list(self, tenant_id: str, instrument_id: str) -> list[models.CorporateAction]:
        return [
            copy.deepcopy(action)
            for action, _, _ in self._rows.get(tenant_id, {}).values()
            if action.instrument_id == instrument_id
        ]

    async def record(
        self,
        tenant_id: str,
        user_id: str,
        action: models.CorporateAction,
        key: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> models.CorporateAction:
        rows = self._rows.setdefault(tenant_id, {})
        for existing, owner, used in rows.values():
            if owner == user_id and used == key:
                return copy.deepcopy(existing)
        for existing, _, _ in rows.values():
            same = (existing.instrument_id, existing.type, existing.ex_date)
            if same == (action.instrument_id, action.type, action.ex_date):
                raise Duplicate(copy.deepcopy(existing))
        if len(rows) >= self._limit:
            raise LimitReached
        event = make_event(action, self._next(tenant_id, action.instrument_id))
        rows[action.corporate_action_id] = (copy.deepcopy(action), user_id, key)
        self.outbox.append(event)
        return action

    async def remove(
        self,
        tenant_id: str,
        user_id: str,
        corporate_action_id: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> bool:
        rows = self._rows.get(tenant_id, {})
        found = rows.get(corporate_action_id)
        if found is None or found[1] != user_id:
            return False
        event = make_event(found[0], self._next(tenant_id, found[0].instrument_id))
        del rows[corporate_action_id]
        self.outbox.append(event)
        return True


class PostgresActionStore:
    def __init__(self, database: Database, *, limit: int = MAX_PER_TENANT) -> None:
        self._db = database
        self._limit = limit

    async def list(self, tenant_id: str, instrument_id: str) -> list[models.CorporateAction]:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "SELECT action FROM corporate_actions WHERE instrument_id = %s", (instrument_id,)
            )
            return [
                models.CorporateAction.model_validate(r["action"]) for r in await cur.fetchall()
            ]

    async def _emit(self, conn: Any, tenant_id: str, instrument_id: str, build: MakeEvent) -> None:
        cur = await conn.execute(
            "INSERT INTO event_sequences (tenant_id, partition_key, last) VALUES (%s, %s, 0) "
            "ON CONFLICT (tenant_id, partition_key) DO UPDATE SET last = event_sequences.last + 1 "
            "RETURNING last",
            (tenant_id, instrument_id),
        )
        row = await cur.fetchone()
        assert row is not None
        event = build(int(row["last"]))
        await conn.execute(
            "INSERT INTO outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
            (tenant_id, event.event_id, Jsonb(event.to_wire())),
        )

    async def record(
        self,
        tenant_id: str,
        user_id: str,
        action: models.CorporateAction,
        key: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> models.CorporateAction:
        async with self._db.tenant(tenant_id) as conn:
            # One recording at a time per tenant, so the limit cannot be overshot.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 3))", (tenant_id,)
            )
            cur = await conn.execute(
                "SELECT action FROM corporate_actions "
                "WHERE recorded_by = %s AND idempotency_key = %s",
                (user_id, key),
            )
            existing = await cur.fetchone()
            if existing:
                return models.CorporateAction.model_validate(existing["action"])
            cur = await conn.execute(
                "SELECT action FROM corporate_actions "
                "WHERE instrument_id = %s AND type = %s AND ex_date = %s",
                (action.instrument_id, action.type.value, action.ex_date),
            )
            same = await cur.fetchone()
            if same:
                raise Duplicate(models.CorporateAction.model_validate(same["action"]))
            cur = await conn.execute("SELECT count(*) AS n FROM corporate_actions")
            counts = await cur.fetchone()
            assert counts is not None
            if counts["n"] >= self._limit:
                raise LimitReached
            await conn.execute(
                "INSERT INTO corporate_actions (tenant_id, corporate_action_id, instrument_id, "
                "type, ex_date, action, recorded_by, idempotency_key, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    tenant_id,
                    action.corporate_action_id,
                    action.instrument_id,
                    action.type.value,
                    action.ex_date,
                    Jsonb(action.to_wire()),
                    user_id,
                    key,
                    action.recorded_at,
                ),
            )
            await self._emit(conn, tenant_id, action.instrument_id, lambda n: make_event(action, n))
            return action

    async def remove(
        self,
        tenant_id: str,
        user_id: str,
        corporate_action_id: str,
        make_event: Callable[[models.CorporateAction, int], models.EventEnvelope],
    ) -> bool:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "DELETE FROM corporate_actions WHERE corporate_action_id = %s "
                "AND recorded_by = %s RETURNING action",
                (corporate_action_id, user_id),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            action = models.CorporateAction.model_validate(row["action"])
            await self._emit(conn, tenant_id, action.instrument_id, lambda n: make_event(action, n))
            return True


class UnavailableActionStore:
    """Production without a database: the schedule is still served, recording is refused."""

    async def list(self, tenant_id: str, instrument_id: str) -> list[models.CorporateAction]:
        raise ApiError.dependency_unavailable("The database")

    async def record(self, *_: Any, **__: Any) -> models.CorporateAction:
        raise ApiError.dependency_unavailable("The database")

    async def remove(self, *_: Any, **__: Any) -> bool:
        raise ApiError.dependency_unavailable("The database")


def _note(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = unicodedata.normalize("NFC", value).strip()
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Co", "Zl", "Zp"} for c in cleaned):
        raise ApiError.validation("The note contains characters that cannot be shown.")
    return cleaned or None


class CorporateActions:
    def __init__(
        self,
        market: MarketService,
        store: ActionStore,
        *,
        schedule: dict[str, list[models.CorporateAction]] | None = None,
        clock: Clock = system_clock,
    ) -> None:
        self._market = market
        self._store = store
        self._schedule = load_schedule() if schedule is None else schedule
        self._clock = clock
        market.use_share_changes(self.share_changes)
        for instrument_id in self._schedule:
            instrument = market.master.find(instrument_id)
            if instrument is None or instrument.data_source is not models.DataSource.SYNTHETIC:
                raise ValueError(f"the schedule names {instrument_id}, not a simulated instrument")

    async def list(
        self,
        principal: Principal,
        *,
        instrument_id: str,
        start: date | None,
        end: date | None,
    ) -> models.CorporateActionList:
        instrument = await self._market.visible_instrument(principal, instrument_id)
        if start is not None and end is not None and end < start:
            raise ApiError.validation("'to' must not be before 'from'.")
        items = list(self._schedule.get(instrument.instrument_id, ()))
        if instrument.data_source is models.DataSource.USER_HISTORY:
            items += await self._store.list(principal.tenant_id, instrument.instrument_id)
        items = [
            a
            for a in items
            if (start is None or a.ex_date >= start) and (end is None or a.ex_date <= end)
        ]
        items.sort(key=lambda a: (a.ex_date, a.type.value, a.corporate_action_id))
        return models.CorporateActionList(items=items)

    async def share_changes(
        self, principal: Principal, instrument: models.Instrument
    ) -> ShareChanges:
        """The splits and bonus issues that apply to this caller's view of an instrument:
        the simulated schedule, and for an imported record what their workspace recorded."""
        items = list(self._schedule.get(instrument.instrument_id, ()))
        if instrument.data_source is models.DataSource.USER_HISTORY:
            items += await self._store.list(principal.tenant_id, instrument.instrument_id)
        # Only what has happened. An action whose ex-date is still ahead has changed no
        # share yet, so the adjusted series stays in the shares that trade today and ends
        # at the current price. On the ex-date the basis, and its hash, change.
        today = get_calendar(instrument.calendar or "24x7").local_date(self._clock())
        return share_changes(instrument, [a for a in items if a.ex_date <= today])

    def _event(self, topic: topics.Topic, tenant_id: str) -> Any:
        now = self._clock()

        def make(action: models.CorporateAction, sequence: int) -> models.EventEnvelope:
            return new_event(
                topic,
                action,
                producer=SERVICE,
                correlation_id=action.corporate_action_id,
                sequence=sequence,
                tenant_id=tenant_id,
                event_time=now,
                simulated=False,
            )

        return make

    async def record(
        self, principal: Principal, body: models.CorporateActionInput, key: str
    ) -> models.CorporateAction:
        instrument = await self._market.visible_instrument(principal, body.instrument_id)
        if instrument.data_source is not models.DataSource.USER_HISTORY:
            raise ApiError.unsupported(
                "Corporate actions can be recorded for NSE and BSE securities only. "
                "Other markets publish their own."
            )
        today = self._clock().date()
        if not EARLIEST <= body.ex_date <= today + timedelta(days=366):
            raise ApiError.validation("The ex-date must be between 1990 and one year from now.")
        ratios = (body.ratio_new, body.ratio_old)
        cash: Decimal | None = None
        if body.type is Type.DIVIDEND:
            if ratios != (None, None):
                raise ApiError.validation("A dividend has no ratio.")
            cash = body.cash_per_share
            if cash is None or cash <= 0 or cash > Decimal("1000000000"):
                raise ApiError.validation("A dividend needs a cash amount per share above zero.")
            if -int(cash.as_tuple().exponent) > 8:
                raise ApiError.validation("The cash amount has more than eight decimal places.")
        else:
            if body.cash_per_share is not None:
                raise ApiError.validation("A split or bonus issue has no cash amount.")
            if None in ratios:
                raise ApiError.validation("A split or bonus issue needs ratio_new and ratio_old.")
            if body.type is Type.SPLIT and body.ratio_new == body.ratio_old:
                raise ApiError.validation("A split must change the number of shares.")
        numerator, denominator = factor(body.type, *ratios)
        action = models.CorporateAction.model_validate(
            {
                "corporate_action_id": new_id("corporate_action"),
                "instrument_id": instrument.instrument_id,
                "type": body.type,
                "ex_date": body.ex_date,
                "ratio_new": body.ratio_new,
                "ratio_old": body.ratio_old,
                "factor_numerator": numerator,
                "factor_denominator": denominator,
                "cash_per_share": cash,
                "currency": instrument.quote_currency,
                "note": _note(body.note),
                "origin": "USER_RECORDED",
                "data_source": instrument.data_source,
                "simulated": False,
                "recorded_at": self._clock(),
            }
        )
        make = self._event(topics.MARKET_CORPORATE_ACTION_RECORDED_V1, principal.tenant_id)
        try:
            return await self._store.record(
                principal.tenant_id, principal.subject, action, key, make
            )
        except Duplicate as found:
            same = ("ratio_new", "ratio_old", "cash_per_share")
            if all(getattr(found.existing, f) == getattr(action, f) for f in same):
                # Two people reading the same statement record the same fact once.
                return found.existing
            raise ApiError.conflict(
                "A different corporate action of this kind is already recorded for that ex-date. "
                "Remove it first to change it."
            ) from None
        except LimitReached:
            raise ApiError.conflict(
                "Your workspace has recorded the most corporate actions allowed."
            ) from None

    async def remove(self, principal: Principal, corporate_action_id: str) -> None:
        make = self._event(topics.MARKET_CORPORATE_ACTION_REMOVED_V1, principal.tenant_id)
        if not await self._store.remove(
            principal.tenant_id, principal.subject, corporate_action_id, make
        ):
            raise ApiError.not_found("Corporate action")
