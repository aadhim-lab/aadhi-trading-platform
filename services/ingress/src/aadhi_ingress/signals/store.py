"""What the signal gateway keeps, in PostgreSQL. Every statement runs inside one workspace,
except those that find who a message is from: by the key that signed it (migration 0005), or by
the secret address it was sent to (migration 0006)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from aadhi_contracts import models
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from psycopg.types.json import Jsonb

__all__ = ["Address", "RegisteredKey", "Source", "Stored", "find_address", "find_key"]

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class RegisteredKey:
    tenant_id: str
    source_id: str
    public_key: str
    ends_at: datetime | None


@dataclass(frozen=True, slots=True)
class Address:
    """Whose a secret address is."""

    tenant_id: str
    source_id: str


@dataclass(frozen=True, slots=True)
class Source:
    """A registered source and what it may name."""

    source_id: str
    kind: str
    account_id: str
    name: str
    scope: Mapping[str, Any]
    created_by: str
    created_at: datetime
    revoked_at: datetime | None

    @classmethod
    def of(cls, row: Row) -> Source:
        return cls(**{name: row[name] for name in cls.__slots__})

    def strategy(self, ref: str) -> str | None:
        """The strategy version that the sender's name stands for."""
        return next(
            (s["strategy_version_id"] for s in self.scope["strategies"] if s["strategy_ref"] == ref),
            None,
        )  # fmt: skip

    def instrument(self, instrument_id: str) -> Mapping[str, Any] | None:
        return next(
            (i for i in self.scope["instruments"] if i["instrument_id"] == instrument_id), None
        )

    def shown(self, keys: Sequence[Row]) -> models.SignalSource:
        return models.SignalSource.model_validate(
            {
                "source_id": self.source_id,
                "kind": self.kind,
                "name": self.name,
                "account_id": self.account_id,
                "status": "REVOKED" if self.revoked_at else "ACTIVE",
                "strategies": self.scope["strategies"],
                "instruments": [
                    {
                        name: i.get(name)
                        for name in ("instrument_id", "symbol", "venue", "tradingview_symbol")
                    }
                    for i in self.scope["instruments"]
                ],
                "max_quantity": self.scope["max_quantity"],
                "max_per_minute": self.scope["max_per_minute"],
                "keys": keys,
                "created_by": self.created_by,
                "created_at": self.created_at,
                "revoked_at": self.revoked_at,
            }
        )


@dataclass(frozen=True, slots=True)
class Stored:
    """A message that was received, and its receipt."""

    signal_id: str
    source_id: str
    settled: bool
    message: Mapping[str, Any]
    receipt: dict[str, Any]
    received_at: datetime

    @classmethod
    def of(cls, row: Row) -> Stored:
        return cls(**{name: row[name] for name in cls.__slots__})


_STORED = "signal_id, source_id, settled, message, receipt, received_at"
_SOURCE = "source_id, kind, account_id, name, scope, created_by, created_at, revoked_at"


async def find_key(db: Database, key_id: str) -> RegisteredKey | None:
    """The key that a message names. Row-level security shows this transaction that one key
    and nothing else of any workspace."""
    async with db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.signal_key', %s, true)", (key_id,))
        cur = await conn.execute(
            "SELECT tenant_id, source_id, public_key, ends_at FROM signal_keys WHERE key_id = %s",
            (key_id,),
        )
        row = await cur.fetchone()
    return RegisteredKey(**row) if row else None


async def find_address(db: Database, token_sha256: str) -> Address | None:
    """Like ``find_key``: this transaction sees the one address whose secret was sent."""
    async with db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.signal_address', %s, true)", (token_sha256,))
        cur = await conn.execute(
            "SELECT tenant_id, source_id FROM signal_addresses WHERE token_sha256 = %s",
            (token_sha256,),
        )
        row = await cur.fetchone()
    return Address(**row) if row else None


async def add_address(
    conn: Connection, tenant_id: str, source_id: str, token_sha256: str, now: datetime
) -> None:
    await conn.execute(
        "INSERT INTO signal_addresses (tenant_id, source_id, token_sha256, created_at) "
        "VALUES (%s, %s, %s, %s)",
        (tenant_id, source_id, token_sha256, now),
    )


async def add_source(conn: Connection, tenant_id: str, source: Source) -> None:
    await conn.execute(
        "INSERT INTO signal_sources (tenant_id, source_id, kind, account_id, name, scope, "
        "created_by, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, source.source_id, source.kind, source.account_id, source.name,
         Jsonb(dict(source.scope)), source.created_by, source.created_at),
    )  # fmt: skip


async def add_key(
    conn: Connection, tenant_id: str, source_id: str, key_id: str, public_key: str, now: datetime
) -> None:
    try:
        await conn.execute(
            "INSERT INTO signal_keys (tenant_id, key_id, source_id, public_key, created_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            (tenant_id, key_id, source_id, public_key, now),
        )
    except psycopg.errors.UniqueViolation:
        raise ApiError.validation(
            "This key was registered before. Every source needs a new key of its own."
        ) from None


async def end_keys(conn: Connection, source_id: str, ends_at: datetime) -> None:
    """Every key of the source ends then, or earlier if that was set before."""
    await conn.execute(
        "UPDATE signal_keys SET ends_at = least(coalesce(ends_at, %s), %s) WHERE source_id = %s",
        (ends_at, ends_at, source_id),
    )


async def revoke(conn: Connection, source_id: str, now: datetime) -> None:
    await conn.execute(
        "UPDATE signal_sources SET revoked_at = %s WHERE source_id = %s", (now, source_id)
    )
    await end_keys(conn, source_id, now)


async def source(conn: Connection, source_id: str, *, lock: bool = False) -> Source | None:
    """With ``lock``, messages of one source are taken one after the other."""
    cur = await conn.execute(
        f"SELECT {_SOURCE} FROM signal_sources WHERE source_id = %s{' FOR UPDATE' if lock else ''}",  # noqa: S608
        (source_id,),
    )
    row = await cur.fetchone()
    return Source.of(row) if row else None


async def sources(conn: Connection) -> list[Source]:
    cur = await conn.execute(f"SELECT {_SOURCE} FROM signal_sources ORDER BY created_at DESC")  # noqa: S608
    return [Source.of(row) for row in await cur.fetchall()]


async def keys(conn: Connection, source_ids: Sequence[str]) -> dict[str, list[Row]]:
    cur = await conn.execute(
        "SELECT source_id, key_id, public_key, created_at, ends_at FROM signal_keys "
        "WHERE source_id = ANY(%s) ORDER BY created_at DESC, key_id DESC",
        (list(source_ids),),
    )
    found: dict[str, list[Row]] = {source_id: [] for source_id in source_ids}
    for row in await cur.fetchall():
        found[row.pop("source_id")].append(row)
    return found


async def by_hash(conn: Connection, source_id: str, message_sha256: str) -> Stored | None:
    cur = await conn.execute(
        f"SELECT {_STORED} FROM signals WHERE source_id = %s AND message_sha256 = %s",  # noqa: S608
        (source_id, message_sha256),
    )
    row = await cur.fetchone()
    return Stored.of(row) if row else None


async def by_id(conn: Connection, signal_id: str, *, lock: bool = False) -> Stored | None:
    cur = await conn.execute(
        f"SELECT {_STORED} FROM signals WHERE signal_id = %s{' FOR UPDATE' if lock else ''}",  # noqa: S608
        (signal_id,),
    )
    row = await cur.fetchone()
    return Stored.of(row) if row else None


async def newest(conn: Connection, source_id: str, limit: int) -> list[Stored]:
    cur = await conn.execute(
        f"SELECT {_STORED} FROM signals WHERE source_id = %s ORDER BY seq DESC LIMIT %s",  # noqa: S608
        (source_id, limit),
    )
    return [Stored.of(row) for row in await cur.fetchall()]


async def received_since(conn: Connection, source_id: str, since: datetime) -> int:
    cur = await conn.execute(
        "SELECT count(*) AS n FROM signals WHERE source_id = %s AND received_at > %s",
        (source_id, since),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row["n"])


async def used(conn: Connection, source_id: str, external_id: str, nonce: str) -> tuple[bool, bool]:
    """Whether an admitted message had this name, and whether one had this nonce."""
    cur = await conn.execute(
        "SELECT coalesce(bool_or(external_id = %s), false) AS name, "
        "coalesce(bool_or(nonce = %s), false) AS nonce FROM signals "
        "WHERE source_id = %s AND admitted AND (external_id = %s OR nonce = %s)",
        (external_id, nonce, source_id, external_id, nonce),
    )
    row = await cur.fetchone()
    assert row is not None
    return row["name"], row["nonce"]


async def add(
    conn: Connection, tenant_id: str, stored: Stored, message_sha256: str, *, admitted: bool
) -> None:
    await conn.execute(
        "INSERT INTO signals (tenant_id, signal_id, source_id, message_sha256, external_id, "
        "nonce, admitted, settled, message, receipt, received_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, stored.signal_id, stored.source_id, message_sha256,
         stored.message["external_id"], stored.message["nonce"], admitted, stored.settled,
         Jsonb(dict(stored.message)), Jsonb(stored.receipt), stored.received_at),
    )  # fmt: skip


async def settle(conn: Connection, signal_id: str, receipt: Mapping[str, Any]) -> None:
    await conn.execute(
        "UPDATE signals SET settled = true, receipt = %s WHERE signal_id = %s",
        (Jsonb(dict(receipt)), signal_id),
    )


async def add_event(conn: Connection, event: models.EventEnvelope) -> None:
    await conn.execute(
        "INSERT INTO outbox (tenant_id, event_id, envelope) VALUES (%s, %s, %s)",
        (event.tenant_id, event.event_id, Jsonb(event.to_wire())),
    )
