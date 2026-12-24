"""What cost analysis asks the data service: an instrument's terms and benchmark prices.

It asks with the token of whoever is calling, so it sees nothing the caller could not.

A benchmark is the last traded price at a moment: the close of the last complete
one-minute candle before it. Where the data service serves no candles (a real exchange
symbol without a licence, ADR 0015), there is no benchmark and the analysis says so. A
benchmark is never estimated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.sharing import restricted_source

__all__ = ["DataServiceMarket", "InstrumentTerms", "Market"]


@dataclass(frozen=True, slots=True)
class InstrumentTerms:
    instrument_id: str
    currency: str
    multiplier: Decimal
    asset_class: str
    venue: str
    symbol: str
    price_source: str | None = None
    """Code of the provider whose terms forbid passing on this instrument's prices, or
    anything worked out from them (``aadhi_sdk.sharing``). None when there is none."""


class Market(Protocol):
    async def terms(
        self, instrument_ids: set[str], *, authorization: str
    ) -> dict[str, InstrumentTerms]:
        """Terms of the instruments that exist. Raises ``DEPENDENCY_UNAVAILABLE`` when the
        instrument list cannot be reached."""

    async def last_price_before(
        self, instrument_id: str, moment: datetime, *, authorization: str
    ) -> Decimal | None:
        """The last traded price before ``moment``, or None. Never raises."""


def _stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class DataServiceMarket:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        # Only listed instruments are remembered: a record registered from one tenant's own
        # history (ADR 0016) is that tenant's alone and is asked for each time.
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
            multiplier = instrument.contract_multiplier
            terms = InstrumentTerms(
                instrument_id=instrument.instrument_id,
                currency=instrument.quote_currency,
                multiplier=multiplier if multiplier is not None else Decimal(1),
                asset_class=instrument.asset_class.value,
                venue=instrument.venue,
                symbol=instrument.symbol,
                price_source=restricted_source(instrument.data_source.value, instrument.venue),
            )
            if not instrument.provisional:
                self._terms[instrument_id] = terms
            found[instrument_id] = terms
        return found

    async def last_price_before(
        self, instrument_id: str, moment: datetime, *, authorization: str
    ) -> Decimal | None:
        start = moment.replace(second=0, microsecond=0)
        try:
            response = await self._client.get(
                "/v1/markets/candles",
                params={
                    "instrument_id": instrument_id,
                    "interval": "1m",
                    "from": _stamp(start - timedelta(minutes=30)),
                    "to": _stamp(start),
                    "limit": 60,
                },
                headers={"Authorization": authorization},
            )
            if response.status_code != 200:
                return None
            candles = models.CandlePage.model_validate(response.json()).items
        except (httpx.HTTPError, ValueError):
            return None
        complete = [c for c in candles if c.start + timedelta(minutes=1) <= moment]
        if not complete:
            return None
        price: Decimal = max(complete, key=lambda c: c.start).close
        return price if price > 0 else None
