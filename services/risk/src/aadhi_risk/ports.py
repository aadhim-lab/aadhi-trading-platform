"""What the risk engine needs from other services, and how it asks.

Risk owns its limits, reservations and halts. Two facts come from elsewhere: prices and
instrument terms from the data service, and what an account is worth from the ledger. Each
is asked for through the service's API with the risk service's own token for the tenant,
never by reading another service's tables.

Fail closed: an answer that does not arrive, arrives late or cannot be read raises
``Unavailable``, and the decision records it as a failed check.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import ServiceTokenClient
from pydantic import ValidationError

__all__ = [
    "AccountValue",
    "AuditTrail",
    "DecisionRecord",
    "HttpAuditTrail",
    "HttpDecisionRecord",
    "HttpMarketView",
    "HttpPortfolioView",
    "MarketView",
    "PortfolioView",
    "Refused",
    "Unavailable",
]


class Unavailable(Exception):
    """The other service could not answer. Never treated as permission."""


class Refused(Exception):
    """The other service answered, and the answer was no."""


@dataclass(frozen=True, slots=True)
class AccountValue:
    """What an account is worth, from the book of record."""

    currency: str
    equity: Decimal


class MarketView(Protocol):
    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        """Terms of the instrument, or None if it does not exist."""
        ...

    async def quotes(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.Quote]:
        """Latest quote of each instrument that has one."""
        ...


class PortfolioView(Protocol):
    async def account_value(self, tenant_id: str, account_id: str) -> AccountValue | None:
        """Equity of the account, or None if the ledger does not know it."""
        ...


class DecisionRecord(Protocol):
    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_type: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Have the Passport sign and store one event of a decision. Returns the signed
        event. Raises ``Unavailable`` if it was not signed, whatever the reason."""
        ...


class _ServiceClient:
    def __init__(
        self,
        base_url: str,
        tokens: ServiceTokenClient,
        *,
        timeout_seconds: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._tokens = tokens
        self._timeout = timeout_seconds
        self._transport = transport

    async def _get(
        self, tenant_id: str, path: str, params: dict[str, str] | None = None
    ) -> httpx.Response | None:
        """The answer, or None for 404. Anything else that is not 200 is unavailable."""
        try:
            token = await self._tokens.token_for(tenant_id)
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.get(
                    path, params=params, headers={"Authorization": f"Bearer {token}"}
                )
        except (httpx.HTTPError, ApiError) as exc:
            raise Unavailable(path) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise Unavailable(f"{path}: {response.status_code}")
        return response


class HttpMarketView(_ServiceClient):
    """The data service (``packages/contracts/openapi/data.yaml``)."""

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        response = await self._get(tenant_id, f"/v1/markets/instruments/{instrument_id}")
        if response is None:
            return None
        try:
            return models.Instrument.model_validate(response.json())
        except (ValidationError, ValueError) as exc:
            raise Unavailable("instrument") from exc

    async def quotes(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.Quote]:
        if not instrument_ids:
            return {}
        response = await self._get(
            tenant_id, "/v1/markets/quotes", {"instrument_ids": ",".join(instrument_ids)}
        )
        if response is None:
            return {}
        try:
            items = models.QuoteList.model_validate(response.json()).items
        except (ValidationError, ValueError) as exc:
            raise Unavailable("quotes") from exc
        return {quote.instrument_id: quote for quote in items}


class HttpPortfolioView(_ServiceClient):
    """The ledger service (``packages/contracts/openapi/ledger.yaml``)."""

    async def account_value(self, tenant_id: str, account_id: str) -> AccountValue | None:
        response = await self._get(tenant_id, f"/v1/accounts/{account_id}/portfolio")
        if response is None:
            return None
        try:
            portfolio = models.Portfolio.model_validate(response.json())
        except (ValidationError, ValueError) as exc:
            raise Unavailable("portfolio") from exc
        if portfolio.equity.currency != portfolio.base_currency:
            raise Unavailable("portfolio equity is not in the account's currency")
        return AccountValue(currency=portfolio.base_currency, equity=portfolio.equity.amount)


class HttpDecisionRecord(_ServiceClient):
    """Passport service: ``POST /internal/v1/passport/events`` with the risk service's token."""

    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_type: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        path = "/internal/v1/passport/events"
        try:
            token = await self._tokens.token_for(tenant_id)
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    path,
                    json={
                        "decision_id": decision_id,
                        "event_type": event_type,
                        "event_time": event_time.isoformat().replace("+00:00", "Z"),
                        "payload": payload,
                    },
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Idempotency-Key": idempotency_key,
                    },
                )
        except (httpx.HTTPError, ApiError) as exc:
            raise Unavailable(path) from exc
        if response.status_code != 201:
            raise Unavailable(f"{path}: {response.status_code}")
        signed: dict[str, Any] = response.json()
        if not signed.get("signature") or not signed.get("event_hash"):
            raise Unavailable(f"{path}: the event came back unsigned")
        return signed


class AuditTrail(Protocol):
    async def record(self, tenant_id: str, draft: dict[str, Any], *, key: str) -> None:
        """Append one record to the tenant's audit trail. Raises ``Unavailable`` when the
        trail cannot be reached and ``Refused`` when it will not take the record."""
        ...


class HttpAuditTrail(_ServiceClient):
    """Control service: ``POST /internal/v1/audit/events`` with the risk service's token."""

    async def record(self, tenant_id: str, draft: dict[str, Any], *, key: str) -> None:
        path = "/internal/v1/audit/events"
        try:
            token = await self._tokens.token_for(tenant_id)
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    path,
                    json=draft,
                    headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
                )
        except (httpx.HTTPError, ApiError) as exc:
            raise Unavailable(path) from exc
        if response.status_code in (200, 201):
            return
        if response.status_code in (400, 403, 404, 409, 422):
            raise Refused(f"{path}: {response.status_code}")
        raise Unavailable(f"{path}: {response.status_code}")
