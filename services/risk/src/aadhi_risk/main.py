"""Entry point of the risk service: ``uvicorn aadhi_risk.main:app``."""

from __future__ import annotations

from pathlib import Path

from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_risk import __version__, halts, mandates, policies, reservations
from aadhi_risk.context import SERVICE, Risk

__all__ = ["SERVICE", "app", "create_app", "migrations_directory"]


def migrations_directory() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "migrations"
        if (candidate / "0001_risk.sql").exists():
            return candidate
    raise RuntimeError("the risk service's migrations folder was not found")


def create_app(risk: Risk | None = None) -> FastAPI:
    """Build the app. Whatever is not configured (the database, the data service, the
    ledger, sign-in) is missing, and everything that needs it refuses: with no database the
    data endpoints answer 503, and with no prices or no account value every decision is a
    rejection. A half-configured risk service never approves anything."""
    state = risk or Risk.from_env()
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[policies.router, mandates.router, halts.router, reservations.router],
        readiness_checks={"dependencies": state.ready},
        token_verifier=state.verifier,
        configure_logging=risk is None,
    )
    app.state.risk = state
    # A preview changes nothing, so it needs no idempotency key.
    app.state.idempotency_exempt_paths = frozenset({"/internal/v1/risk/preview"})

    async def close_database() -> None:
        if state.database is not None:
            await state.database.close()

    app.router.on_shutdown.append(close_database)
    return app


app = create_app()
