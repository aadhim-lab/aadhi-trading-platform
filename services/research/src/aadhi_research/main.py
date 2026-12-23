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

SERVICE = "research"
DATA_URL_ENV = "AADHI_DATA_URL"


def create_app(
    *,
    store: ResearchStore | None = None,
    market: MarketData | None = None,
    token_verifier: TokenVerifier | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Build the app. With no arguments it keeps records in memory, which suits development
    only, and reads prices from the data service named by ``AADHI_DATA_URL``. Without that
    address a backtest fails closed. WP-10 adds the VORO routers here."""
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
        routers=[strategy_api.build_router(strategies), backtest_api.build_router(backtests)],
        readiness_checks={"store": research_store.ping},
        token_verifier=token_verifier,
    )
    app.state.idempotency_exempt_paths = strategy_api.IDEMPOTENCY_EXEMPT
    app.state.strategies = strategies
    app.state.backtests = backtests
    return app


app = create_app()
