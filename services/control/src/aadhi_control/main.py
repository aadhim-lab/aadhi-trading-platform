"""Entry point of the control service: ``uvicorn aadhi_control.main:app``."""

from __future__ import annotations

import logging

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_control import __version__
from aadhi_control.context import Control
from aadhi_control.routes import accounts, auth, trail, workspace
from aadhi_control.settings import Settings

SERVICE = "control"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. With no database configured every data endpoint answers 503 and
    ``/readyz`` reports not ready, so a half-configured service never looks healthy."""
    control = Control(settings or Settings.from_env())
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[auth.router, workspace.router, accounts.router, trail.router, trail.internal],
        readiness_checks={"database": control.ready},
        token_verifier=control.verifier,
        configure_logging=settings is None,
    )
    app.state.control = control
    if control.settings.missing_secrets:
        logging.getLogger("aadhi.control").error(
            "required secrets are not configured; the service is not ready and issues nothing",
            extra={"fields": {"missing": control.settings.missing_secrets}},
        )
    app.state.idempotency_exempt_paths = auth.IDEMPOTENCY_EXEMPT | {"/internal/v1/service-tokens"}

    async def close_database() -> None:
        if control.database is not None:
            await control.database.close()

    app.router.on_shutdown.append(close_database)
    return app


app = create_app()
