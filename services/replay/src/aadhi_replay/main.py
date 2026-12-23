"""Entry point of the replay service: ``uvicorn aadhi_replay.main:app``."""

from __future__ import annotations

import os

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_replay import __version__
from aadhi_replay.api import build_router
from aadhi_replay.ports import (
    HttpPassportReader,
    InMemoryReplayStore,
    PassportReader,
    UnconfiguredPassport,
)
from aadhi_replay.service import ReplayService

SERVICE = "replay"
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"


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
    environment (``passport_from_env``) and keeps jobs in memory."""
    client: httpx.AsyncClient | None = None
    if replay is None:
        passport, client = passport_from_env()
        replay = ReplayService(InMemoryReplayStore(), passport)
    service = replay
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.replay = service
    if client is not None:
        app.router.on_shutdown.append(client.aclose)
    return app


app = create_app()
