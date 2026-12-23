"""Where Passport events and exports are kept.

Events are append-only. The store gives one guarantee the rest of the service depends on:
appending to a decision is serialised, so two writers can never both become event ``n``.

``InMemoryPassportStore`` is used by tests and local development. The permanent store is
``aadhi_passport.pgstore.PostgresPassportStore``. ``UnavailableStore`` stands in when a
deployment has no database configured: it refuses everything, so nothing is signed that
would be lost at the next restart.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = [
    "IdempotencyMismatch",
    "InMemoryPassportStore",
    "PassportStore",
    "SigningKeyNotActive",
    "StoreUnavailable",
    "StoredExport",
    "UnavailableStore",
]

Event = dict[str, Any]
BuildEvent = Callable[[Sequence[Event]], tuple[Event, dict[str, Any]]]
"""Given the chain so far, returns the signed event and the bus envelope to publish."""


class StoreUnavailable(Exception):
    """The store could not be read or written. Nothing was signed or saved."""


class SigningKeyNotActive(StoreUnavailable):
    """The stored key history says this service's signing key has been retired or revoked.
    Nothing was signed or saved: an event signed now could never be verified."""


class IdempotencyMismatch(Exception):
    """An idempotency key was reused with a different request."""


@dataclass(slots=True)
class StoredExport:
    tenant_id: str
    record: dict[str, Any]
    """Wire form of ``PassportExport``."""
    files: dict[str, bytes] = field(default_factory=dict)
    media_types: dict[str, str] = field(default_factory=dict)


class PassportStore(Protocol):
    async def ping(self) -> bool: ...

    async def events(self, tenant_id: str, decision_id: str) -> list[Event]:
        """The chain of one decision in order. Empty when the tenant has no such decision."""
        ...

    async def append(
        self,
        tenant_id: str,
        decision_id: str,
        *,
        idempotency_key: str,
        request_hash: str,
        build: BuildEvent,
    ) -> Event:
        """Append one event atomically.

        ``build`` receives the current chain and returns the signed event and its bus
        envelope; both are stored together or not at all. A repeat of the same key and
        request returns the event stored the first time without calling ``build``.
        """
        ...

    async def outbox(self, tenant_id: str) -> list[dict[str, Any]]:
        """The tenant's envelopes, stored with their events and not yet handed to the bus."""
        ...

    async def save_export(
        self, export: StoredExport, *, idempotency_key: str, request_hash: str
    ) -> StoredExport: ...

    async def find_export(
        self, tenant_id: str, *, idempotency_key: str, request_hash: str
    ) -> StoredExport | None: ...

    async def get_export(self, tenant_id: str, export_id: str) -> StoredExport | None: ...


class InMemoryPassportStore:
    """Keeps everything in the process. For tests and local development only."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._chains: dict[tuple[str, str], list[Event]] = {}
        self._appends: dict[tuple[str, str], tuple[str, Event]] = {}
        self._outbox: list[tuple[str, dict[str, Any]]] = []
        self._exports: dict[tuple[str, str], StoredExport] = {}
        self._export_keys: dict[tuple[str, str], tuple[str, str]] = {}

    async def ping(self) -> bool:
        return True

    async def events(self, tenant_id: str, decision_id: str) -> list[Event]:
        return list(self._chains.get((tenant_id, decision_id), ()))

    async def append(
        self,
        tenant_id: str,
        decision_id: str,
        *,
        idempotency_key: str,
        request_hash: str,
        build: BuildEvent,
    ) -> Event:
        async with self._lock:
            seen = self._appends.get((tenant_id, idempotency_key))
            if seen is not None:
                if seen[0] != request_hash:
                    raise IdempotencyMismatch
                return seen[1]
            chain = self._chains.get((tenant_id, decision_id), [])
            event, envelope = build(tuple(chain))
            if event["sequence"] != len(chain):
                raise RuntimeError("an event must take the next sequence number")
            self._chains[(tenant_id, decision_id)] = [*chain, event]
            self._appends[(tenant_id, idempotency_key)] = (request_hash, event)
            self._outbox.append((tenant_id, envelope))
            return event

    async def outbox(self, tenant_id: str) -> list[dict[str, Any]]:
        return [envelope for owner, envelope in self._outbox if owner == tenant_id]

    async def save_export(
        self, export: StoredExport, *, idempotency_key: str, request_hash: str
    ) -> StoredExport:
        async with self._lock:
            seen = self._export_keys.get((export.tenant_id, idempotency_key))
            if seen is not None:
                if seen[0] != request_hash:
                    raise IdempotencyMismatch
                return self._exports[(export.tenant_id, seen[1])]
            export_id = str(export.record["export_id"])
            self._exports[(export.tenant_id, export_id)] = export
            self._export_keys[(export.tenant_id, idempotency_key)] = (request_hash, export_id)
            return export

    async def find_export(
        self, tenant_id: str, *, idempotency_key: str, request_hash: str
    ) -> StoredExport | None:
        seen = self._export_keys.get((tenant_id, idempotency_key))
        if seen is None:
            return None
        if seen[0] != request_hash:
            raise IdempotencyMismatch
        return self._exports[(tenant_id, seen[1])]

    async def get_export(self, tenant_id: str, export_id: str) -> StoredExport | None:
        return self._exports.get((tenant_id, export_id))


class UnavailableStore:
    """Refuses every read and write. Used when no database is configured outside
    development, so the service is not ready and signs nothing it could not keep."""

    async def ping(self) -> bool:
        return False

    async def events(self, tenant_id: str, decision_id: str) -> list[Event]:
        raise StoreUnavailable

    async def append(
        self,
        tenant_id: str,
        decision_id: str,
        *,
        idempotency_key: str,
        request_hash: str,
        build: BuildEvent,
    ) -> Event:
        raise StoreUnavailable

    async def outbox(self, tenant_id: str) -> list[dict[str, Any]]:
        raise StoreUnavailable

    async def save_export(
        self, export: StoredExport, *, idempotency_key: str, request_hash: str
    ) -> StoredExport:
        raise StoreUnavailable

    async def find_export(
        self, tenant_id: str, *, idempotency_key: str, request_hash: str
    ) -> StoredExport | None:
        raise StoreUnavailable

    async def get_export(self, tenant_id: str, export_id: str) -> StoredExport | None:
        raise StoreUnavailable
