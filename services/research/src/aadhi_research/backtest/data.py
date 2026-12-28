"""Price history for backtests, read from the data service over its API.

The research service owns no prices. It asks the data service with the caller's own token,
so a backtest can only ever read instruments that caller is entitled to see. When the data
service is not configured or does not answer, a backtest fails; it never runs on made-up
prices.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

__all__ = ["ContractData", "History", "HttpMarketData", "MarketData", "UnavailableMarketData"]

_PAGE: Final = 500
_MAX_PAGES: Final = 600
_NAME: Final = "The market data service"


@dataclass(frozen=True, slots=True)
class History:
    """Candles restated in today's shares, and the splits and bonus issues that were applied."""

    source: models.DataSource
    candles: list[models.Candle]
    corporate_action_ids: tuple[str, ...]
    adjustment_hash: str


class MarketData(Protocol):
    async def instrument(self, token: str, instrument_id: str) -> models.Instrument: ...

    async def adjusted_history(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> History:  # fmt: skip
        """Like ``candles``, with every candle before a split or bonus issue restated in
        today's shares. A test of a strategy reads this, so that a split is not a crash."""
        ...

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        """Candles with ``start <= candle.start < end``, oldest first."""
        ...

    async def contracts(
        self, token: str, underlying_id: str, asset_class: models.AssetClass
    ) -> ContractData | None:
        """What was ever listed on ``underlying_id``. None when nothing on it is priced."""
        ...


@dataclass(frozen=True, slots=True)
class ContractData:
    """The futures or options ever listed on an instrument, and the formula's fixed volatility."""

    listed: list[models.Instrument]
    volatility: Decimal


class UnavailableMarketData:
    """Used when no data service address is configured. Every call fails closed."""

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        raise ApiError.dependency_unavailable(_NAME)

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        raise ApiError.dependency_unavailable(_NAME)

    async def adjusted_history(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> History:  # fmt: skip
        raise ApiError.dependency_unavailable(_NAME)

    async def contracts(
        self, token: str, underlying_id: str, asset_class: models.AssetClass
    ) -> ContractData | None:
        raise ApiError.dependency_unavailable(_NAME)


class HttpMarketData:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def _get(self, token: str, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, timeout=10.0
            ) as client:
                response = await client.get(
                    path, params=params, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable(_NAME) from None
        if response.status_code == 404:
            raise ApiError.not_found("Instrument")
        if response.status_code in (401, 403):
            raise ApiError.forbidden("You do not have access to this market data.")
        if response.status_code != 200:
            raise ApiError.dependency_unavailable(_NAME)
        try:
            return response.json()
        except ValueError:
            raise ApiError.dependency_unavailable(_NAME) from None

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        body = await self._get(token, f"/v1/markets/instruments/{instrument_id}")
        return models.Instrument.model_validate(body)

    async def contracts(
        self, token: str, underlying_id: str, asset_class: models.AssetClass
    ) -> ContractData | None:
        chain = models.OptionChain.model_validate(
            await self._get(token, f"/v1/markets/instruments/{underlying_id}/option-chain")
        )
        if chain.volatility is None:
            return None
        listed: list[models.Instrument] = []
        for status in ("ACTIVE", "SUSPENDED", "DELISTED"):
            params: dict[str, Any] = {
                "underlying_instrument_id": underlying_id, "asset_class": asset_class.value,
                "status": status, "limit": _PAGE,
            }  # fmt: skip
            for _ in range(_MAX_PAGES):
                page = models.InstrumentPage.model_validate(
                    await self._get(token, "/v1/markets/instruments", params)
                )
                listed.extend(page.items)
                if not page.next_cursor:
                    break
                params["cursor"] = page.next_cursor
            else:
                raise ApiError.dependency_unavailable(_NAME)
        return ContractData(listed, chain.volatility)

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        source, found, _ = await self._pages(token, instrument_id, interval, start, end, adjusted=False)  # fmt: skip
        return source, found

    async def adjusted_history(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> History:  # fmt: skip
        source, found, basis = await self._pages(token, instrument_id, interval, start, end, adjusted=True)  # fmt: skip
        assert basis is not None
        return History(source, found, tuple(basis.corporate_action_ids), basis.hash)

    async def _pages(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime, *, adjusted: bool,
    ) -> tuple[models.DataSource, list[models.Candle], models.PriceAdjustment | None]:  # fmt: skip
        params: dict[str, Any] = {
            "instrument_id": instrument_id, "interval": interval.value,
            "from": start.isoformat(), "to": end.isoformat(), "limit": _PAGE,
        }  # fmt: skip
        if adjusted:
            params["adjustment"] = "SPLITS"
        found: list[models.Candle] = []
        basis: models.PriceAdjustment | None = None
        for _ in range(_MAX_PAGES):
            page = models.CandlePage.model_validate(
                await self._get(token, "/v1/markets/candles", params)
            )
            if adjusted:
                # Asked for adjusted prices and not clearly given them: never run on a guess.
                if page.adjustment is None or page.adjustment.value != "SPLITS" or page.adjusted_as_of is None:  # fmt: skip
                    raise ApiError.dependency_unavailable(_NAME)
                if basis is not None and page.adjusted_as_of.hash != basis.hash:
                    # A corporate action was recorded between two pages: the pages disagree.
                    raise ApiError.dependency_unavailable(_NAME)
                basis = page.adjusted_as_of
            found.extend(page.items)
            if not page.next_cursor:
                return page.data_source, found, basis
            params["cursor"] = page.next_cursor
        raise ApiError.validation("The period holds too many candles. Use a larger candle size.")
