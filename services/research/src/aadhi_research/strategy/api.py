"""HTTP routes of the strategy builder and registry (``packages/contracts/openapi/research.yaml``)."""

from __future__ import annotations

from typing import Annotated, Final

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Query, Request

from aadhi_research.strategy.service import StrategyService

__all__ = ["IDEMPOTENCY_EXEMPT", "build_router"]

PREVIEW_PATH: Final = "/v1/strategies/preview"
IDEMPOTENCY_EXEMPT: Final = frozenset({PREVIEW_PATH})

Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=500)]


def build_router(service: StrategyService) -> APIRouter:
    router = APIRouter(tags=["strategies"])

    @router.get("/v1/strategy-templates", response_model=models.StrategyTemplateList, operation_id="listStrategyTemplates")  # fmt: skip
    async def list_strategy_templates(principal: CurrentPrincipal) -> models.StrategyTemplateList:
        return service.templates(principal)

    # Declared before the routes with {strategy_id} so that "preview" is never read as an ID.
    @router.post(PREVIEW_PATH, response_model=models.StrategyPreview, operation_id="previewStrategy")  # fmt: skip
    async def preview_strategy(principal: CurrentPrincipal, body: models.StrategyPreviewRequest) -> models.StrategyPreview:  # fmt: skip
        return service.preview(principal, body)

    @router.get("/v1/strategies", response_model=models.StrategyPage, operation_id="listStrategies")  # fmt: skip
    async def list_strategies(principal: CurrentPrincipal, cursor: Cursor = None, limit: Limit = 50) -> models.StrategyPage:  # fmt: skip
        return await service.list(principal, cursor, limit)

    @router.post("/v1/strategies", status_code=201, response_model=models.Strategy, operation_id="createStrategy")  # fmt: skip
    async def create_strategy(principal: CurrentPrincipal, body: models.StrategyCreate, request: Request) -> models.Strategy:  # fmt: skip
        return await service.create(principal, body, request.headers["idempotency-key"])

    @router.get("/v1/strategies/{strategy_id}", response_model=models.Strategy, operation_id="getStrategy")  # fmt: skip
    async def get_strategy(principal: CurrentPrincipal, strategy_id: IdStr) -> models.Strategy:
        return await service.get(principal, strategy_id)

    @router.get(
        "/v1/strategy-versions/{strategy_version_id}",
        response_model=models.StrategyVersionDetail, operation_id="getStrategyVersion",
    )  # fmt: skip
    async def get_strategy_version(principal: CurrentPrincipal, strategy_version_id: IdStr) -> models.StrategyVersionDetail:  # fmt: skip
        return await service.version_detail(principal, strategy_version_id)

    @router.get(
        "/v1/strategies/{strategy_id}/versions/compare",
        response_model=models.StrategyVersionComparison, operation_id="compareStrategyVersions",
    )  # fmt: skip
    async def compare_strategy_versions(
        principal: CurrentPrincipal, strategy_id: IdStr, from_version_id: IdStr, to_version_id: IdStr
    ) -> models.StrategyVersionComparison:  # fmt: skip
        return await service.compare(principal, strategy_id, from_version_id, to_version_id)

    @router.post(
        "/v1/strategies/{strategy_id}/versions", status_code=201,
        response_model=models.StrategyVersion, operation_id="createStrategyVersion",
    )  # fmt: skip
    async def create_strategy_version(
        principal: CurrentPrincipal, strategy_id: IdStr, body: models.StrategyVersionCreate, request: Request
    ) -> models.StrategyVersion:  # fmt: skip
        return await service.create_version(principal, strategy_id, body, request.headers["idempotency-key"])  # fmt: skip

    @router.post("/v1/strategies/{strategy_id}/suspend", response_model=models.Strategy, operation_id="suspendStrategy")  # fmt: skip
    async def suspend_strategy(principal: CurrentPrincipal, strategy_id: IdStr) -> models.Strategy:
        return await service.suspend(principal, strategy_id)

    @router.post("/v1/strategy-versions/{strategy_version_id}/decision", response_model=models.Strategy, operation_id="decideStrategyVersion")  # fmt: skip
    async def decide_strategy_version(
        principal: CurrentPrincipal, strategy_version_id: IdStr, body: models.StrategyVersionDecision
    ) -> models.Strategy:  # fmt: skip
        return await service.decide(principal, strategy_version_id, body)

    @router.post("/v1/strategies/{strategy_id}/rollback", response_model=models.Strategy, operation_id="rollBackStrategy")  # fmt: skip
    async def roll_back_strategy(
        principal: CurrentPrincipal, strategy_id: IdStr, body: models.StrategyRollback
    ) -> models.Strategy:
        return await service.roll_back(principal, strategy_id, body)

    return router
