"""HTTP routes of the ledger. Shapes come from ``packages/contracts/openapi/ledger.yaml``."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Header, Query, Request, Response

from aadhi_ledger.service import LedgerService

__all__ = ["build_router"]

Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=500)]


def _authorization(request: Request) -> str:
    return request.headers.get("authorization", "")


def build_router(service: LedgerService) -> APIRouter:
    router = APIRouter(tags=["ledger"])

    @router.get(
        "/v1/accounts/{account_id}/portfolio",
        response_model=models.Portfolio,
        operation_id="getPortfolio",
    )
    async def get_portfolio(
        request: Request, principal: CurrentPrincipal, account_id: IdStr
    ) -> models.Portfolio:
        return await service.portfolio(principal, account_id, authorization=_authorization(request))

    @router.get(
        "/v1/accounts/{account_id}/positions",
        response_model=models.PositionPage,
        operation_id="listPositions",
    )
    async def list_positions(
        request: Request,
        principal: CurrentPrincipal,
        account_id: IdStr,
        cursor: Cursor = None,
        limit: Limit = 50,
        include_closed: bool = False,
    ) -> models.PositionPage:
        return await service.positions(
            principal, account_id, cursor=cursor, limit=limit, include_closed=include_closed,
            authorization=_authorization(request),
        )  # fmt: skip

    @router.get(
        "/v1/accounts/{account_id}/ledger",
        response_model=models.LedgerEntryPage,
        operation_id="listLedgerEntries",
    )
    async def list_ledger_entries(
        principal: CurrentPrincipal, account_id: IdStr, cursor: Cursor = None, limit: Limit = 50
    ) -> models.LedgerEntryPage:
        return await service.entries(principal, account_id, cursor=cursor, limit=limit)

    @router.get("/v1/reports", response_model=models.ReportPage, operation_id="listReports")
    async def list_reports(
        principal: CurrentPrincipal, cursor: Cursor = None, limit: Limit = 50
    ) -> models.ReportPage:
        return await service.list_reports(principal, cursor=cursor, limit=limit)

    @router.post(
        "/v1/reports", response_model=models.Report, status_code=202, operation_id="createReport"
    )
    async def create_report(
        principal: CurrentPrincipal,
        body: models.ReportRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.Report:
        return await service.create_report(principal, body, idempotency_key=idempotency_key)

    @router.get("/v1/reports/{report_id}", response_model=models.Report, operation_id="getReport")
    async def get_report(principal: CurrentPrincipal, report_id: IdStr) -> models.Report:
        return await service.get_report(principal, report_id)

    @router.get(
        "/v1/reports/{report_id}/content", response_class=Response, operation_id="downloadReport"
    )
    async def download_report(principal: CurrentPrincipal, report_id: IdStr) -> Response:
        content, media_type, name = await service.download_report(principal, report_id)
        return Response(
            content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @router.post(
        "/internal/v1/ledger/events",
        response_model=models.LedgerEventResult,
        operation_id="applyLedgerEvents",
    )
    async def apply_ledger_events(
        request: Request, principal: CurrentPrincipal, body: models.LedgerEventBatch
    ) -> models.LedgerEventResult:
        # Idempotent by event ID, so a repeated delivery needs no stored response.
        return await service.apply_events(principal, body, authorization=_authorization(request))

    return router
