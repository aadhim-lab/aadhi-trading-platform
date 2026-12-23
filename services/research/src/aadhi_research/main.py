"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from typing import Any

from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.backtest import api as backtest_api
from aadhi_research.backtest.data import HttpMarketData, MarketData, UnavailableMarketData
from aadhi_research.backtest.service import BacktestService
from aadhi_research.strategy import api as strategy_api
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.store import InMemoryResearchStore, ResearchStore
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.ports import InMemoryCandidateStore, UnconfiguredPassport
from aadhi_research.voro.service import VoroService

SERVICE = "research"
DATA_URL_ENV = "AADHI_DATA_URL"


def create_app(
    *,
    voro: VoroService | None = None,
    store: ResearchStore | None = None,
    market: MarketData | None = None,
    token_verifier: TokenVerifier | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14.

    Without a ``voro`` argument VORO keeps candidates in memory and has no Passport service
    to sign for it, so it refuses every submission (it fails closed).

    Without a ``store`` strategies and backtests are kept in memory, which suits development
    only. Without a ``market`` prices are read from the data service named by
    ``AADHI_DATA_URL``; when that is not set, a backtest fails closed."""
    voro_service = voro or VoroService(InMemoryCandidateStore(), UnconfiguredPassport())
    research_store = store or InMemoryResearchStore()
    if market is None:
        url = os.environ.get(DATA_URL_ENV, "")
        market = HttpMarketData(url) if url else UnavailableMarketData()
    options: dict[str, Any] = {"clock": clock} if clock is not None else {}
    strategies = StrategyService(research_store, **options)
    backtests = BacktestService(research_store, strategies, market, **options)
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[
            build_voro_router(voro_service),
            strategy_api.build_router(strategies),
            backtest_api.build_router(backtests),
        ],
        readiness_checks={"store": research_store.ping},
        token_verifier=token_verifier,
    )
    app.state.idempotency_exempt_paths = strategy_api.IDEMPOTENCY_EXEMPT
    app.state.voro = voro_service
    app.state.strategies = strategies
    app.state.backtests = backtests
    return app


app = create_app()
