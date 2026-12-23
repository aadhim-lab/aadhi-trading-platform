"""Entry point of the tca service: ``uvicorn aadhi_tca.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_tca import __version__

SERVICE = "tca"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/tca.yaml``
    are added here by WP-08."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
