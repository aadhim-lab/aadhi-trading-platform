"""Price history for backtests, read from the data service over its API.

The research service owns no prices. It asks the data service with the caller's own token,
so a backtest can only ever read instruments that caller is entitled to see. When the data
service is not configured or does not answer, a backtest fails; it never runs on made-up
prices.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

__all__ = ["HttpMarketData", "MarketData", "UnavailableMarketData"]

_PAGE: Final = 500
_MAX_PAGES: Final = 600
_NAME: Final = "The market data service"


class MarketData(Protocol):
    async def instrument(self, token: str, instrument_id: str) -> models.Instrument: ...

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        """Candles with ``start <= candle.start < end``, oldest first."""
        ...


class UnavailableMarketData:
    """Used when no data service address is configured. Every call fails closed."""

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        raise ApiError.dependency_unavailable(_NAME)

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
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

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        params: dict[str, Any] = {
            "instrument_id": instrument_id, "interval": interval.value,
            "from": start.isoformat(), "to": end.isoformat(), "limit": _PAGE,
        }  # fmt: skip
        found: list[models.Candle] = []
        source: models.DataSource | None = None
        for _ in range(_MAX_PAGES):
            page = models.CandlePage.model_validate(
                await self._get(token, "/v1/markets/candles", params)
            )
            source = page.data_source
            found.extend(page.items)
            if not page.next_cursor:
                assert source is not None
                return source, found
            params["cursor"] = page.next_cursor
        raise ApiError.validation("The period holds too many candles. Use a larger candle size.")
