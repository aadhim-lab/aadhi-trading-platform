"""Entry point of the ledger service: ``uvicorn aadhi_ledger.main:app``."""

from __future__ import annotations

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_ledger import __version__

SERVICE = "ledger"


def create_app() -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/ledger.yaml``
    are added here by WP-07."""
    return create_service(SERVICE, version=__version__, routers=[])


app = create_app()
