"""``GET /v1/market-context``: regimes and correlations from served candles.

Prices are read with the caller's own token, so the market data service applies the
caller's own entitlements. The maths is in ``context.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import is_valid_id
from fastapi import APIRouter, Query, Request

from aadhi_research.backtest.data import MarketData
from aadhi_research.voro import context

__all__ = ["MAX_INSTRUMENTS", "MarketContextService", "build_router"]

MAX_INSTRUMENTS = 8
_DEFAULT_BARS = 120


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MarketContextService:
    def __init__(self, market: MarketData, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._market = market
        self._clock = clock

    async def describe(
        self,
        principal: Principal,
        token: str,
        instrument_ids: list[str],
        interval: models.CandleInterval,
        bars: int,
    ) -> models.MarketContext:
        if principal.actor_type != "USER":
            raise ApiError.forbidden()
        if not 1 <= len(instrument_ids) <= MAX_INSTRUMENTS:
            raise ApiError.validation(f"Name between 1 and {MAX_INSTRUMENTS} instruments.")
        if len(set(instrument_ids)) != len(instrument_ids):
            raise ApiError.validation("Name each instrument once.")
        if not all(is_valid_id(one, "instrument") for one in instrument_ids):
            raise ApiError.validation("instrument_ids must be instrument IDs.")
        now = self._clock()
        size = context.INTERVAL[interval.value]
        # Twice the span asked for, so that nights, weekends and holidays still leave
        # enough bars. Only the latest ``bars`` closed bars are used.
        start = now - 2 * bars * size
        series = []
        for instrument_id in instrument_ids:
            source, candles = await self._market.candles(token, instrument_id, interval, start, now)
            closed = [c for c in candles if c.start + size <= now][-bars:]
            series.append(
                context.Series(
                    instrument_id=instrument_id,
                    data_source=source.value,
                    bars=tuple((c.start.astimezone(UTC), c.close) for c in closed),
                )
            )
        return models.MarketContext.model_validate(context.describe(series, interval.value, now))


def build_router(service: MarketContextService) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/v1/market-context", response_model=models.MarketContext, operation_id="getMarketContext"
    )
    async def get_market_context(
        principal: CurrentPrincipal,
        request: Request,
        instrument_ids: Annotated[str, Query(max_length=400)],
        interval: models.CandleInterval,
        bars: Annotated[int, Query(ge=31, le=500)] = _DEFAULT_BARS,
    ) -> models.MarketContext:
        # Already verified by CurrentPrincipal. Passed on so the data service applies the
        # caller's own entitlements.
        token = request.headers.get("authorization", "").partition(" ")[2].strip()
        ids = [part for part in instrument_ids.split(",") if part]
        return await service.describe(principal, token, ids, interval, bars)

    return router
