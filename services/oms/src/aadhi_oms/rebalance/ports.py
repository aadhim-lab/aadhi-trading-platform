"""What a proposal reads from other services, with this service's own token: the mandate
from risk and instrument terms from the data service; and, with the caller's token, the
holdings from the ledger."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

import httpx
from aadhi_contracts import models

from aadhi_oms.orders.ports import Refused, ServiceClient, Unavailable, _parse

__all__ = ["Books", "HttpBooks", "HttpMandates", "HttpTerms", "InstrumentTerms", "Mandates"]


class Mandates(Protocol):
    async def mandate(self, tenant_id: str, account_id: str, mandate_id: str) -> models.Mandate | None: ...  # fmt: skip


class Books(Protocol):
    async def holdings(self, account_id: str, *, authorization: str) -> dict[str, Decimal]: ...


class InstrumentTerms(Protocol):
    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None: ...


class HttpMandates(ServiceClient):
    """Risk service: the mandates of one account, read with ``listMandates``."""

    async def mandate(self, tenant_id: str, account_id: str, mandate_id: str) -> models.Mandate | None:  # fmt: skip
        cursor: str | None = None
        for _ in range(20):
            params = {"account_id": account_id, "limit": "200"}
            if cursor:
                params["cursor"] = cursor
            page = _parse(models.MandatePage, await self._call(tenant_id, "GET", "/v1/mandates", params=params))  # fmt: skip
            for item in page.items:
                if item.mandate_id == mandate_id:
                    return item
            cursor = page.next_cursor
            if not cursor:
                break
        return None


class HttpBooks:
    """Ledger service: what the account holds, from the book of record. Read with the
    caller's own token, so a proposal sees exactly the accounts its caller may see."""

    def __init__(self, base_url: str, *, timeout_seconds: float = 3.0, transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self._base_url, self._timeout, self._transport = base_url.rstrip("/"), timeout_seconds, transport  # fmt: skip

    async def holdings(self, account_id: str, *, authorization: str) -> dict[str, Decimal]:
        held: dict[str, Decimal] = {}
        cursor: str | None = None
        path = f"/v1/accounts/{account_id}/positions"
        for _ in range(50):
            params = {"limit": "200"}
            if cursor:
                params["cursor"] = cursor
            try:
                async with httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout, transport=self._transport) as client:  # fmt: skip
                    response = await client.get(path, params=params, headers={"Authorization": authorization})  # fmt: skip
            except (httpx.HTTPError, OSError) as exc:
                raise Unavailable(f"{path}: {type(exc).__name__}") from exc
            if response.status_code == 404:
                return {}  # the ledger has no book for the account yet: it holds nothing
            if response.status_code != 200:
                raise Unavailable(f"{path}: {response.status_code}")
            try:
                page = _parse(models.PositionPage, response.json())
            except ValueError as exc:
                raise Unavailable(f"{path}: unreadable answer") from exc
            for position in page.items:
                held[position.instrument_id] = position.quantity
            cursor = page.next_cursor
            if not cursor:
                break
        return held


class HttpTerms(ServiceClient):
    """Data service: the terms of one instrument."""

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        try:
            data = await self._call(tenant_id, "GET", f"/v1/markets/instruments/{instrument_id}")
        except Refused as refused:
            if refused.status == 404:
                return None
            raise
        return _parse(models.Instrument, data)
