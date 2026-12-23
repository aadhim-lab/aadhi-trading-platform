"""What replay needs from outside: read access to the Passport service, and a job store.

There is deliberately no port to the order manager, the risk service, a venue or market
data. Replay cannot place, change or cancel an order because it has nothing to do it with.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

__all__ = [
    "DecisionNotFound",
    "HttpPassportReader",
    "IdempotencyMismatch",
    "InMemoryReplayStore",
    "PassportReader",
    "PassportUnavailable",
    "ReplayStore",
    "UnconfiguredPassport",
]

Job = dict[str, Any]


class PassportUnavailable(Exception):
    """The Passport service could not be read."""


class DecisionNotFound(Exception):
    """The tenant has no such decision."""


class IdempotencyMismatch(Exception):
    """An idempotency key was reused with a different request."""


class PassportReader(Protocol):
    async def verified_events(
        self, tenant_id: str, decision_id: str, request_key: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The decision's signed events and the Passport service's verification of them."""
        ...


class UnconfiguredPassport:
    async def verified_events(
        self, tenant_id: str, decision_id: str, request_key: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        raise PassportUnavailable("the Passport service is not configured")


class HttpPassportReader:
    """Exports the decision's signed manifest and has it verified. Read-only calls plus the
    export request; nothing here changes a decision."""

    def __init__(
        self, client: httpx.AsyncClient, token_for_tenant: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client = client
        self._token_for_tenant = token_for_tenant

    async def verified_events(
        self, tenant_id: str, decision_id: str, request_key: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            headers = {"Authorization": f"Bearer {await self._token_for_tenant(tenant_id)}"}
            export = await self._client.post(
                f"/v1/decisions/{decision_id}/exports",
                json={"formats": ["JSON_MANIFEST"]},
                headers={**headers, "Idempotency-Key": request_key},
            )
            if export.status_code == 404:
                raise DecisionNotFound
            if export.status_code != 202:
                raise PassportUnavailable(f"export answered {export.status_code}")
            url = export.json().get("download_urls", {}).get("JSON_MANIFEST")
            if not url:
                raise PassportUnavailable("the export has no manifest")
            manifest = await self._client.get(url, headers=headers)
            verification = await self._client.post(
                "/v1/passport/verify", content=manifest.content, headers=headers
            )
            if manifest.status_code != 200 or verification.status_code != 200:
                raise PassportUnavailable("the manifest could not be read or verified")
            return list(manifest.json()["events"]), dict(verification.json())
        except httpx.HTTPError as exc:
            raise PassportUnavailable(type(exc).__name__) from exc


class ReplayStore(Protocol):
    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Job | None: ...

    async def save(
        self, tenant_id: str, idempotency_key: str, request_hash: str, job: Job, envelope: Job
    ) -> Job:
        """Store the job with its event and return the job that is kept for this key."""
        ...

    async def get(self, tenant_id: str, replay_id: str) -> Job | None: ...

    async def outbox(self, tenant_id: str) -> list[Job]: ...


class InMemoryReplayStore:
    """Keeps everything in the process. For tests and local development only."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._jobs: dict[tuple[str, str], Job] = {}
        self._keys: dict[tuple[str, str], tuple[str, str]] = {}
        self._outbox: list[tuple[str, Job]] = []

    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> Job | None:
        seen = self._keys.get((tenant_id, idempotency_key))
        if seen is None:
            return None
        if seen[0] != request_hash:
            raise IdempotencyMismatch
        return self._jobs[(tenant_id, seen[1])]

    async def save(
        self, tenant_id: str, idempotency_key: str, request_hash: str, job: Job, envelope: Job
    ) -> Job:
        async with self._lock:
            seen = self._keys.get((tenant_id, idempotency_key))
            if seen is not None:
                return self._jobs[(tenant_id, seen[1])]
            replay_id = str(job["replay_id"])
            self._jobs[(tenant_id, replay_id)] = job
            self._keys[(tenant_id, idempotency_key)] = (request_hash, replay_id)
            self._outbox.append((tenant_id, envelope))
            return job

    async def get(self, tenant_id: str, replay_id: str) -> Job | None:
        return self._jobs.get((tenant_id, replay_id))

    async def outbox(self, tenant_id: str) -> list[Job]:
        return [envelope for owner, envelope in self._outbox if owner == tenant_id]
