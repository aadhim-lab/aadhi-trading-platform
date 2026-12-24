"""HTTP routes of the replay service (``packages/contracts/openapi/replay.yaml``)."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from aadhi_replay.service import ReplayService

__all__ = ["build_router"]


def build_router(service: ReplayService) -> APIRouter:
    router = APIRouter(tags=["replay"])

    @router.post("/v1/replays", status_code=202, responses={202: {"model": models.ScenarioJob}})
    async def create_replay(
        body: models.ReplayRequest, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        job = await service.create(principal, body, request.headers["idempotency-key"])
        return JSONResponse(job, status_code=202)

    @router.get("/v1/replays/{replay_id}", responses={200: {"model": models.ScenarioJob}})
    async def get_replay(replay_id: str, principal: CurrentPrincipal) -> JSONResponse:
        return JSONResponse(await service.get(principal, replay_id))

    @router.get(
        "/v1/replays/{replay_id}/report",
        response_class=Response,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    async def download_replay_report(replay_id: str, principal: CurrentPrincipal) -> Response:
        content, restricted = await service.report(principal, replay_id)
        name = f"replay-{replay_id}{'-NOT-FOR-SHARING' if restricted else ''}.csv"
        return Response(
            content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    return router
