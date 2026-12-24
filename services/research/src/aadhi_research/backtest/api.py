"""HTTP routes of the backtester (``packages/contracts/openapi/research.yaml``)."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, BackgroundTasks, Query, Request

from aadhi_research.backtest.evaluation import EvaluationService
from aadhi_research.backtest.service import BacktestService

__all__ = ["build_router"]

Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=500)]


def _token(request: Request) -> str:
    # Already verified by CurrentPrincipal. Passed on so the data service applies the
    # caller's own entitlements to the prices a backtest reads.
    return request.headers.get("authorization", "").partition(" ")[2].strip()


def build_router(service: BacktestService, evaluations: EvaluationService) -> APIRouter:
    router = APIRouter(tags=["backtests"])

    @router.get("/v1/cost-models", response_model=models.CostModelList, operation_id="listCostModels")  # fmt: skip
    async def list_cost_models(principal: CurrentPrincipal) -> models.CostModelList:
        return service.cost_models(principal)

    @router.get("/v1/backtests", response_model=models.BacktestPage, operation_id="listBacktests")
    async def list_backtests(
        principal: CurrentPrincipal, strategy_id: IdStr | None = None, cursor: Cursor = None, limit: Limit = 50
    ) -> models.BacktestPage:  # fmt: skip
        return await service.list(principal, strategy_id, cursor, limit)

    @router.post("/v1/backtests", status_code=202, response_model=models.Backtest, operation_id="createBacktest")  # fmt: skip
    async def create_backtest(
        principal: CurrentPrincipal, body: models.BacktestRequest, request: Request, background: BackgroundTasks
    ) -> models.Backtest:  # fmt: skip
        token = _token(request)
        backtest, queued = await service.create(principal, token, body, request.headers["idempotency-key"])  # fmt: skip
        if queued:
            # Runs after the answer has been sent.
            background.add_task(service.run_job, principal, token, backtest.backtest_id)
        return backtest

    @router.get("/v1/backtests/{backtest_id}", response_model=models.Backtest, operation_id="getBacktest")  # fmt: skip
    async def get_backtest(principal: CurrentPrincipal, backtest_id: IdStr) -> models.Backtest:
        return await service.get(principal, backtest_id)

    @router.get(
        "/v1/backtests/{backtest_id}/equity-curve", response_model=models.BacktestEquityCurve,
        operation_id="getBacktestEquityCurve",
    )  # fmt: skip
    async def get_backtest_equity_curve(principal: CurrentPrincipal, backtest_id: IdStr) -> models.BacktestEquityCurve:  # fmt: skip
        return await service.equity_curve(principal, backtest_id)

    @router.get(
        "/v1/backtests/{backtest_id}/trades", response_model=models.BacktestTrades,
        operation_id="getBacktestTrades",
    )  # fmt: skip
    async def get_backtest_trades(principal: CurrentPrincipal, backtest_id: IdStr) -> models.BacktestTrades:  # fmt: skip
        return await service.trades(principal, backtest_id)

    @router.get(
        "/v1/research/evaluations", response_model=models.ExperimentResultPage,
        operation_id="listEvaluations",
    )  # fmt: skip
    async def list_evaluations(
        principal: CurrentPrincipal, strategy_id: IdStr | None = None, cursor: Cursor = None, limit: Limit = 50
    ) -> models.ExperimentResultPage:  # fmt: skip
        return await evaluations.list(principal, strategy_id, cursor, limit)

    @router.post(
        "/v1/research/evaluations", status_code=202, response_model=models.ExperimentResult,
        operation_id="createEvaluation",
    )  # fmt: skip
    async def create_evaluation(
        principal: CurrentPrincipal, body: models.ExperimentProtocol, request: Request, background: BackgroundTasks
    ) -> models.ExperimentResult:  # fmt: skip
        evaluation, registered = await evaluations.create(principal, body, request.headers["idempotency-key"])  # fmt: skip
        if registered:
            background.add_task(evaluations.run_job, principal, _token(request), evaluation.evaluation_id)  # fmt: skip
        return evaluation

    @router.get(
        "/v1/research/evaluations/{evaluation_id}", response_model=models.ExperimentResult,
        operation_id="getEvaluation",
    )  # fmt: skip
    async def get_evaluation(principal: CurrentPrincipal, evaluation_id: IdStr) -> models.ExperimentResult:  # fmt: skip
        return await evaluations.get(principal, evaluation_id)

    return router
