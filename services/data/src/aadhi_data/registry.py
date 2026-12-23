"""Instruments registered from a user's own records (decision record 0016).

A tradebook names each security by exchange, symbol and ISIN. That is the user's own
information about their own trades, and it is enough to give the security an identity
without copying any exchange's instrument list. A registered instrument:

- is identified by (venue, ISIN). Registering it again returns the same instrument;
- belongs to the tenant that registered it and is invisible to every other tenant;
- is marked ``provisional`` and ``USER_HISTORY``: it has no price and cannot be traded;
- is refused unless the venue is NSE or BSE and the ISIN is a well-formed Indian ISIN with
  a correct check digit, so a typing error does not become an instrument.

When an official instrument list is licensed, provisional records are matched to it by
ISIN; their IDs stay valid.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from aadhi_contracts import models
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from psycopg.types.json import Jsonb

__all__ = [
    "MAX_PER_TENANT",
    "MIGRATIONS",
    "MemoryRegistry",
    "PostgresRegistry",
    "Registry",
    "UnavailableRegistry",
    "check_item",
    "is_valid_isin",
    "provisional_instrument",
]

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
MAX_PER_TENANT = 20_000
VENUE_CALENDARS = {"NSE": "XNSE", "BSE": "XBOM"}
_ISIN = re.compile(r"^IN[A-Z0-9]{9}[0-9]$")
_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&_.\-]{0,31}$")

Key = tuple[str, str]  # (venue, isin)


def is_valid_isin(isin: str) -> bool:
    """A well-formed Indian ISIN whose check digit is right (ISO 6166, Luhn over the digits
    obtained by writing each letter as its position in the alphabet plus nine)."""
    if not _ISIN.match(isin):
        return False
    digits = "".join(str(int(char, 36)) for char in isin)
    total = 0
    for position, char in enumerate(reversed(digits)):
        value = int(char)
        if position % 2 == 1:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def check_item(venue: str, symbol: str, isin: str) -> str | None:
    """The reason an item cannot be registered, or None when it can."""
    if venue not in VENUE_CALENDARS:
        return "UNSUPPORTED_VENUE"
    if not is_valid_isin(isin):
        return "INVALID_ISIN"
    if not _SYMBOL.match(symbol):
        return "INVALID_SYMBOL"
    return None


def provisional_instrument(venue: str, symbol: str, isin: str) -> models.Instrument:
    """A new reference record. The trading rules are the finest the venue allows, because
    the real ones are not known; nothing can be traded on this record anyway."""
    return models.Instrument.model_validate(
        {
            "instrument_id": new_id("instrument"),
            "symbol": symbol,
            "venue": venue,
            # INF is the prefix of fund and ETF units; everything else here is a share.
            "asset_class": "ETF" if isin.startswith("INF") else "EQUITY",
            "quote_currency": "INR",
            "isin": isin,
            "tick_size": "0.01",
            "lot_size": "1",
            "min_quantity": "1",
            "contract_multiplier": "1",
            "calendar": VENUE_CALENDARS[venue],
            "status": "ACTIVE",
            "data_source": "USER_HISTORY",
            "provisional": True,
        }
    )


class Registry(Protocol):
    async def all(self, tenant_id: str) -> list[models.Instrument]: ...
    async def get(self, tenant_id: str, instrument_id: str) -> models.Instrument | None: ...
    async def register(
        self, tenant_id: str, items: Sequence[tuple[str, str, str]]
    ) -> dict[Key, models.Instrument]:
        """Return the tenant's instrument for each valid (venue, symbol, isin), creating the
        ones that do not exist. Items over the tenant's limit are left out."""

    async def ready(self) -> bool: ...


class MemoryRegistry:
    """For tests and local development. Keeps nothing across a restart."""

    def __init__(self, limit: int = MAX_PER_TENANT) -> None:
        self._tenants: dict[str, dict[Key, models.Instrument]] = {}
        self._limit = limit
        self._lock = asyncio.Lock()

    async def all(self, tenant_id: str) -> list[models.Instrument]:
        return list(self._tenants.get(tenant_id, {}).values())

    async def get(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        for instrument in self._tenants.get(tenant_id, {}).values():
            if instrument.instrument_id == instrument_id:
                return instrument
        return None

    async def register(
        self, tenant_id: str, items: Sequence[tuple[str, str, str]]
    ) -> dict[Key, models.Instrument]:
        async with self._lock:
            mine = self._tenants.setdefault(tenant_id, {})
            found: dict[Key, models.Instrument] = {}
            for venue, symbol, isin in items:
                key = (venue, isin)
                if key not in mine:
                    if len(mine) >= self._limit:
                        continue
                    mine[key] = provisional_instrument(venue, symbol, isin)
                found[key] = mine[key]
            return found

    async def ready(self) -> bool:
        return True


class PostgresRegistry:
    def __init__(self, database: Database, limit: int = MAX_PER_TENANT) -> None:
        self._db = database
        self._limit = limit

    async def close(self) -> None:
        await self._db.close()

    async def all(self, tenant_id: str) -> list[models.Instrument]:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute("SELECT instrument FROM provisional_instruments")
            return [models.Instrument.model_validate(r["instrument"]) for r in await cur.fetchall()]

    async def get(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        async with self._db.tenant(tenant_id) as conn:
            cur = await conn.execute(
                "SELECT instrument FROM provisional_instruments WHERE instrument_id = %s",
                (instrument_id,),
            )
            row = await cur.fetchone()
            return models.Instrument.model_validate(row["instrument"]) if row else None

    async def register(
        self, tenant_id: str, items: Sequence[tuple[str, str, str]]
    ) -> dict[Key, models.Instrument]:
        found: dict[Key, models.Instrument] = {}
        async with self._db.tenant(tenant_id) as conn:
            # One registration at a time per tenant, so the limit cannot be overshot.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", (tenant_id,)
            )
            cur = await conn.execute("SELECT count(*) AS n FROM provisional_instruments")
            row = await cur.fetchone()
            count = int(row["n"]) if row else 0
            for venue, symbol, isin in items:
                cur = await conn.execute(
                    "SELECT instrument FROM provisional_instruments WHERE venue = %s AND isin = %s",
                    (venue, isin),
                )
                existing = await cur.fetchone()
                if existing:
                    found[(venue, isin)] = models.Instrument.model_validate(existing["instrument"])
                    continue
                if count >= self._limit:
                    continue
                created = provisional_instrument(venue, symbol, isin)
                await conn.execute(
                    "INSERT INTO provisional_instruments (tenant_id, instrument_id, venue, isin, "
                    "symbol, instrument) VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        tenant_id,
                        created.instrument_id,
                        venue,
                        isin,
                        symbol,
                        Jsonb(created.to_wire()),
                    ),
                )
                count += 1
                found[(venue, isin)] = created
        return found

    async def ready(self) -> bool:
        return await self._db.ping()


class UnavailableRegistry:
    """Production with no database: nothing can be registered, and nothing is pretended."""

    async def all(self, tenant_id: str) -> list[models.Instrument]:
        return []

    async def get(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        return None

    async def register(
        self, tenant_id: str, items: Sequence[tuple[str, str, str]]
    ) -> dict[Key, models.Instrument]:
        raise ApiError.dependency_unavailable("The instrument registry")

    async def ready(self) -> bool:
        return False
