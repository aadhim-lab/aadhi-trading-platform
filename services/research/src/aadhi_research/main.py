"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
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
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import (
    CandidateStore,
    HttpPassportPort,
    InMemoryCandidateStore,
    PassportPort,
    UnconfiguredPassport,
)
from aadhi_research.voro.service import VoroService

SERVICE = "research"
DATA_URL_ENV = "AADHI_DATA_URL"
_LOCAL_ENVIRONMENTS = {"development", "test"}
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"


def store_from_env() -> CandidateStore | None:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it, memory in development and
    tests only; anywhere else there is no store and the service refuses work rather than
    keep candidates it would lose at the next restart."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresCandidateStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return InMemoryCandidateStore()
    return None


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
    (``store_from_env``, ``passport_from_env``). If it has no store or no Passport service
    it refuses every submission.

    Without a ``store`` strategies and backtests are kept in memory, which suits development
    only. Without a ``market`` prices are read from the data service named by
    ``AADHI_DATA_URL``; when that is not set, a backtest fails closed."""
    client: httpx.AsyncClient | None = None
    candidate_store: CandidateStore | None = None
    configured = voro is not None
    if voro is None:
        candidate_store = store_from_env()
        passport, client = passport_from_env()
        if candidate_store is None:
            passport = UnconfiguredPassport()
        voro = VoroService(candidate_store or InMemoryCandidateStore(), passport)
    voro_service = voro

    async def voro_store_ready() -> bool:
        if configured:
            return True
        ping = getattr(candidate_store, "ping", None)
        return candidate_store is not None and (ping is None or bool(await ping()))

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
        readiness_checks={"voro_store": voro_store_ready, "store": research_store.ping},
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.idempotency_exempt_paths = strategy_api.IDEMPOTENCY_EXEMPT
    app.state.voro = voro_service
    app.state.strategies = strategies
    app.state.backtests = backtests
    if client is not None:
        app.router.on_shutdown.append(client.aclose)
    close = getattr(candidate_store, "close", None)
    if close is not None:
        app.router.on_shutdown.append(close)
    return app


app = create_app()
