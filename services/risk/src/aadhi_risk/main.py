"""Entry point of the risk service: ``uvicorn aadhi_risk.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_risk import __version__

SERVICE = "risk"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/risk.yaml``
    are added here by WP-12."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
