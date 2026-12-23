"""Entry point of the replay service: ``uvicorn aadhi_replay.main:app``."""

from __future__ import annotations

from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_replay import __version__
from aadhi_replay.api import build_router
from aadhi_replay.ports import InMemoryReplayStore, UnconfiguredPassport
from aadhi_replay.service import ReplayService

SERVICE = "replay"


def create_app(
    *, replay: ReplayService | None = None, token_verifier: TokenVerifier | None = None
) -> FastAPI:
    """Build the app. Without a ``replay`` argument the service has no Passport service to
    read from and answers every replay request with "temporarily unavailable"."""
    service = replay or ReplayService(InMemoryReplayStore(), UnconfiguredPassport())
    app = create_service(
        SERVICE, version=__version__, routers=[build_router(service)], token_verifier=token_verifier
    )
    app.state.replay = service
    return app


app = create_app()
