"""Entry point of the control service: ``uvicorn aadhi_control.main:app``."""

from __future__ import annotations

import logging

import httpx
from aadhi_sdk.outbox import (
    HttpDelivery,
    OutboxRelay,
    OutboxTable,
    attach_relay,
    routes_from_env,
    topics_to_send,
)
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_control import __version__
from aadhi_control.context import Control
from aadhi_control.mailer import Mailer, portfolio_reader, smtp_sender
from aadhi_control.routes import (
    account_notices,
    accounts,
    alerts,
    auth,
    email_alerts,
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
OUTBOX = OutboxTable(order_by="position", topic_column="topic")


def outbox_relay(control: Control, client: httpx.AsyncClient | None = None) -> OutboxRelay | None:
    """Delivers this service's events (such as ``account.opened/v1``) to the services
    subscribed in ``AADHI_EVENT_ROUTES`` (ADR 0023). The control service issues tokens, so
    it signs its own service token for each event's tenant instead of asking for one."""
    routes = routes_from_env()
    mine = topics_to_send(SERVICE, routes)
    if control.database is None or not mine or control.settings.signing_key is None:
        return None

    async def own_token(tenant_id: str) -> str:
        return control.own_token(tenant_id)

    delivery = HttpDelivery(routes, own_token, client or httpx.AsyncClient(timeout=5.0))
    return OutboxRelay(control.database, delivery, table=OUTBOX, topics=mine)


def attach_mailer(app: FastAPI, control: Control) -> None:
    """Send customers' alerts by email for as long as the app runs, if there is a mailbox
    (ADR 0087). Without one the choices can be read and nothing is sent."""
    settings = control.settings
    if control.database is None or settings.signing_key is None or not settings.can_send_email:
        return
    ledger = httpx.AsyncClient(base_url=settings.ledger_url or "http://ledger:8000", timeout=15.0)
    mailer = Mailer(control, smtp_sender(settings), portfolio_reader(control, ledger))
    app.router.on_startup.append(mailer.start)
    app.router.on_shutdown.append(mailer.stop)
    app.router.on_shutdown.append(ledger.aclose)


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
            email_alerts.router,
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
    attach_mailer(app, control)
    app.router.on_shutdown.append(control.close)
    return app


app = create_app()
