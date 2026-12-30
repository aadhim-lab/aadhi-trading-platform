"""Entry point of the ingress service: ``uvicorn aadhi_ingress.main:app``."""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import Database, database_from_env
from aadhi_sdk.errors import ApiError
from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import verifier_from_env
from fastapi import FastAPI

from aadhi_ingress import __version__
from aadhi_ingress.api import IDEMPOTENCY_EXEMPT, build_router
from aadhi_ingress.resolver import DataServiceResolver, InstrumentResolver
from aadhi_ingress.service import ImportService
from aadhi_ingress.signals.api import ALERTS_PATH, SIGNALS_PATH
from aadhi_ingress.signals.api import build_router as build_signals_router
from aadhi_ingress.signals.ports import ports_from_env
from aadhi_ingress.signals.service import SignalGateway
from aadhi_ingress.store import ImportStore, MemoryStore, Tx

SERVICE = "ingress"
OUTBOX = OutboxTable(order_by="seq")


class _UnavailableStore:
    """No database is configured. Every request is refused and the service is not ready."""

    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]:
        raise ApiError.dependency_unavailable("The import store")

    async def ready(self) -> bool:
        return False


def _default_store(database: Database | None) -> ImportStore:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it: memory in development, and
    in production a store that refuses everything, because imports that vanish on restart
    are worse than none."""
    if database is not None:
        from aadhi_ingress.pg import PostgresStore

        return PostgresStore(database)
    if os.environ.get("AADHI_ENV", "development") == "production":
        return _UnavailableStore()
    return MemoryStore()


def create_app(
    *,
    token_verifier: TokenVerifier | None = None,
    store: ImportStore | None = None,
    resolver: InstrumentResolver | None = None,
    signals: SignalGateway | None = None,
) -> FastAPI:
    """Build the app. Without a database there is no signal gateway: it answers 503."""
    database = database_from_env(SERVICE) if store is None else None
    store = store or _default_store(database)
    if resolver is None:
        base_url = os.environ.get("AADHI_DATA_SERVICE_URL", "http://data:8000")
        resolver = DataServiceResolver(httpx.AsyncClient(base_url=base_url, timeout=5.0))
    service = ImportService(store, resolver)
    ports = None
    if signals is None:
        ports = ports_from_env()
        signals = SignalGateway(database, ports)
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service), build_signals_router(signals)],
        token_verifier=token_verifier or verifier_from_env(),
        readiness_checks={"store": store.ready},
    )
    app.state.imports = service
    app.state.store = store
    app.state.signals = signals
    app.state.idempotency_exempt_paths = IDEMPOTENCY_EXEMPT | {ALERTS_PATH, SIGNALS_PATH}
    # Deliver confirmed imports to the services subscribed in AADHI_EVENT_ROUTES (ADR 0023).
    attach_relay(app, relay_from_env(SERVICE, database, table=OUTBOX))
    for held in (store, ports):
        closer = getattr(held, "close", None)
        if closer is not None:
            app.router.on_shutdown.append(closer)
    return app


app = create_app()
