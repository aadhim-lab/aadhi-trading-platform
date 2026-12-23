"""Entry point of the control service: ``uvicorn aadhi_control.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_control import __version__

SERVICE = "control"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/control.yaml``
    are added here by WP-02."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
