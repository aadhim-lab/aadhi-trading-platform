"""Entry point of the replay service: ``uvicorn aadhi_replay.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_replay import __version__

SERVICE = "replay"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/replay.yaml``
    are added here by WP-11."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
