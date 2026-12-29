"""Entry point of the ledger service: ``uvicorn aadhi_ledger.main:app``."""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.config import secret
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay, OutboxTable, attach_relay, routes_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_ledger import __version__, book
from aadhi_ledger.api import build_router
from aadhi_ledger.journal import AuditTrail, JournalService, audit_from_env
from aadhi_ledger.ports import Charges, CostAnalysisCharges, DataServiceMarket, Market
from aadhi_ledger.reconcile import PassportDelivery
from aadhi_ledger.service import LedgerService
from aadhi_ledger.store import LedgerStore, MemoryStore, Tx

SERVICE = "ledger"


class _UnavailableStore:
    """No database is configured. Every request is refused and the service is not ready."""

    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]:
        raise ApiError.dependency_unavailable("The ledger store")

    async def ready(self) -> bool:
        return False


def _default_store() -> LedgerStore:
    """PostgreSQL when configured. Without it: memory in development, and in production a
    store that refuses everything, because a ledger that forgets on restart is worse than
    none."""
    url = secret("AADHI_DATABASE_URL") or secret("AADHI_LEDGER_DATABASE_URL")
    if url:
        from aadhi_ledger.pg import PostgresStore

        return PostgresStore(url)
    if os.environ.get("AADHI_ENV", "development") == "production":
        return _UnavailableStore()
    return MemoryStore()


def relay_from_env(database: Database) -> OutboxRelay | None:
    """The outbox relay: events to the services in ``AADHI_EVENT_ROUTES``, and each
    reconciliation result to the Passport at ``AADHI_PASSPORT_URL``. None without service
    credentials, or with neither destination; events then wait in the outbox."""
    tokens = ServiceTokenClient.from_env(SERVICE)
    routes = routes_from_env()
    passport_url = os.environ.get("AADHI_PASSPORT_URL", "").strip()
    if tokens is None or not (routes or passport_url):
        return None
    delivery = PassportDelivery(
        HttpDelivery(routes, tokens.token_for, httpx.AsyncClient(timeout=5.0)) if routes else None,
        tokens.token_for,
        httpx.AsyncClient(base_url=passport_url, timeout=5.0) if passport_url else None,
    )
    return OutboxRelay(
        database, delivery, table=OutboxTable(order_by="seq"), topics=delivery.topics
    )


def create_app(
    *,
    token_verifier: TokenVerifier | None = None,
    store: LedgerStore | None = None,
    market: Market | None = None,
    charges: Charges | None = None,
    service: LedgerService | None = None,
    audit: AuditTrail | None = None,
) -> FastAPI:
    """Build the app. Everything it depends on can be passed in, which is how tests run it."""
    store = store or _default_store()
    if market is None:
        base_url = os.environ.get("AADHI_DATA_SERVICE_URL", "http://data:8000")
        market = DataServiceMarket(httpx.AsyncClient(base_url=base_url, timeout=5.0))
    if service is None:
        if charges is None:
            base_url = os.environ.get("AADHI_TCA_URL", "http://tca:8000")
            charges = CostAnalysisCharges(httpx.AsyncClient(base_url=base_url, timeout=5.0))
        method = book.CostBasis(os.environ.get("AADHI_LEDGER_COST_BASIS", "FIFO"))
        service = LedgerService(store, market, charges=charges, cost_basis=method)
    audit = audit or audit_from_env()
    journal = JournalService(store, audit)
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service, journal)],
        token_verifier=token_verifier or verifier_from_env(),
        readiness_checks={"store": store.ready},
    )
    app.state.ledger = service
    app.state.store = store
    app.state.journal = journal
    audit_close = getattr(audit, "close", None)
    if audit_close is not None:
        app.router.on_shutdown.append(audit_close)
    opener, closer = getattr(store, "open", None), getattr(store, "close", None)
    if opener is not None and closer is not None:
        app.router.on_startup.append(opener)
        app.router.on_shutdown.append(closer)
    database = getattr(store, "database", None)
    if database is not None:
        attach_relay(app, relay_from_env(database))
    return app


app = create_app()
