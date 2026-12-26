"""Entry point of the control service: ``uvicorn aadhi_control.main:app``."""

from __future__ import annotations

import logging
import secrets

import httpx
from aadhi_contracts import models
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay, OutboxTable, attach_relay, routes_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import service_scope, service_subject
from fastapi import FastAPI

from aadhi_control import __version__
from aadhi_control.context import Control
from aadhi_control.routes import (
    account_notices,
    accounts,
    alerts,
    auth,
    organization,
    price_notices,
    product_analytics,
    stream,
    trail,
    workspace,
)
from aadhi_control.settings import Settings
from aadhi_control.stream import Hub

SERVICE = "control"
OUTBOX = OutboxTable(order_by="position")


def outbox_relay(control: Control, client: httpx.AsyncClient | None = None) -> OutboxRelay | None:
    """Delivers this service's events (such as ``account.opened/v1``) to the services
    subscribed in ``AADHI_EVENT_ROUTES`` (ADR 0023). The control service issues tokens, so
    it signs its own service token for each event's tenant instead of asking for one."""
    routes = routes_from_env()
    if control.database is None or not routes or control.settings.signing_key is None:
        return None

    async def own_token(tenant_id: str) -> str:
        token, _ = control.access_token(
            subject=service_subject(SERVICE),
            tenant_id=tenant_id,
            token_id=f"svc.{secrets.token_hex(12)}",
            roles=[],
            account_ids=[],
            scopes=[service_scope(SERVICE)],
            mode_ceiling=models.ExecutionMode.PAPER,
            actor_type="SERVICE",
            mfa=False,
            lifetime_seconds=control.settings.service_token_ttl_seconds,
        )
        return token

    delivery = HttpDelivery(routes, own_token, client or httpx.AsyncClient(timeout=5.0))
    return OutboxRelay(control.database, delivery, table=OUTBOX, topics=delivery.topics)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. With no database configured every data endpoint answers 503 and
    ``/readyz`` reports not ready, so a half-configured service never looks healthy."""
    control = Control(settings or Settings.from_env())
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[
            auth.router,
            organization.router,
            workspace.router,
            accounts.router,
            trail.router,
            trail.internal,
            alerts.router,
            alerts.internal,
            price_notices.router,
            product_analytics.router,
            account_notices.router,
            stream.router,
        ],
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
    app.state.idempotency_exempt_paths = (
        auth.IDEMPOTENCY_EXEMPT
        | organization.IDEMPOTENCY_EXEMPT
        | {
            "/internal/v1/service-tokens",
            stream.TICKET_PATH,
        }
    )

    app.state.stream = None
    if control.database is not None and control.settings.database_url is not None:
        hub = Hub(control.database, control.settings.database_url)
        app.state.stream = hub
        app.router.on_startup.append(hub.start)
        app.router.on_shutdown.append(hub.stop)
    attach_relay(app, outbox_relay(control))
    app.router.on_shutdown.append(control.close)
    return app


app = create_app()
