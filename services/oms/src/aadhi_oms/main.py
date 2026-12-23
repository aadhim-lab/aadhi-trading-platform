"""Entry point of the oms service: ``uvicorn aadhi_oms.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_oms import __version__

SERVICE = "oms"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/oms.yaml``
    are added here by WP-13, WP-15, WP-16."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
