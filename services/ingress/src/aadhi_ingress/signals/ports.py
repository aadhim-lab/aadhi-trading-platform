"""What the signal gateway asks of other services: the terms of an instrument (data), an
assessment by the opportunity rules (research) and an entry in the audit trail (control).

There is deliberately no port to the order manager, the risk service or a venue. The gateway
cannot place, change or cancel an order because it has nothing to do it with.
"""

from __future__ import annotations

import os
from typing import Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import ServiceTokenClient

__all__ = [
    "Away",
    "GatewayPorts",
    "HttpGatewayPorts",
    "Refused",
    "UnconfiguredPorts",
    "ports_from_env",
]

SERVICE: Final = "ingress"
_TRY_AGAIN: Final = frozenset({401, 403, 408, 409, 425, 429})
"""Answers that say nothing about the signal itself."""


class Away(Exception):
    """The other service gave no answer that can be relied on."""


class Refused(Exception):
    """The opportunity rules took no candidate from it, for good."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


class GatewayPorts(Protocol):
    async def instrument(self, instrument_id: str, authorization: str) -> models.Instrument | None:
        """Read with the person's own access. None when they have no such instrument."""

    async def assess(
        self, tenant_id: str, signal: models.SignalSubmission, key: str
    ) -> dict[str, Any]:
        """The candidate that the opportunity rules made of it. ``key`` makes it safe to
        repeat. Raises ``Refused`` or ``Away``."""

    async def audit(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        """Append to the workspace's audit trail, or raise ``ApiError``."""


class HttpGatewayPorts:
    def __init__(
        self,
        tokens: ServiceTokenClient,
        *,
        data: httpx.AsyncClient,
        research: httpx.AsyncClient,
        control: httpx.AsyncClient,
    ) -> None:
        self._tokens = tokens
        self._data, self._research, self._control = data, research, control

    async def instrument(self, instrument_id: str, authorization: str) -> models.Instrument | None:
        try:
            response = await self._data.get(
                f"/v1/markets/instruments/{instrument_id}",
                headers={"Authorization": authorization},
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The instrument list") from None
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ApiError.dependency_unavailable("The instrument list")
        return models.Instrument.model_validate(response.json())

    async def assess(
        self, tenant_id: str, signal: models.SignalSubmission, key: str
    ) -> dict[str, Any]:
        try:
            token = await self._tokens.token_for(tenant_id)
            response = await self._research.post(
                "/internal/v1/signals",
                json=signal.to_wire(),
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
            )
            body = response.json()
        except (httpx.HTTPError, ApiError, ValueError) as exc:
            raise Away(type(exc).__name__) from exc
        if response.status_code == 201:
            return dict(body["candidate"])
        if 400 <= response.status_code < 500 and response.status_code not in _TRY_AGAIN:
            codes = body.get("reason_codes") or [body.get("code") or "REFUSED"]
            raise Refused(str(codes[0]), str(body.get("detail") or "The signal was refused."))
        raise Away(str(response.status_code))

    async def audit(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        token = await self._tokens.token_for(tenant_id)
        try:
            response = await self._control.post(
                "/internal/v1/audit/events",
                json=draft.to_wire(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": f"ingress-{draft.correlation_id}",
                },
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The audit trail") from None
        if response.status_code not in (200, 201):
            raise ApiError.dependency_unavailable("The audit trail")

    async def close(self) -> None:
        for client in (self._data, self._research, self._control):
            await client.aclose()


class UnconfiguredPorts:
    """No service identity is configured. Nothing is registered and no signal is taken."""

    async def instrument(self, instrument_id: str, authorization: str) -> models.Instrument | None:
        raise ApiError.dependency_unavailable("The instrument list")

    async def assess(
        self, tenant_id: str, signal: models.SignalSubmission, key: str
    ) -> dict[str, Any]:
        raise Away("not configured")

    async def audit(self, tenant_id: str, draft: models.AuditEventDraft) -> None:
        raise ApiError.dependency_unavailable("The audit trail")


def ports_from_env() -> GatewayPorts:
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is None:
        return UnconfiguredPorts()

    def client(name: str, default: str, timeout: float = 3.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=os.environ.get(name, default), timeout=timeout)

    return HttpGatewayPorts(
        tokens,
        data=client("AADHI_DATA_SERVICE_URL", "http://data:8000"),
        research=client("AADHI_RESEARCH_URL", "http://research:8000", 10.0),
        control=client("AADHI_CONTROL_URL", "http://control:8000"),
    )
