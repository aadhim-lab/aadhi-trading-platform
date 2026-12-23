"""Entry point of the oms service: ``uvicorn aadhi_oms.main:app``."""

from __future__ import annotations

import os
from pathlib import Path

from aadhi_adapter_paper.venue import PaperVenue
from aadhi_sdk.db import database_from_env
from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_oms import __version__
from aadhi_oms.orders import api
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.ports import HttpMarket, HttpPassport, HttpRisk
from aadhi_oms.orders.worker import attach_worker

__all__ = ["OUTBOX", "SERVICE", "app", "create_app", "migrations_directory"]

SERVICE = "oms"
OUTBOX = OutboxTable(id_column="outbox_id", order_by="outbox_id")


def migrations_directory() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "migrations"
        if (candidate / "0001_orders.sql").exists():
            return candidate
    raise RuntimeError("the oms service's migrations folder was not found")


def _from_env() -> Oms:
    """Whatever is not configured is absent. With no risk service, no Passport or no prices
    every order is refused; nothing is assumed and nothing is sent anywhere else."""
    tokens = ServiceTokenClient.from_env(SERVICE)

    def url(name: str) -> str:
        return os.environ.get(name, "").strip()

    risk_url, passport_url, data_url = url("AADHI_RISK_URL"), url("AADHI_PASSPORT_URL"), url("AADHI_DATA_SERVICE_URL")  # fmt: skip
    market = HttpMarket(data_url, tokens) if data_url and tokens else None
    return Oms(
        database=database_from_env(SERVICE),
        venue=PaperVenue(market.quote) if market else None,
        risk=HttpRisk(risk_url, tokens) if risk_url and tokens else None,
        passport=HttpPassport(passport_url, tokens) if passport_url and tokens else None,
        verifier=verifier_from_env(),
    )


def create_app(oms: Oms | None = None) -> FastAPI:
    """Build the app. Bot routers (WP-15, WP-16) are added next to the order router."""
    state = oms or _from_env()
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[api.router],
        readiness_checks={"dependencies": state.ready},
        token_verifier=state.verifier,
        configure_logging=oms is None,
    )
    app.state.oms = state
    # A preview keeps nothing, and the contract asks no idempotency key of it.
    app.state.idempotency_exempt_paths = frozenset({"/v1/orders/preview"})
    if oms is None and state.database is not None:
        attach_worker(app, state)
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, state.database, table=OUTBOX))

    async def close_database() -> None:
        if state.database is not None:
            await state.database.close()

    app.router.on_shutdown.append(close_database)
    return app


app = create_app()
