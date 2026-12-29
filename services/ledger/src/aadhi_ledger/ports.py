"""What the ledger asks other services: an instrument's terms and prices, and past charges.

The ledger owns none of them. It asks with the token of whoever is calling it, so it can see
nothing the caller could not see directly, and it needs no credentials of its own.

A price that the data service does not serve is absent, with the reason. The data service
serves no price for a real exchange symbol without a data licence (ADR 0015), so a position
from an imported tradebook has a cost but no market value until a licensed feed exists. The
ledger never fills that gap with a number of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.money import Rounding, divide
from aadhi_sdk.sharing import RESTRICTED_DATA_SOURCES, restricted_source

__all__ = [
    "Charges",
    "CostAnalysisCharges",
    "DataServiceMarket",
    "InstrumentTerms",
    "Market",
    "Price",
]

_QUOTE_BATCH = 100
_CHARGE_PAGE = 500
_CHARGE_PAGES = 200
_SETTLEMENT_SPAN = timedelta(days=365)  # the data service answers at most 400 days


@dataclass(frozen=True, slots=True)
class InstrumentTerms:
    instrument_id: str
    currency: str
    multiplier: Decimal
    asset_class: str
    venue: str
    symbol: str
    calendar: str | None = None
    price_source: str | None = None
    """Code of the provider whose terms forbid passing on this instrument's prices, or
    anything worked out from them (``aadhi_sdk.sharing``). None when there is none."""
    expiry: datetime | None = None
    """When a future or option ends. None for anything else."""
    settles: bool = False
    """True when the data service states settlement prices for it: a listed contract."""

    @property
    def margined(self) -> bool:
        """A future is not paid for in full: only the differences in its price move money."""
        return self.asset_class == "FUTURE"


@dataclass(frozen=True, slots=True)
class Price:
    """A usable price, or the reason there is none."""

    instrument_id: str
    price: Decimal | None
    currency: str | None
    as_of: datetime | None
    stale: bool
    synthetic: bool
    absence: models.AbsenceReason | None
    restricted: bool = False
    """True when the quote itself says its source may not be passed on."""


class Market(Protocol):
    async def terms(
        self, instrument_ids: set[str], *, authorization: str
    ) -> dict[str, InstrumentTerms]:
        """Terms of the instruments that exist. Unknown instruments are left out. Raises
        ``DEPENDENCY_UNAVAILABLE`` when the instrument list cannot be reached."""

    async def prices(self, instrument_ids: set[str], *, authorization: str) -> dict[str, Price]:
        """A ``Price`` for every instrument asked for. Never raises: when prices cannot be
        fetched, each one is absent with ``NOT_YET_AVAILABLE``."""

    async def settlement_prices(
        self, instrument_id: str, first: date, last: date, *, authorization: str
    ) -> list[models.SettlementPrice] | None:
        """What the contract was settled at on each completed session from ``first`` to
        ``last``, oldest first. Never raises: None when they cannot be fetched now."""


def _absent(instrument_id: str, reason: models.AbsenceReason) -> Price:
    return Price(instrument_id, None, None, None, False, False, reason)


def price_of(quote: models.Quote) -> Price:
    """The price a quote supports: the last trade, else the middle of bid and ask."""
    value: Decimal | None = None
    if quote.last is not None:
        value = quote.last
    elif quote.bid is not None and quote.ask is not None:
        value = divide(quote.bid + quote.ask, 2, 12, Rounding.HALF_EVEN).normalize()
    synthetic = quote.data_source is models.DataSource.SYNTHETIC
    if value is None or value <= 0 or quote.currency is None:
        licensed_only = quote.data_source in (
            models.DataSource.USER_HISTORY,
            models.DataSource.LICENSED,
        )
        reason = (
            models.AbsenceReason.NOT_LICENSED
            if licensed_only
            else models.AbsenceReason.NOT_YET_AVAILABLE
        )
        return _absent(quote.instrument_id, reason)
    return Price(
        quote.instrument_id, value, quote.currency, quote.as_of, quote.stale, synthetic, None,
        restricted=quote.data_source.value in RESTRICTED_DATA_SOURCES,
    )  # fmt: skip


class DataServiceMarket:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        # Terms of a listed instrument never change and are the same for everyone. A record
        # registered from one tenant's own history (ADR 0016) is that tenant's alone, so it
        # is asked for each time and never answered from here.
        self._terms: dict[str, InstrumentTerms] = {}

    async def terms(
        self, instrument_ids: set[str], *, authorization: str
    ) -> dict[str, InstrumentTerms]:
        found: dict[str, InstrumentTerms] = {}
        for instrument_id in sorted(instrument_ids):
            cached = self._terms.get(instrument_id)
            if cached is not None:
                found[instrument_id] = cached
                continue
            try:
                response = await self._client.get(
                    f"/v1/markets/instruments/{instrument_id}",
                    headers={"Authorization": authorization},
                )
            except httpx.HTTPError:
                raise ApiError.dependency_unavailable("The instrument list") from None
            if response.status_code == 404:
                continue
            if response.status_code in (401, 403):
                raise ApiError.unauthenticated()
            if response.status_code != 200:
                raise ApiError.dependency_unavailable("The instrument list")
            instrument = models.Instrument.model_validate(response.json())
            terms = InstrumentTerms(
                instrument_id=instrument.instrument_id,
                currency=instrument.quote_currency,
                multiplier=instrument.contract_multiplier
                if instrument.contract_multiplier is not None
                else Decimal(1),
                asset_class=instrument.asset_class.value,
                venue=instrument.venue,
                symbol=instrument.symbol,
                calendar=instrument.calendar,
                price_source=restricted_source(instrument.data_source.value, instrument.venue),
                expiry=instrument.expiry,
                settles=instrument.underlying_instrument_id is not None,
            )
            if not instrument.provisional:
                self._terms[instrument_id] = terms
            found[instrument_id] = terms
        return found

    async def prices(self, instrument_ids: set[str], *, authorization: str) -> dict[str, Price]:
        wanted = sorted(instrument_ids)
        result = {i: _absent(i, models.AbsenceReason.NOT_YET_AVAILABLE) for i in wanted}
        batches = [wanted[n : n + _QUOTE_BATCH] for n in range(0, len(wanted), _QUOTE_BATCH)]
        while batches:
            batch = batches.pop()
            try:
                response = await self._client.get(
                    "/v1/markets/quotes",
                    params={"instrument_ids": ",".join(batch)},
                    headers={"Authorization": authorization},
                )
                if response.status_code == 404 and len(batch) > 1:
                    # One instrument the caller may not see fails the whole request:
                    # ask for each on its own so the others still get a price.
                    batches.extend([instrument_id] for instrument_id in batch)
                    continue
                if response.status_code != 200:
                    continue
                quotes = models.QuoteList.model_validate(response.json()).items
            except (httpx.HTTPError, ValueError):
                continue
            for quote in quotes:
                if quote.instrument_id in result:
                    result[quote.instrument_id] = price_of(quote)
        return result

    async def settlement_prices(
        self, instrument_id: str, first: date, last: date, *, authorization: str
    ) -> list[models.SettlementPrice] | None:
        found: list[models.SettlementPrice] = []
        start = first
        while start <= last:
            end = min(last, start + _SETTLEMENT_SPAN)
            try:
                response = await self._client.get(
                    f"/v1/markets/instruments/{instrument_id}/settlement-prices",
                    params={"from": start.isoformat(), "to": end.isoformat()},
                    headers={"Authorization": authorization},
                )
                if response.status_code != 200:
                    return None
                found += models.SettlementPriceList.model_validate(response.json()).items
            except (httpx.HTTPError, ValueError):
                return None
            start = end + timedelta(days=1)
        return found


class Charges(Protocol):
    async def of_account(
        self, account_id: str, *, authorization: str
    ) -> list[models.TcaReport] | None:
        """The current cost analysis of every order of the account. Never raises: None when
        they cannot all be fetched now, because a part of them would look like the whole."""


class CostAnalysisCharges:
    """The charges of past orders as the cost analysis service has them."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def of_account(
        self, account_id: str, *, authorization: str
    ) -> list[models.TcaReport] | None:
        found: list[models.TcaReport] = []
        cursor: str | None = None
        for _ in range(_CHARGE_PAGES):
            params: dict[str, str | int] = {"account_id": account_id, "limit": _CHARGE_PAGE}
            try:
                response = await self._client.get(
                    "/v1/tca/orders",
                    params=params | ({"cursor": cursor} if cursor else {}),
                    headers={"Authorization": authorization},
                )
                if response.status_code != 200:
                    return None
                page = models.TcaReportPage.model_validate(response.json())
            except (httpx.HTTPError, ValueError):
                return None
            found += page.items
            cursor = page.next_cursor
            if not cursor:
                return found
        return None
