"""HTTP routes of the data service. Shapes come from ``packages/contracts/openapi/data.yaml``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Query
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from aadhi_data.market import MarketService

__all__ = ["build_router"]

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
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> models.InstrumentPage:
        return await service.list_instruments(
            principal, q=q, asset_class=asset_class, venue=venue, cursor=cursor, limit=limit
        )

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

    @router.get("/quotes", response_model=models.QuoteList, operation_id="getQuotes")
    async def get_quotes(
        principal: CurrentPrincipal,
        instrument_ids: Annotated[str, Query(max_length=4000)],
    ) -> models.QuoteList:
        try:
            ids = _IDS.validate_python([part for part in instrument_ids.split(",") if part])
        except ValidationError:
            raise ApiError.validation(
                "instrument_ids must be a comma-separated list of IDs."
            ) from None
        return await service.get_quotes(principal, ids)

    @router.get("/candles", response_model=models.CandlePage, operation_id="getCandles")
    async def get_candles(
        principal: CurrentPrincipal,
        instrument_id: IdStr,
        interval: models.CandleInterval,
        start: Annotated[AwareDatetime, Query(alias="from")],
        end: Annotated[AwareDatetime, Query(alias="to")],
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> models.CandlePage:
        return await service.get_candles(
            principal, instrument_id=instrument_id, interval=interval,
            start=_utc(start), end=_utc(end), cursor=cursor, limit=limit,
        )  # fmt: skip

    return router


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC)
