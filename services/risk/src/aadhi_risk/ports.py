"""What the risk engine needs from other services, and how it asks.

Risk owns its limits, reservations and halts. Two facts come from elsewhere: prices and
instrument terms from the data service, and what an account is worth from the ledger. Each
is asked for through the service's API with the risk service's own token for the tenant,
never by reading another service's tables.

Fail closed: an answer that does not arrive, arrives late or cannot be read raises
``Unavailable``, and the decision records it as a failed check.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import ServiceTokenClient
from pydantic import ValidationError

from aadhi_risk.triggers import Day

log = logging.getLogger("aadhi.risk.ports")
ACCOUNTS_AT_ONCE = 20
"""The most accounts the ledger values in one answer."""
_LOOK_BACK = timedelta(days=45)
"""Long enough for twenty trading days with a holiday week among them."""
_DAYS_KEPT = 300.0
"""Seconds an answer about finished days is used again. They change once a day; the price
they are compared with is asked for on every decision."""

__all__ = [
    "ACCOUNTS_AT_ONCE",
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
    "ServiceClient",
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
    complete: bool = True
    """False when the ledger left something out of the sum for want of a price or a rate."""


class MarketView(Protocol):
    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        """Terms of the instrument, or None if it does not exist."""
        ...

    async def quotes(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.Quote]:
        """Latest quote of each instrument that has one."""
        ...

    async def days(self, tenant_id: str, instrument_id: str, now: datetime) -> list[Day]:
        """The finished trading days of about the last month, oldest first, in today's
        shares. Empty when the instrument has none."""
        ...

    async def final_settlements(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.FinalSettlement] | None:
        """The final settlement of each of the contracts that has one. None when the data
        service refuses the whole request because one of them is not there to be seen."""
        ...


class PortfolioView(Protocol):
    async def account_value(self, tenant_id: str, account_id: str) -> AccountValue | None:
        """Equity of the account, or None if the ledger does not know it."""
        ...

    async def account_values(
        self, tenant_id: str, account_ids: Sequence[str]
    ) -> dict[str, AccountValue]:
        """``account_value`` of at most ``ACCOUNTS_AT_ONCE`` accounts. One that is not known
        now is missing."""
        ...


class DecisionRecord(Protocol):
    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_time: datetime,
        events: Sequence[tuple[str, dict[str, Any]]],
        idempotency_key: str,
    ) -> list[dict[str, Any]]:
        """Have the Passport sign and store events of a decision (type and payload), all of
        them or none. Returns the signed events. Raises ``Unavailable`` if they were not
        signed, whatever the reason."""
        ...


class ServiceClient:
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
        # One client for good: making one takes some ten milliseconds and opens a connection of
        # its own, and a decision asks five times. It lets go of an idle connection before the
        # other service does (130 s), and nothing is ever sent a second time by itself.
        self._http = httpx.AsyncClient(
            base_url=self._base_url, timeout=timeout_seconds, transport=transport,
            limits=httpx.Limits(keepalive_expiry=60),
        )  # fmt: skip

    async def close(self) -> None:
        await self._http.aclose()

    async def _get(
        self, tenant_id: str, path: str, params: dict[str, str] | None = None
    ) -> httpx.Response | None:
        """The answer, or None for 404. Anything else that is not 200 is unavailable."""
        try:
            token = await self._tokens.token_for(tenant_id)
            response = await self._http.get(
                path, params=params, headers={"Authorization": f"Bearer {token}"}
            )
        except (httpx.HTTPError, ApiError) as exc:
            raise Unavailable(path) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise Unavailable(f"{path}: {response.status_code}")
        return response


class HttpMarketView(ServiceClient):
    """The data service (``packages/contracts/openapi/data.yaml``)."""

    def __init__(
        self, base_url: str, tokens: ServiceTokenClient, *, timeout_seconds: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:  # fmt: skip
        super().__init__(base_url, tokens, timeout_seconds=timeout_seconds, transport=transport)
        self._days: dict[tuple[str, str], tuple[float, list[Day]]] = {}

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
            # A ledger from before this question, during an update. It is no answer about any
            # account: read as "none has a value", it would switch the loss limits off.
            raise Unavailable("portfolios")
        try:
            items = models.QuoteList.model_validate(response.json()).items
        except (ValidationError, ValueError) as exc:
            raise Unavailable("quotes") from exc
        return {quote.instrument_id: quote for quote in items}

    async def final_settlements(
        self, tenant_id: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.FinalSettlement] | None:
        if not instrument_ids:
            return {}
        response = await self._get(
            tenant_id, "/v1/markets/settlement-prices/final",
            {"instrument_ids": ",".join(instrument_ids)},
        )  # fmt: skip
        if response is None:
            return None
        try:
            items = models.FinalSettlementList.model_validate(response.json()).items
        except (ValidationError, ValueError) as exc:
            raise Unavailable("final settlement prices") from exc
        return {item.instrument_id: item for item in items if item.instrument_id in instrument_ids}

    async def days(self, tenant_id: str, instrument_id: str, now: datetime) -> list[Day]:
        kept = self._days.get((tenant_id, instrument_id))
        if kept is not None and monotonic() - kept[0] < _DAYS_KEPT:
            return kept[1]
        response = await self._get(
            tenant_id, "/v1/markets/candles",
            {"instrument_id": instrument_id, "interval": "1d", "adjustment": "SPLITS", "limit": "100",
             "from": (now - _LOOK_BACK).isoformat(), "to": now.isoformat()},
        )  # fmt: skip
        if response is None:
            return []
        try:
            page = models.CandlePage.model_validate(response.json())
        except (ValidationError, ValueError) as exc:
            raise Unavailable("candles") from exc
        found = [Day(high=c.high, low=c.low, close=c.close, on=c.start.date()) for c in page.items]  # fmt: skip
        if len(self._days) >= 2_000:
            self._days.clear()
        self._days[(tenant_id, instrument_id)] = (monotonic(), found)
        return found


class HttpPortfolioView(ServiceClient):
    """The ledger service (``packages/contracts/openapi/ledger.yaml``)."""

    async def account_value(self, tenant_id: str, account_id: str) -> AccountValue | None:
        response = await self._get(tenant_id, f"/v1/accounts/{account_id}/portfolio")
        if response is None:
            return None
        try:
            return _worth(models.Portfolio.model_validate(response.json()))
        except (ValidationError, ValueError) as exc:
            raise Unavailable("portfolio") from exc

    async def account_values(
        self, tenant_id: str, account_ids: Sequence[str]
    ) -> dict[str, AccountValue]:
        response = await self._get(
            tenant_id, "/internal/v1/account-portfolios", {"account_ids": ",".join(account_ids)}
        )
        if response is None:
            # A ledger from before this question, during an update. It is no answer about any
            # account: read as "none has a value", it would switch the loss limits off.
            raise Unavailable("portfolios")
        try:
            items = models.PortfolioList.model_validate(response.json()).items
        except (ValidationError, ValueError) as exc:
            raise Unavailable("portfolios") from exc
        found = {}
        for portfolio in items:
            try:
                found[portfolio.account_id] = _worth(portfolio)
            except Unavailable:
                log.warning("an account's value is not in its own currency")
        return found


def _worth(portfolio: models.Portfolio) -> AccountValue:
    if portfolio.equity.currency != portfolio.base_currency:
        raise Unavailable("portfolio equity is not in the account's currency")
    return AccountValue(
        currency=portfolio.base_currency,
        equity=portfolio.equity.amount,
        complete=portfolio.valuation_complete is not False
        and all(a.field != "equity" for a in portfolio.absences or []),
    )


class HttpDecisionRecord(ServiceClient):
    """Passport service: ``POST /internal/v1/passport/event-batches`` with the risk service's token."""

    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_time: datetime,
        events: Sequence[tuple[str, dict[str, Any]]],
        idempotency_key: str,
    ) -> list[dict[str, Any]]:
        path = "/internal/v1/passport/event-batches"
        time = event_time.isoformat().replace("+00:00", "Z")
        try:
            token = await self._tokens.token_for(tenant_id)
            response = await self._http.post(
                path,
                json={
                    "events": [
                        {
                            "decision_id": decision_id,
                            "event_type": event_type,
                            "event_time": time,
                            "payload": payload,
                        }
                        for event_type, payload in events
                    ]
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
        try:
            signed: list[dict[str, Any]] = response.json()["events"]
            kept = [(event["decision_id"], event["event_type"]) for event in signed]
            whole = all(event["signature"] and event["event_hash"] for event in signed)
        except (ValueError, KeyError, TypeError) as exc:
            raise Unavailable(f"{path}: the answer cannot be read") from exc
        if not whole or kept != [(decision_id, event_type) for event_type, _ in events]:
            raise Unavailable(f"{path}: the answer is not the signed events that were sent")
        return signed


class AuditTrail(Protocol):
    async def record(self, tenant_id: str, draft: dict[str, Any], *, key: str) -> None:
        """Append one record to the tenant's audit trail. Raises ``Unavailable`` when the
        trail cannot be reached and ``Refused`` when it will not take the record."""
        ...


class HttpAuditTrail(ServiceClient):
    """Control service: ``POST /internal/v1/audit/events`` with the risk service's token."""

    async def record(self, tenant_id: str, draft: dict[str, Any], *, key: str) -> None:
        path = "/internal/v1/audit/events"
        try:
            token = await self._tokens.token_for(tenant_id)
            response = await self._http.post(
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
