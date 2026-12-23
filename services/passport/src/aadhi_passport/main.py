"""Entry point of the passport service: ``uvicorn aadhi_passport.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_passport import __version__

SERVICE = "passport"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/passport.yaml``
    are added here by WP-09."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
