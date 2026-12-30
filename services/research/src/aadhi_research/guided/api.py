"""HTTP routes of the guided start (``packages/contracts/openapi/research.yaml``)."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, BackgroundTasks, Request

from aadhi_research.guided.autopilot import Autopilot
from aadhi_research.guided.service import GuidedStartService

__all__ = ["build_router"]


def _token(request: Request) -> str:
    # Already verified by CurrentPrincipal. Passed on so that the data service applies the
    # caller's own entitlements to the instruments and prices a guided start reads.
    return request.headers.get("authorization", "").partition(" ")[2].strip()


def build_router(service: GuidedStartService, autopilot: Autopilot) -> APIRouter:
    router = APIRouter(tags=["guided-start"])

    @router.post(
        "/v1/guided-start/plans", status_code=202, response_model=models.GuidedStartPlan,
        operation_id="planGuidedStart",
    )  # fmt: skip
    async def plan_guided_start(
        principal: CurrentPrincipal, body: models.GuidedStartRequest, request: Request,
        background: BackgroundTasks,
    ) -> models.GuidedStartPlan:  # fmt: skip
        token, key = _token(request), request.headers["idempotency-key"]
        plan, accepted = await service.create(principal, token, body, key)
        if accepted:
            # Runs after the answer has been sent.
            background.add_task(service.run, principal, token, key, plan.guided_start_id)
        return plan

    @router.get(
        "/v1/guided-start/plans", response_model=models.GuidedStartList,
        operation_id="listGuidedStarts",
    )  # fmt: skip
    async def list_guided_starts(principal: CurrentPrincipal) -> models.GuidedStartList:
        return await service.mine(principal)

    @router.get(
        "/v1/guided-start/plans/{guided_start_id}", response_model=models.GuidedStartPlan,
        operation_id="getGuidedStartPlan",
    )  # fmt: skip
    async def get_guided_start_plan(
        principal: CurrentPrincipal, guided_start_id: IdStr
    ) -> models.GuidedStartPlan:
        return await service.get(principal, guided_start_id)

    @router.post(
        "/v1/guided-start/plans/{guided_start_id}/autopilot",
        response_model=models.GuidedStartPlan, operation_id="turnOnGuidedAutopilot",
    )  # fmt: skip
    async def turn_on(
        principal: CurrentPrincipal, guided_start_id: IdStr, body: models.GuidedAutopilotRequest
    ) -> models.GuidedStartPlan:
        # Asking again for what is already so changes nothing, whatever the key.
        return await autopilot.turn_on(principal, guided_start_id, body)

    @router.post(
        "/v1/guided-start/plans/{guided_start_id}/autopilot/off",
        response_model=models.GuidedStartPlan, operation_id="turnOffGuidedAutopilot",
    )  # fmt: skip
    async def turn_off(
        principal: CurrentPrincipal, guided_start_id: IdStr
    ) -> models.GuidedStartPlan:
        return await autopilot.turn_off(principal, guided_start_id)

    @router.get(
        "/internal/v1/guided-start/plans/{guided_start_id}/selection",
        response_model=models.GuidedSelection, operation_id="getGuidedSelection",
    )  # fmt: skip
    async def selection(
        principal: CurrentPrincipal, guided_start_id: IdStr
    ) -> models.GuidedSelection:
        return await autopilot.selection(principal, guided_start_id)

    return router
