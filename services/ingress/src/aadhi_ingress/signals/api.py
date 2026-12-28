"""HTTP routes of the signal gateway. Shapes come from ``packages/contracts/openapi/ingress.yaml``."""

from __future__ import annotations

from typing import Annotated, Final

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk import idempotency
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from aadhi_ingress.signals.service import MAX_BYTES, SignalGateway

__all__ = ["SIGNALS_PATH", "build_router"]

SIGNALS_PATH: Final = "/v1/signals"


async def _body(request: Request) -> bytes:
    """The body as it was sent, and never more of it than is allowed."""
    held = bytearray()
    async for part in request.stream():
        held += part
        if len(held) > MAX_BYTES:
            raise ApiError.validation("The message is larger than 8 KB.")
    return bytes(held)


def build_router(gateway: SignalGateway) -> APIRouter:
    router = APIRouter(tags=["signals"])

    @router.post(
        SIGNALS_PATH, status_code=202, operation_id="ingestSignal",
        responses={202: {"model": models.SignalReceipt}},
    )  # fmt: skip
    async def ingest_signal(request: Request) -> JSONResponse:
        # Read as bytes: the signature is over what was sent, not over what was understood.
        return JSONResponse(await gateway.ingest(await _body(request)), status_code=202)

    @router.get(SIGNALS_PATH, response_model=models.SignalReceiptList, operation_id="listSignals")
    async def list_signals(
        principal: CurrentPrincipal,
        source_id: IdStr,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> models.SignalReceiptList:
        return await gateway.list_signals(principal, source_id, limit)

    @router.get(
        SIGNALS_PATH + "/{signal_id}", response_model=models.SignalReceipt, operation_id="getSignal"
    )
    async def get_signal(principal: CurrentPrincipal, signal_id: IdStr) -> models.SignalReceipt:
        return await gateway.get(principal, signal_id)

    @router.get(
        "/v1/signal-sources",
        response_model=models.SignalSourceList,
        operation_id="listSignalSources",
    )
    async def list_signal_sources(principal: CurrentPrincipal) -> models.SignalSourceList:
        return await gateway.list_sources(principal)

    @router.post(
        "/v1/signal-sources", status_code=201, operation_id="createSignalSource",
        responses={201: {"model": models.SignalSource}},
    )  # fmt: skip
    async def create_signal_source(
        principal: CurrentPrincipal, body: models.SignalSourceCreate, request: Request
    ) -> Response:
        return await gateway.register(
            principal, body, key=idempotency.key_of(request),
            authorization=request.headers.get("authorization", ""),
        )  # fmt: skip

    @router.post(
        "/v1/signal-sources/{source_id}/keys", status_code=201, operation_id="addSignalKey",
        responses={201: {"model": models.SignalSource}},
    )  # fmt: skip
    async def add_signal_key(
        principal: CurrentPrincipal,
        source_id: IdStr,
        body: models.SignalKeyCreate,
        request: Request,
    ) -> Response:
        return await gateway.add_key(principal, source_id, body, key=idempotency.key_of(request))

    @router.post(
        "/v1/signal-sources/{source_id}/revoke", operation_id="revokeSignalSource",
        responses={200: {"model": models.SignalSource}},
    )  # fmt: skip
    async def revoke_signal_source(
        principal: CurrentPrincipal, source_id: IdStr, request: Request
    ) -> Response:
        return await gateway.revoke(principal, source_id, key=idempotency.key_of(request))

    return router
