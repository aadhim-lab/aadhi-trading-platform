"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.outbox import attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import (
    CandidateStore,
    HttpMarketPort,
    HttpPassportPort,
    InMemoryCandidateStore,
    MarketPort,
    PassportPort,
    UnconfiguredPassport,
)
from aadhi_research.voro.service import VoroService

SERVICE = "research"
_LOCAL_ENVIRONMENTS = {"development", "test"}
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"
DATA_URL_ENV = "AADHI_DATA_SERVICE_URL"
DEFAULT_DATA_URL = "http://data:8000"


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


def market_from_env() -> tuple[MarketPort | None, httpx.AsyncClient | None]:
    """The market data service, read with this service's own token. It is connected
    whenever this service has an identity (``AADHI_CONTROL_URL``, ``AADHI_SERVICE_SECRET``),
    at ``AADHI_DATA_SERVICE_URL`` or the default address. VORO then prices every candidate
    against the quote served there. Without an identity, as in a unit test, VORO uses the
    quote sent with the candidate."""
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is None:
        return None, None
    url = os.environ.get(DATA_URL_ENV, "").strip() or DEFAULT_DATA_URL
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpMarketPort(client, tokens.token_for), client


def create_app(
    *, voro: VoroService | None = None, token_verifier: TokenVerifier | None = None
) -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14.

    Without a ``voro`` argument VORO is configured from the environment
    (``store_from_env``, ``passport_from_env``). If it has no store or no Passport service
    it refuses every submission."""
    client: httpx.AsyncClient | None = None
    market_client: httpx.AsyncClient | None = None
    store: CandidateStore | None = None
    configured = voro is not None
    if voro is None:
        store = store_from_env()
        passport, client = passport_from_env()
        if store is None:
            passport = UnconfiguredPassport()
        market, market_client = market_from_env()
        voro = VoroService(store or InMemoryCandidateStore(), passport, market=market)
    voro_service = voro

    async def store_ready() -> bool:
        if configured:
            return True
        ping = getattr(store, "ping", None)
        return store is not None and (ping is None or bool(await ping()))

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_voro_router(voro_service)],
        readiness_checks={"voro_store": store_ready},
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.voro = voro_service
    for opened in (client, market_client):
        if opened is not None:
            app.router.on_shutdown.append(opened.aclose)
    if isinstance(store, PostgresCandidateStore):
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, store.database))
    close = getattr(store, "close", None)
    if close is not None:
        app.router.on_shutdown.append(close)
    return app


app = create_app()
