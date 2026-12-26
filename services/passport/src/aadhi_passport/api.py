"""HTTP routes of the Passport service (``packages/contracts/openapi/passport.yaml``).

Signed events are answered exactly as they were signed and stored, so the handlers return
the stored JSON and do not pass it through a response model.
"""

from __future__ import annotations

import json
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from aadhi_passport.service import PassportService

__all__ = ["IDEMPOTENCY_EXEMPT", "build_router"]

VERIFY_PATH: Final = "/v1/passport/verify"
IDEMPOTENCY_EXEMPT: Final = frozenset({VERIFY_PATH})
_MAX_MANIFEST_BYTES: Final = 5 * 1024 * 1024


def _problem_free(model: type[Any]) -> dict[int | str, dict[str, Any]]:
    return {200: {"model": model}}


def build_router(service: PassportService) -> APIRouter:
    router = APIRouter(tags=["passport"])

    @router.post(
        "/internal/v1/passport/events",
        status_code=201,
        responses={201: {"model": models.PassportEvent}},
    )
    async def append_passport_event(
        body: models.PassportEventAppend, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        event = await service.append(principal, body, request.headers["idempotency-key"])
        return JSONResponse(event, status_code=201)

    @router.post(
        "/internal/v1/passport/event-batches",
        status_code=201,
        responses={201: {"model": models.PassportEventBatch}},
    )
    async def append_passport_event_batch(
        body: models.PassportEventBatchAppend, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        batch = await service.append_batch(principal, body, request.headers["idempotency-key"])
        return JSONResponse(batch, status_code=201)

    @router.post(
        "/internal/v1/passport/model-changes",
        status_code=201,
        responses={201: {"model": models.ModelChangeRecordEvent}},
    )
    async def append_model_change_record(
        body: models.ModelChangeRecordAppend, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        event = await service.append_model_change(
            principal, body, request.headers["idempotency-key"]
        )
        return JSONResponse(event, status_code=201)

    @router.post(
        "/internal/v1/passport/strategy-versions",
        status_code=201,
        responses={201: {"model": models.StrategyVersionRecord}},
    )
    async def sign_strategy_version(
        body: models.StrategyVersionStatement, principal: CurrentPrincipal
    ) -> JSONResponse:
        return JSONResponse(await service.sign_strategy_version(principal, body), status_code=201)

    @router.get(
        "/v1/model-change-records/{record_id}",
        responses=_problem_free(models.ModelChangeRecord),
    )
    async def get_model_change_record(record_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.model_change_record(principal, record_id))

    @router.get(
        "/v1/decisions/{decision_id}/passport", responses=_problem_free(models.DecisionPassport)
    )
    async def get_decision_passport(decision_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.passport(principal, decision_id))

    @router.get(
        "/v1/decisions/{decision_id}/timeline", responses=_problem_free(models.DecisionTimeline)
    )
    async def get_decision_timeline(decision_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.timeline(principal, decision_id))

    @router.post(
        "/v1/decisions/{decision_id}/exports",
        status_code=202,
        responses={202: {"model": models.PassportExport}},
    )
    async def create_passport_export(
        decision_id: str,
        body: models.PassportExportRequest,
        request: Request,
        principal: CurrentPrincipal,
    ) -> JSONResponse:
        record = await service.create_export(
            principal, decision_id, body.formats, request.headers["idempotency-key"]
        )
        return JSONResponse(record, status_code=202)

    @router.get("/v1/exports/{export_id}", responses=_problem_free(models.PassportExport))
    async def get_passport_export(export_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.get_export(principal, export_id))

    @router.get("/v1/exports/{export_id}/files/{export_format}")
    async def download_passport_export_file(
        export_id: str, export_format: models.PassportExportFormat, principal: CurrentPrincipal
    ) -> Response:
        content, media_type, notice = await service.export_file(
            principal, export_id, export_format.value
        )
        extension = {"JSON_MANIFEST": "json", "PDF": "pdf", "CSV": "csv"}[export_format.value]
        # The manifest's form is fixed and signed, so for it the file's name carries the
        # warning; the CSV and PDF also carry the line inside.
        marked = "-NOT-FOR-SHARING" if notice else ""
        headers = {
            "Content-Disposition": f'attachment; filename="passport-{export_id}{marked}.{extension}"'
        }
        if notice:
            headers["Sharing-Notice"] = notice
        return Response(content, media_type=media_type, headers=headers)

    @router.get("/v1/passport/keys", responses=_problem_free(models.PassportKeyList))
    async def list_passport_keys() -> JSONResponse:
        return JSONResponse(service.keys())

    @router.post(VERIFY_PATH, responses=_problem_free(models.PassportVerification))
    async def verify_passport_manifest(
        request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        # The manifest is checked as received. Parsing it into a model first could change
        # the very bytes whose hashes are being checked.
        raw = await request.body()
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise ApiError.validation("The manifest is too large to verify here.")
        try:
            manifest = json.loads(raw)
        except ValueError:
            raise ApiError.validation("The request body is not JSON.") from None
        return JSONResponse(service.verify(manifest))

    return router
