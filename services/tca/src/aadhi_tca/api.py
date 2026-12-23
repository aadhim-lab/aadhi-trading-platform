"""HTTP routes of cost analysis. Shapes come from ``packages/contracts/openapi/tca.yaml``."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime

from aadhi_tca.service import TcaService

__all__ = ["build_router"]

Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=500)]
Moment = Annotated[AwareDatetime | None, Query()]
From = Annotated[AwareDatetime | None, Query(alias="from")]


def build_router(service: TcaService) -> APIRouter:
    router = APIRouter(tags=["tca"])

    @router.get("/v1/tca/orders", response_model=models.TcaReportPage, operation_id="listOrderTca")
    async def list_order_tca(
        principal: CurrentPrincipal,
        account_id: Annotated[IdStr, Query()],
        start: From = None,
        to: Moment = None,
        cursor: Cursor = None,
        limit: Limit = 50,
    ) -> models.TcaReportPage:
        return await service.list_tca(
            principal, account_id, start=start, end=to, cursor=cursor, limit=limit
        )

    @router.get("/v1/tca/summary", response_model=models.TcaSummary, operation_id="getTcaSummary")
    async def get_tca_summary(
        principal: CurrentPrincipal,
        account_id: Annotated[IdStr, Query()],
        start: From = None,
        to: Moment = None,
    ) -> models.TcaSummary:
        return await service.summary(principal, account_id, start=start, end=to)

    @router.get(
        "/v1/tca/orders/{order_id}", response_model=models.TcaReport, operation_id="getOrderTca"
    )
    async def get_order_tca(principal: CurrentPrincipal, order_id: IdStr) -> models.TcaReport:
        return await service.order_tca(principal, order_id)

    @router.post(
        "/internal/v1/tca/events",
        response_model=models.TcaEventResult,
        operation_id="applyTcaEvents",
    )
    async def apply_tca_events(
        request: Request, principal: CurrentPrincipal, body: models.TcaEventBatch
    ) -> models.TcaEventResult:
        # Idempotent by event ID, so a repeated delivery needs no stored response.
        return await service.apply_events(
            principal, body, authorization=request.headers.get("authorization", "")
        )

    return router
