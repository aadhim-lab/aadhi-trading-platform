"""HTTP routes of the ledger. Shapes come from ``packages/contracts/openapi/ledger.yaml``."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import AwareDatetime

from aadhi_ledger.journal import JournalService, etag
from aadhi_ledger.service import LedgerService

__all__ = ["build_router"]

Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=500)]
TAG = r"^[a-z0-9][a-z0-9_-]{0,23}$"


def _authorization(request: Request) -> str:
    return request.headers.get("authorization", "")


def build_router(service: LedgerService, journal: JournalService) -> APIRouter:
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
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
        include_closed: bool = False,
    ) -> models.PositionPage:
        return await service.positions(
            principal, account_id, cursor=cursor, limit=limit, include_closed=include_closed,
            authorization=_authorization(request),
        )  # fmt: skip

    @router.get(
        "/v1/accounts/{account_id}/trade-checkup",
        response_model=models.TradeCheckup,
        operation_id="getTradeCheckup",
    )
    async def get_trade_checkup(
        request: Request,
        principal: CurrentPrincipal,
        account_id: IdStr,
        start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        to: Annotated[AwareDatetime | None, Query()] = None,
    ) -> models.TradeCheckup:
        return await service.trade_checkup(
            principal, account_id, start=start, end=to, authorization=_authorization(request)
        )

    @router.get(
        "/v1/accounts/{account_id}/ledger",
        response_model=models.LedgerEntryPage,
        operation_id="listLedgerEntries",
    )
    async def list_ledger_entries(
        principal: CurrentPrincipal, account_id: IdStr, cursor: Cursor = None, limit: Limit = 50
    ) -> models.LedgerEntryPage:
        return await service.entries(principal, account_id, cursor=cursor, limit=limit)

    @router.get(
        "/v1/accounts/{account_id}/reconciliations",
        response_model=models.OrderReconciliationPage,
        operation_id="listOrderReconciliations",
    )
    async def list_order_reconciliations(
        principal: CurrentPrincipal,
        account_id: IdStr,
        order_id: Annotated[IdStr | None, Query()] = None,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.OrderReconciliationPage:
        return await service.reconciliations(
            principal, account_id, order_id=order_id, cursor=cursor, limit=limit
        )

    @router.get(
        "/v1/accounts/{account_id}/settlements",
        response_model=models.SettlementPage,
        operation_id="listSettlements",
    )
    async def list_settlements(
        principal: CurrentPrincipal,
        account_id: IdStr,
        status: Annotated[models.SettlementStatus | None, Query()] = None,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.SettlementPage:
        return await service.settlements(
            principal, account_id, status=status.value if status else None, cursor=cursor,
            limit=limit,
        )  # fmt: skip

    @router.get(
        "/v1/accounts/{account_id}/statement-reconciliations",
        response_model=models.StatementReconciliationPage,
        operation_id="listStatementReconciliations",
    )
    async def list_statement_reconciliations(
        principal: CurrentPrincipal,
        account_id: IdStr,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.StatementReconciliationPage:
        return await service.statement_reconciliations(
            principal, account_id, cursor=cursor, limit=limit
        )

    @router.post(
        "/v1/accounts/{account_id}/statement-reconciliations",
        response_model=models.StatementReconciliation,
        status_code=201,
        operation_id="reconcileVenueStatement",
    )
    async def reconcile_venue_statement(
        principal: CurrentPrincipal,
        account_id: IdStr,
        body: models.VenueStatement,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.StatementReconciliation:
        return await service.reconcile_statement(
            principal, account_id, body, idempotency_key=idempotency_key
        )

    @router.get(
        "/v1/accounts/{account_id}/statement-reconciliations/{statement_reconciliation_id}",
        response_model=models.StatementReconciliation,
        operation_id="getStatementReconciliation",
    )
    async def get_statement_reconciliation(
        principal: CurrentPrincipal, account_id: IdStr, statement_reconciliation_id: IdStr
    ) -> models.StatementReconciliation:
        return await service.statement_reconciliation(
            principal, account_id, statement_reconciliation_id
        )

    @router.get(
        "/v1/accounts/{account_id}/external-activity",
        response_model=models.ExternalActivityPage,
        operation_id="listExternalActivity",
    )
    async def list_external_activity(
        principal: CurrentPrincipal,
        account_id: IdStr,
        status: Annotated[models.ExternalActivityStatus | None, Query()] = None,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.ExternalActivityPage:
        return await service.external_activity(
            principal, account_id, status=status.value if status else None, cursor=cursor,
            limit=limit,
        )  # fmt: skip

    @router.get(
        "/v1/accounts/{account_id}/fx-rates",
        response_model=models.FxRatePage,
        operation_id="listFxRates",
    )
    async def list_fx_rates(
        principal: CurrentPrincipal,
        account_id: IdStr,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.FxRatePage:
        return await service.fx_rates(principal, account_id, cursor=cursor, limit=limit)

    @router.post(
        "/v1/accounts/{account_id}/fx-rates",
        response_model=models.FxRate,
        status_code=201,
        operation_id="recordFxRate",
    )
    async def record_fx_rate(
        principal: CurrentPrincipal,
        account_id: IdStr,
        body: models.FxRateDraft,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.FxRate:
        return await service.record_fx_rate(
            principal, account_id, body, idempotency_key=idempotency_key
        )

    @router.get(
        "/internal/v1/accounts/{account_id}/settlement-currency",
        response_model=models.SettlementCurrency,
        operation_id="getSettlementCurrency",
    )
    async def get_settlement_currency(
        principal: CurrentPrincipal,
        account_id: IdStr,
        currency: Annotated[str, Query(pattern=r"^[A-Z0-9]{3,10}$")],
    ) -> models.SettlementCurrency:
        return await service.settlement_currency(principal, account_id, currency)

    @router.get(
        "/internal/v1/account-portfolios",
        response_model=models.PortfolioList,
        operation_id="listAccountPortfolios",
    )
    async def list_account_portfolios(
        request: Request,
        principal: CurrentPrincipal,
        account_ids: Annotated[str, Query(max_length=1000)],
    ) -> models.PortfolioList:
        return await service.portfolios(
            principal, account_ids.split(","), authorization=_authorization(request)
        )

    @router.get("/v1/reports", response_model=models.ReportPage, operation_id="listReports")
    async def list_reports(
        principal: CurrentPrincipal,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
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

    @router.get(
        "/v1/journal/notes", response_model=models.JournalNotePage, operation_id="listJournalNotes"
    )
    async def list_journal_notes(
        principal: CurrentPrincipal,
        account_id: Annotated[IdStr, Query()],
        trade_id: Annotated[IdStr | None, Query()] = None,
        order_id: Annotated[IdStr | None, Query()] = None,
        instrument_id: Annotated[IdStr | None, Query()] = None,
        tag: Annotated[str | None, Query(pattern=TAG)] = None,
        cursor: Annotated[IdStr | None, Query()] = None,
        limit: Limit = 50,
    ) -> models.JournalNotePage:
        return await journal.list_notes(
            principal, account_id, trade_id=trade_id, order_id=order_id,
            instrument_id=instrument_id, tag=tag, cursor=cursor, limit=limit,
        )  # fmt: skip

    @router.post(
        "/v1/journal/notes",
        response_model=models.JournalNote,
        status_code=201,
        operation_id="createJournalNote",
    )
    async def create_journal_note(
        response: Response,
        principal: CurrentPrincipal,
        body: models.JournalNoteDraft,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.JournalNote:
        note = await journal.create(principal, body, idempotency_key=idempotency_key)
        response.headers["ETag"] = etag(note)
        return note

    @router.get(
        "/v1/journal/notes/{note_id}",
        response_model=models.JournalNote,
        operation_id="getJournalNote",
    )
    async def get_journal_note(
        response: Response, principal: CurrentPrincipal, note_id: IdStr
    ) -> models.JournalNote:
        note = await journal.get_note(principal, note_id)
        response.headers["ETag"] = etag(note)
        return note

    @router.patch(
        "/v1/journal/notes/{note_id}",
        response_model=models.JournalNote,
        operation_id="updateJournalNote",
    )
    async def update_journal_note(
        response: Response,
        principal: CurrentPrincipal,
        note_id: IdStr,
        body: models.JournalNoteChange,
        if_match: Annotated[str, Header(max_length=128)],
    ) -> models.JournalNote:
        note = await journal.update(principal, note_id, body, if_match=if_match)
        response.headers["ETag"] = etag(note)
        return note

    @router.delete("/v1/journal/notes/{note_id}", status_code=204, operation_id="deleteJournalNote")
    async def delete_journal_note(
        principal: CurrentPrincipal,
        note_id: IdStr,
        if_match: Annotated[str, Header(max_length=128)],
    ) -> Response:
        await journal.delete(principal, note_id, if_match=if_match)
        return Response(status_code=204)

    return router
