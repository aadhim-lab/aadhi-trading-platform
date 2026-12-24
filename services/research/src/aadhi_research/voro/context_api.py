"""``GET /v1/market-context``: regimes, indicators, correlations and events.

Prices and events are read with the caller's own token, so the market data service applies
the caller's own entitlements. The maths is in ``context.py``.

Prices are needed: without them the request fails. Events are shown beside the figures, so
an event feed that does not answer is reported as unavailable and the figures still come.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import is_valid_id
from fastapi import APIRouter, Query, Request

from aadhi_research.backtest.data import MarketData
from aadhi_research.voro import context

__all__ = ["MAX_INSTRUMENTS", "EventFeed", "HttpEventFeed", "MarketContextService", "build_router"]

MAX_INSTRUMENTS = 8
_DEFAULT_BARS = 120
_HEADLINES: Final = 10
_AHEAD: Final = timedelta(days=7)
"""Corporate actions due this soon after the window are shown too, marked as outside it."""


class EventFeed(Protocol):
    """Corporate actions and headlines of one instrument, as the data service serves them."""

    async def corporate_actions(
        self, token: str, instrument_id: str, start: date, end: date
    ) -> list[models.CorporateAction]: ...

    async def news(self, token: str, instrument_id: str) -> models.NewsList: ...


class HttpEventFeed:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def _get(self, token: str, path: str, params: dict[str, Any]) -> Any:
        async with httpx.AsyncClient(
            base_url=self._base_url, transport=self._transport, timeout=5.0
        ) as client:
            response = await client.get(
                path, params=params, headers={"Authorization": f"Bearer {token}"}
            )
        response.raise_for_status()
        return response.json()

    async def corporate_actions(
        self, token: str, instrument_id: str, start: date, end: date
    ) -> list[models.CorporateAction]:
        body = await self._get(
            token,
            "/v1/markets/corporate-actions",
            {"instrument_id": instrument_id, "from": start.isoformat(), "to": end.isoformat()},
        )
        return models.CorporateActionList.model_validate(body).items

    async def news(self, token: str, instrument_id: str) -> models.NewsList:
        body = await self._get(
            token, "/v1/markets/news", {"instrument_id": instrument_id, "limit": _HEADLINES}
        )
        return models.NewsList.model_validate(body)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MarketContextService:
    def __init__(
        self,
        market: MarketData,
        *,
        events: EventFeed | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._market = market
        self._events = events
        self._clock = clock

    async def _found(
        self, token: str, series: context.Series, now: datetime
    ) -> tuple[list[models.CorporateAction] | None, models.NewsList | None]:
        """What the event feeds gave for one instrument. None for a feed that did not answer
        or answered with something unreadable: it is then reported as unavailable."""
        if self._events is None:
            return None, None
        actions: list[models.CorporateAction] | None = None
        news: models.NewsList | None = None
        first = series.bars[0][0].date() if series.bars else now.date()
        try:
            actions = await self._events.corporate_actions(
                token, series.instrument_id, first, (now + _AHEAD).date()
            )
        except (httpx.HTTPError, ValueError, ApiError):
            actions = None
        try:
            news = await self._events.news(token, series.instrument_id)
        except (httpx.HTTPError, ValueError, ApiError):
            news = None
        return actions, news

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
        found = [await self._found(token, one, now) for one in series]
        return models.MarketContext.model_validate(
            context.describe(series, interval.value, now, found)
        )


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
