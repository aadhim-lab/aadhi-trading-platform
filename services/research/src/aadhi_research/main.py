"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.ports import (
    HttpPassportPort,
    InMemoryCandidateStore,
    PassportPort,
    UnconfiguredPassport,
)
from aadhi_research.voro.service import VoroService

SERVICE = "research"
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
    *, voro: VoroService | None = None, token_verifier: TokenVerifier | None = None
) -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14.

    Without a ``voro`` argument VORO is configured from the environment
    (``passport_from_env``) and keeps candidates in memory."""
    client: httpx.AsyncClient | None = None
    if voro is None:
        passport, client = passport_from_env()
        voro = VoroService(InMemoryCandidateStore(), passport)
    voro_service = voro
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_voro_router(voro_service)],
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.voro = voro_service
    if client is not None:
        app.router.on_shutdown.append(client.aclose)
    return app


app = create_app()
