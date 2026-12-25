"""VORO's routes in the research service (``packages/contracts/openapi/research.yaml``)."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from aadhi_research.voro.intake import counting_route
from aadhi_research.voro.service import SUBMITTERS, VoroService

__all__ = ["build_router"]


def build_router(service: VoroService) -> APIRouter:
    router = APIRouter(tags=["research"])
    # Also counts what the contract refuses before the handler sees it.
    input_router = APIRouter(route_class=counting_route(service.intake, SUBMITTERS))

    @input_router.post(
        "/internal/v1/opportunities",
        status_code=201,
        responses={201: {"model": models.DecisionEvidence}},
    )
    async def submit_opportunity(
        body: models.OpportunitySubmission, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        record = await service.submit(principal, body, request.headers["idempotency-key"])
        return JSONResponse(record, status_code=201)

    router.include_router(input_router)

    @router.get("/v1/opportunities/intake")
    async def get_opportunity_intake(principal: CurrentPrincipal) -> models.OpportunityIntake:
        return await service.intake_report(principal)

    @router.get("/v1/opportunities", responses={200: {"model": models.OpportunityPage}})
    async def list_opportunities(
        principal: CurrentPrincipal,
        account_id: Annotated[
            str | None, Query(pattern=r"^[a-z]{2,5}_[0-9a-hjkmnp-tv-z]{26}$")
        ] = None,
        decision_code: models.DecisionCode | None = None,
        cursor: Annotated[str | None, Query(max_length=512)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> JSONResponse:
        page = await service.opportunities(
            principal,
            account_id=account_id,
            decision_code=decision_code.value if decision_code else None,
            cursor=cursor,
            limit=limit,
        )
        return JSONResponse(page)

    @router.get(
        "/v1/opportunities/{candidate_id}/evidence",
        responses={200: {"model": models.DecisionEvidence}},
    )
    async def get_opportunity_evidence(
        candidate_id: str, principal: CurrentPrincipal
    ) -> JSONResponse:
        return JSONResponse(await service.evidence(principal, candidate_id))

    @router.get(
        "/v1/opportunities/{candidate_id}/snapshot",
        responses={200: {"model": models.OpportunitySnapshot}},
    )
    async def get_opportunity_snapshot(
        candidate_id: str, principal: CurrentPrincipal
    ) -> JSONResponse:
        return JSONResponse(await service.frozen(principal, candidate_id))

    return router
