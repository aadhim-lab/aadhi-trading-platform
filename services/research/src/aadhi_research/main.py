"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.ports import InMemoryCandidateStore, UnconfiguredPassport
from aadhi_research.voro.service import VoroService

SERVICE = "research"


def create_app(
    *, voro: VoroService | None = None, token_verifier: TokenVerifier | None = None
) -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14.

    Without a ``voro`` argument VORO keeps candidates in memory and has no Passport service
    to sign for it, so it refuses every submission (it fails closed)."""
    voro_service = voro or VoroService(InMemoryCandidateStore(), UnconfiguredPassport())
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_voro_router(voro_service)],
        token_verifier=token_verifier,
    )
    app.state.voro = voro_service
    return app


app = create_app()
