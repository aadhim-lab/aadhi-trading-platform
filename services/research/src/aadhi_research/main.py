"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.backtest import api as backtest_api
from aadhi_research.backtest.data import HttpMarketData, MarketData, UnavailableMarketData
from aadhi_research.backtest.service import BacktestService
from aadhi_research.strategy import api as strategy_api
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.store import InMemoryResearchStore, ResearchStore
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.ports import (
    HttpPassportPort,
    InMemoryCandidateStore,
    PassportPort,
    UnconfiguredPassport,
)
from aadhi_research.voro.service import VoroService

SERVICE = "research"
DATA_URL_ENV = "AADHI_DATA_URL"
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"


def passport_from_env() -> tuple[PassportPort, httpx.AsyncClient | None]:
    """The Passport service at ``AADHI_PASSPORT_URL``, called with this service's own token
    (``AADHI_CONTROL_URL`` and ``AADHI_SERVICE_SECRET``). If any of the three is missing
    VORO has nobody to sign for it and refuses every submission."""
    url = os.environ.get(PASSPORT_URL_ENV, "").strip()
    tokens = ServiceTokenClient.from_env(SERVICE)
    if not url or tokens is None:
        return UnconfiguredPassport(), None
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpPassportPort(client, tokens.token_for), client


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

    Without a ``voro`` argument VORO is configured from the environment
    (``passport_from_env``) and keeps candidates in memory.

    Without a ``store`` strategies and backtests are kept in memory, which suits development
    only. Without a ``market`` prices are read from the data service named by
    ``AADHI_DATA_URL``; when that is not set, a backtest fails closed."""
    client: httpx.AsyncClient | None = None
    if voro is None:
        passport, client = passport_from_env()
        voro = VoroService(InMemoryCandidateStore(), passport)
    voro_service = voro
    research_store = store or InMemoryResearchStore()
    if market is None:
        url = os.environ.get(DATA_URL_ENV, "").strip()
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
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.idempotency_exempt_paths = strategy_api.IDEMPOTENCY_EXEMPT
    app.state.voro = voro_service
    app.state.strategies = strategies
    app.state.backtests = backtests
    if client is not None:
        app.router.on_shutdown.append(client.aclose)
    return app


app = create_app()
