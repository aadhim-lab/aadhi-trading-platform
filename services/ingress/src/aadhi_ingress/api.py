"""HTTP routes of the ingress service. Shapes come from ``packages/contracts/openapi/ingress.yaml``."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, File, Form, Header, Request, UploadFile

from aadhi_ingress.service import ImportService

__all__ = ["build_router"]


def build_router(service: ImportService) -> APIRouter:
    router = APIRouter(prefix="/v1/imports", tags=["imports"])

    @router.post("", response_model=models.ImportJob, status_code=201, operation_id="createImport")
    async def create_import(
        request: Request,
        principal: CurrentPrincipal,
        account_id: Annotated[IdStr, Form()],
        source: Annotated[models.ImportSource, Form()],
        file: Annotated[UploadFile, File()],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.ImportJob:
        # One byte more than allowed is enough to know the file is too large.
        data = await file.read(service.max_bytes + 1)
        if len(data) > service.max_bytes:
            raise ApiError.validation(
                f"The file is larger than {service.max_bytes // (1024 * 1024)} MB."
            )
        return await service.create(
            principal, account_id=account_id, source=source, data=data,
            idempotency_key=idempotency_key,
            authorization=request.headers.get("authorization", ""),
        )  # fmt: skip

    @router.get("/{import_id}", response_model=models.ImportJob, operation_id="getImport")
    async def get_import(principal: CurrentPrincipal, import_id: IdStr) -> models.ImportJob:
        return await service.get(principal, import_id)

    @router.post(
        "/{import_id}/confirm", response_model=models.ImportJob, operation_id="confirmImport"
    )
    async def confirm_import(
        principal: CurrentPrincipal,
        import_id: IdStr,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> models.ImportJob:
        return await service.confirm(principal, import_id, idempotency_key=idempotency_key)

    return router
