"""Where the Passport service records who took a decision record out of the platform.

An export leaves the platform, so it is written to the workspace's audit trail (control
service) before it is handed over. If the trail cannot take the entry, nothing is handed
over. The entry holds the hash of the record and never its content.
"""

from __future__ import annotations

import os
from typing import Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import ServiceTokenClient

__all__ = ["AuditTrail", "ControlAudit", "NoAudit", "UnavailableAudit", "audit_from_env"]

SERVICE: Final = "passport"


class AuditTrail(Protocol):
    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        """Append to the tenant's audit trail. Raises ``DEPENDENCY_UNAVAILABLE`` if the
        entry was not accepted."""


class ControlAudit:
    """The control service's audit trail, written with this service's own token."""

    def __init__(self, tokens: ServiceTokenClient, client: httpx.AsyncClient) -> None:
        self._tokens, self._client = tokens, client

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        token = await self._tokens.token_for(tenant_id)
        try:
            response = await self._client.post(
                "/internal/v1/audit/events",
                json=draft.to_wire(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": f"passport-{draft.correlation_id}",
                },
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The audit trail") from None
        if response.status_code not in (200, 201):
            raise ApiError.dependency_unavailable("The audit trail")

    async def close(self) -> None:
        await self._client.aclose()


class NoAudit:
    """Development without a control service: there is no audit trail to write to."""

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        return None


class UnavailableAudit:
    """Production without the means to write the trail: no export is handed over."""

    async def record(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        raise ApiError.dependency_unavailable("The audit trail")


def audit_from_env() -> AuditTrail:
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is not None:
        url = os.environ["AADHI_CONTROL_URL"].strip()
        return ControlAudit(tokens, httpx.AsyncClient(base_url=url, timeout=3.0))
    if os.environ.get("AADHI_ENV", "development") == "production":
        return UnavailableAudit()
    return NoAudit()
