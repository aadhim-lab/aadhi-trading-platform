"""Entry point of the ingress service: ``uvicorn aadhi_ingress.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_ingress import __version__

SERVICE = "ingress"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/ingress.yaml``
    are added here by WP-05."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
