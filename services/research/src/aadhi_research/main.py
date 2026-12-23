"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_research import __version__

SERVICE = "research"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
