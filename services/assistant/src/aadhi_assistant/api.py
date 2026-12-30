"""HTTP routes of the assistant service (``packages/contracts/openapi/assistant.yaml``)."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from aadhi_assistant.service import AssistantService

__all__ = ["build_router"]


def build_router(service: AssistantService) -> APIRouter:
    router = APIRouter(tags=["assistant"])

    @router.get("/v1/assistant/agents", responses={200: {"model": models.AssistantAgentList}})
    async def list_assistant_agents(principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(service.agents(principal))

    @router.get("/v1/assistant/next-steps", responses={200: {"model": models.NextStepList}})
    async def get_next_steps(
        request: Request,
        principal: CurrentPrincipal,
        account_id: Annotated[str | None, Query(max_length=64)] = None,
    ) -> JSONResponse:
        return JSONResponse(
            await service.next_steps(principal, request.headers["authorization"], account_id)
        )

    @router.post(
        "/v1/assistant/runs", status_code=201, responses={201: {"model": models.AssistantRun}}
    )
    async def create_assistant_run(
        body: models.AssistantRunRequest, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        run = await service.create(
            principal,
            request.headers["authorization"],
            body,
            request.headers["idempotency-key"],
        )
        return JSONResponse(run, status_code=201)

    @router.get("/v1/assistant/runs/{run_id}", responses={200: {"model": models.AssistantRun}})
    async def get_assistant_run(run_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.get(principal, run_id))

    @router.get("/v1/assistant/usage", responses={200: {"model": models.AssistantUsage}})
    async def get_assistant_usage(principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.usage(principal))

    return router
