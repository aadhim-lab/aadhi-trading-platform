"""HTTP routes of the data service. Shapes come from ``packages/contracts/openapi/data.yaml``."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.idempotency import key_of
from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from aadhi_data.corporate_actions import CorporateActions
from aadhi_data.gap_watch import GapWatch
from aadhi_data.market import MarketService
from aadhi_data.news import NewsService
from aadhi_data.personal import PersonalService

__all__ = [
    "build_actions_router",
    "build_gap_watch_router",
    "build_news_router",
    "build_personal_router",
    "build_router",
]

_IDS = TypeAdapter(list[IdStr])


def build_router(service: MarketService) -> APIRouter:
    router = APIRouter(prefix="/v1/markets", tags=["markets"])

    @router.get("/connectors", response_model=models.ConnectorList, operation_id="listConnectors")
    async def list_connectors(principal: CurrentPrincipal) -> models.ConnectorList:
        return service.list_connectors(principal)

    @router.get(
        "/instruments", response_model=models.InstrumentPage, operation_id="listInstruments"
    )
    async def list_instruments(
        principal: CurrentPrincipal,
        q: Annotated[str | None, Query(max_length=64)] = None,
        asset_class: models.AssetClass | None = None,
        venue: Annotated[str | None, Query(max_length=32)] = None,
        underlying_instrument_id: IdStr | None = None,
        status: Literal["ACTIVE", "SUSPENDED", "DELISTED"] | None = None,
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> models.InstrumentPage:
        return await service.list_instruments(
            principal, q=q, asset_class=asset_class, venue=venue,
            underlying_instrument_id=underlying_instrument_id, status=status,
            cursor=cursor, limit=limit,
        )  # fmt: skip

    @router.post(
        "/instruments",
        response_model=models.InstrumentRegistrationResult,
        operation_id="registerInstruments",
    )
    async def register_instruments(
        principal: CurrentPrincipal, body: models.InstrumentRegistrationRequest
    ) -> models.InstrumentRegistrationResult:
        return await service.register_instruments(principal, body)

    @router.get(
        "/instruments/{instrument_id}",
        response_model=models.Instrument,
        operation_id="getInstrument",
    )
    async def get_instrument(
        principal: CurrentPrincipal, instrument_id: IdStr
    ) -> models.Instrument:
        return await service.get_instrument(principal, instrument_id)

    @router.get(
        "/instruments/{instrument_id}/settlement-prices",
        response_model=models.SettlementPriceList,
        operation_id="listSettlementPrices",
    )
    async def list_settlement_prices(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        first: Annotated[date, Query(alias="from")],
        last: Annotated[date, Query(alias="to")],
    ) -> models.SettlementPriceList:
        return await service.list_settlement_prices(
            principal, instrument_id=instrument_id, first=first, last=last
        )

    @router.get(
        "/settlement-prices/final",
        response_model=models.FinalSettlementList,
        operation_id="listFinalSettlements",
    )
    async def list_final_settlements(
        principal: CurrentPrincipal,
        instrument_ids: Annotated[str, Query(max_length=4000)],
    ) -> models.FinalSettlementList:
        try:
            ids = _IDS.validate_python([part for part in instrument_ids.split(",") if part])
        except ValidationError:
            raise ApiError.validation(
                "instrument_ids must be a comma-separated list of IDs."
            ) from None
        return await service.list_final_settlements(principal, ids)

    @router.get(
        "/instruments/{instrument_id}/option-chain",
        response_model=models.OptionChain,
        operation_id="getOptionChain",
    )
    async def get_option_chain(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        expiry: Annotated[date | None, Query()] = None,
    ) -> models.OptionChain:
        return await service.option_chain(principal, instrument_id=instrument_id, expiry=expiry)

    @router.get(
        "/instruments/{instrument_id}/payoff",
        response_model=models.ContractPayoff,
        operation_id="getContractPayoff",
    )
    async def get_contract_payoff(
        principal: CurrentPrincipal, instrument_id: IdStr
    ) -> models.ContractPayoff:
        return await service.contract_payoff(principal, instrument_id=instrument_id)

    @router.get("/quotes", response_model=models.QuoteList, operation_id="getQuotes")
    async def get_quotes(
        principal: CurrentPrincipal,
        instrument_ids: Annotated[str, Query(max_length=4000)],
        screen_lag_ms: Annotated[int | None, Query(ge=0, le=600_000)] = None,
    ) -> models.QuoteList:
        try:
            ids = _IDS.validate_python([part for part in instrument_ids.split(",") if part])
        except ValidationError:
            raise ApiError.validation(
                "instrument_ids must be a comma-separated list of IDs."
            ) from None
        return await service.get_quotes(principal, ids, screen_lag_ms=screen_lag_ms)

    @router.get(
        "/candles/compare",
        response_model=models.CandleSeriesSet,
        operation_id="getCandleSeries",
    )
    async def get_candle_series(
        principal: CurrentPrincipal,
        instrument_ids: Annotated[str, Query(max_length=400)],
        interval: models.CandleInterval,
        start: Annotated[AwareDatetime, Query(alias="from")],
        end: Annotated[AwareDatetime, Query(alias="to")],
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        adjustment: models.PriceAdjustmentMode = models.PriceAdjustmentMode.NONE,
    ) -> models.CandleSeriesSet:
        try:
            ids = _IDS.validate_python([part for part in instrument_ids.split(",") if part])
        except ValidationError:
            raise ApiError.validation(
                "instrument_ids must be a comma-separated list of IDs."
            ) from None
        return await service.get_candle_series(
            principal, instrument_ids=ids, interval=interval,
            start=_utc(start), end=_utc(end), limit=limit, adjustment=adjustment.value,
        )  # fmt: skip

    @router.get("/candles", response_model=models.CandlePage, operation_id="getCandles")
    async def get_candles(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        interval: models.CandleInterval,
        start: Annotated[AwareDatetime, Query(alias="from")],
        end: Annotated[AwareDatetime, Query(alias="to")],
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        adjustment: models.PriceAdjustmentMode = models.PriceAdjustmentMode.NONE,
    ) -> models.CandlePage:
        return await service.get_candles(
            principal, instrument_id=instrument_id, interval=interval,
            start=_utc(start), end=_utc(end), cursor=cursor, limit=limit,
            adjustment=adjustment.value,
        )  # fmt: skip

    return router


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC)


def _etag(watchlist: models.Watchlist) -> str:
    return f'"{watchlist.version}"'


def build_personal_router(service: PersonalService) -> APIRouter:
    """Watchlists and price alerts. The owner is always the verified caller."""
    router = APIRouter(prefix="/v1/markets", tags=["markets"])

    @router.get("/watchlists", response_model=models.WatchlistList, operation_id="listWatchlists")
    async def list_watchlists(principal: CurrentPrincipal) -> models.WatchlistList:
        return await service.list_watchlists(principal)

    @router.post(
        "/watchlists",
        response_model=models.Watchlist,
        status_code=201,
        operation_id="createWatchlist",
    )
    async def create_watchlist(
        principal: CurrentPrincipal,
        body: models.WatchlistInput,
        request: Request,
        response: Response,
    ) -> models.Watchlist:
        created = await service.create_watchlist(principal, body, key_of(request))
        response.headers["ETag"] = _etag(created)
        return created

    @router.get(
        "/watchlists/{watchlist_id}",
        response_model=models.Watchlist,
        operation_id="getWatchlist",
    )
    async def get_watchlist(
        principal: CurrentPrincipal, watchlist_id: IdStr, response: Response
    ) -> models.Watchlist:
        found = await service.get_watchlist(principal, watchlist_id)
        response.headers["ETag"] = _etag(found)
        return found

    @router.put(
        "/watchlists/{watchlist_id}",
        response_model=models.Watchlist,
        operation_id="replaceWatchlist",
    )
    async def replace_watchlist(
        principal: CurrentPrincipal,
        watchlist_id: IdStr,
        body: models.WatchlistInput,
        response: Response,
        if_match: Annotated[str, Header(max_length=128)],
    ) -> models.Watchlist:
        changed = await service.replace_watchlist(principal, watchlist_id, body, if_match)
        response.headers["ETag"] = _etag(changed)
        return changed

    @router.delete("/watchlists/{watchlist_id}", status_code=204, operation_id="deleteWatchlist")
    async def delete_watchlist(principal: CurrentPrincipal, watchlist_id: IdStr) -> Response:
        await service.delete_watchlist(principal, watchlist_id)
        return Response(status_code=204)

    @router.get(
        "/price-alerts", response_model=models.PriceAlertPage, operation_id="listPriceAlerts"
    )
    async def list_alerts(
        principal: CurrentPrincipal,
        status: models.PriceAlertStatus | None = None,
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> models.PriceAlertPage:
        return await service.list_alerts(principal, status=status, cursor=cursor, limit=limit)

    @router.post(
        "/price-alerts",
        response_model=models.PriceAlert,
        status_code=201,
        operation_id="createPriceAlert",
    )
    async def create_alert(
        principal: CurrentPrincipal, body: models.PriceAlertInput, request: Request
    ) -> models.PriceAlert:
        return await service.create_alert(principal, body, key_of(request))

    @router.get(
        "/price-alerts/{price_alert_id}",
        response_model=models.PriceAlert,
        operation_id="getPriceAlert",
    )
    async def get_alert(principal: CurrentPrincipal, price_alert_id: IdStr) -> models.PriceAlert:
        return await service.get_alert(principal, price_alert_id)

    @router.delete(
        "/price-alerts/{price_alert_id}", status_code=204, operation_id="deletePriceAlert"
    )
    async def delete_alert(principal: CurrentPrincipal, price_alert_id: IdStr) -> Response:
        await service.delete_alert(principal, price_alert_id)
        return Response(status_code=204)

    @router.post(
        "/price-alerts/{price_alert_id}/rearm",
        response_model=models.PriceAlert,
        operation_id="rearmPriceAlert",
    )
    async def rearm_alert(
        principal: CurrentPrincipal,
        price_alert_id: IdStr,
        body: models.PriceAlertRearm | None = None,
    ) -> models.PriceAlert:
        return await service.rearm_alert(principal, price_alert_id, body)

    return router


def build_actions_router(service: CorporateActions) -> APIRouter:
    router = APIRouter(prefix="/v1/markets/corporate-actions", tags=["markets"])

    @router.get("", response_model=models.CorporateActionList, operation_id="listCorporateActions")
    async def list_actions(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        start: Annotated[date | None, Query(alias="from")] = None,
        end: Annotated[date | None, Query(alias="to")] = None,
    ) -> models.CorporateActionList:
        return await service.list(principal, instrument_id=instrument_id, start=start, end=end)

    @router.post(
        "",
        response_model=models.CorporateAction,
        status_code=201,
        operation_id="recordCorporateAction",
    )
    async def record_action(
        principal: CurrentPrincipal, body: models.CorporateActionInput, request: Request
    ) -> models.CorporateAction:
        return await service.record(principal, body, key_of(request))

    @router.delete("/{corporate_action_id}", status_code=204, operation_id="removeCorporateAction")
    async def remove_action(principal: CurrentPrincipal, corporate_action_id: IdStr) -> Response:
        await service.remove(principal, corporate_action_id)
        return Response(status_code=204)

    return router


def build_news_router(service: NewsService) -> APIRouter:
    router = APIRouter(prefix="/v1/markets", tags=["markets"])

    @router.get("/news", response_model=models.NewsList, operation_id="listNews")
    async def list_news(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ) -> models.NewsList:
        return await service.list(principal, instrument_id=instrument_id, limit=limit)

    return router


def build_gap_watch_router(watch: GapWatch) -> APIRouter:
    router = APIRouter(prefix="/v1/markets", tags=["markets"])

    @router.get(
        "/price-gap-watch", response_model=models.PriceGapWatch, operation_id="getPriceGapWatch"
    )
    async def get_price_gap_watch(principal: CurrentPrincipal) -> models.PriceGapWatch:
        return await watch.show(principal)

    return router
