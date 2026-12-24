"""Entry point of the risk service: ``uvicorn aadhi_risk.main:app``."""

from __future__ import annotations

from pathlib import Path

from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_risk import (
    __version__,
    audit,
    external,
    halts,
    mandates,
    monitor,
    policies,
    reservations,
    status,
)
from aadhi_risk.context import SERVICE, Risk

__all__ = ["OUTBOX", "SERVICE", "app", "create_app", "migrations_directory"]

OUTBOX = OutboxTable(id_column="outbox_id", order_by="outbox_id")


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
        routers=[
            policies.router,
            mandates.router,
            halts.router,
            reservations.router,
            status.router,
            external.router,
            monitor.router,
        ],
        readiness_checks={"dependencies": state.ready},
        token_verifier=state.verifier,
        configure_logging=risk is None,
    )
    app.state.risk = state
    if risk is None:
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, state.database, table=OUTBOX))
        if state.database is not None:
            # Hand stored audit records to the audit trail, for as long as it takes.
            audit.attach_deliverer(app, state)
            # Imported trades that could not be valued are tried again.
            external.attach_retry(app, state)
            # Loss limits are watched between orders, so prices alone can reach one.
            monitor.attach_monitor(app, state)

    async def close_database() -> None:
        if state.database is not None:
            await state.database.close()

    app.router.on_shutdown.append(close_database)
    return app


app = create_app()
