"""Entry point of the replay service: ``uvicorn aadhi_replay.main:app``."""

from __future__ import annotations

import os

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.outbox import attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_replay import __version__
from aadhi_replay.api import build_router
from aadhi_replay.pgstore import PostgresReplayStore
from aadhi_replay.ports import (
    HttpPassportReader,
    InMemoryReplayStore,
    PassportReader,
    ReplayStore,
    UnconfiguredPassport,
)
from aadhi_replay.service import ReplayService

SERVICE = "replay"
_LOCAL_ENVIRONMENTS = {"development", "test"}
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"


def store_from_env() -> ReplayStore | None:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it, memory in development and
    tests only; anywhere else there is no store and the service refuses work rather than
    keep jobs it would lose at the next restart."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresReplayStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return InMemoryReplayStore()
    return None


def passport_from_env() -> tuple[PassportReader, httpx.AsyncClient | None]:
    """The Passport service at ``AADHI_PASSPORT_URL``, read with this service's own token
    (``AADHI_CONTROL_URL`` and ``AADHI_SERVICE_SECRET``). If any of the three is missing
    there is no evidence to replay and every request is refused."""
    url = os.environ.get(PASSPORT_URL_ENV, "").strip()
    tokens = ServiceTokenClient.from_env(SERVICE)
    if not url or tokens is None:
        return UnconfiguredPassport(), None
    client = httpx.AsyncClient(base_url=url, timeout=5.0)
    return HttpPassportReader(client, tokens.token_for), client


def create_app(
    *, replay: ReplayService | None = None, token_verifier: TokenVerifier | None = None
) -> FastAPI:
    """Build the app. Without a ``replay`` argument the service is configured from the
    environment (``store_from_env``, ``passport_from_env``). If it has no store or no
    Passport service it answers every replay request with "temporarily unavailable"."""
    client: httpx.AsyncClient | None = None
    store: ReplayStore | None = None
    configured = replay is not None
    if replay is None:
        store = store_from_env()
        passport, client = passport_from_env()
        if store is None:
            passport = UnconfiguredPassport()
        replay = ReplayService(store or InMemoryReplayStore(), passport)
    service = replay

    async def store_ready() -> bool:
        if configured:
            return True
        ping = getattr(store, "ping", None)
        return store is not None and (ping is None or bool(await ping()))

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        readiness_checks={"store": store_ready},
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.replay = service
    if client is not None:
        app.router.on_shutdown.append(client.aclose)
    if isinstance(store, PostgresReplayStore):
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, store.database))
    close = getattr(store, "close", None)
    if close is not None:
        app.router.on_shutdown.append(close)
    return app


app = create_app()
