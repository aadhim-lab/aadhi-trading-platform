"""Entry point of the data service: ``uvicorn aadhi_data.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_data import __version__

SERVICE = "data"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/data.yaml``
    are added here by WP-04, WP-06."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
