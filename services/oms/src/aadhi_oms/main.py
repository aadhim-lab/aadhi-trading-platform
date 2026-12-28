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
from aadhi_oms.bots import api as bots_api
from aadhi_oms.bots.core import Bots
from aadhi_oms.bots.ports import HttpPrices, HttpSignals, HttpStrategies
from aadhi_oms.bots.worker import attach_scheduler
from aadhi_oms.orders import api
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.leader import Leadership
from aadhi_oms.orders.ports import HttpMarket, HttpPassport, HttpRisk, ServiceClient
from aadhi_oms.orders.worker import attach_worker
from aadhi_oms.rebalance import api as rebalance_api
from aadhi_oms.rebalance.core import Rebalancer
from aadhi_oms.rebalance.ports import HttpBooks, HttpMandates, HttpTerms

__all__ = ["OUTBOX", "SERVICE", "app", "create_app", "migrations_directory"]

SERVICE = "oms"
OUTBOX = OutboxTable(id_column="outbox_id", order_by="outbox_id")


def migrations_directory() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "migrations"
        if (candidate / "0001_orders.sql").exists():
            return candidate
    raise RuntimeError("the oms service's migrations folder was not found")


def _from_env() -> tuple[Oms, HttpMarket | None]:
    """Whatever is not configured is absent. With no risk service, no Passport or no prices
    every order is refused; nothing is assumed and nothing is sent anywhere else. Also the
    prices the venue fills against, to close them with the app."""
    tokens = ServiceTokenClient.from_env(SERVICE)

    def url(name: str) -> str:
        return os.environ.get(name, "").strip()

    risk_url, passport_url, data_url = url("AADHI_RISK_URL"), url("AADHI_PASSPORT_URL"), url("AADHI_DATA_SERVICE_URL")  # fmt: skip
    market = HttpMarket(data_url, tokens) if data_url and tokens else None
    database = database_from_env(SERVICE)
    state = Oms(
        database=database,
        leader=Leadership(database) if database else None,
        venue=PaperVenue(market.quote, calendar_of=market.calendar, terms=market.terms)
        if market
        else None,
        risk=HttpRisk(risk_url, tokens) if risk_url and tokens else None,
        passport=HttpPassport(passport_url, tokens) if passport_url and tokens else None,
        verifier=verifier_from_env(),
        market=market,
    )
    return state, market


def _bots_from_env(oms: Oms) -> Bots:
    """The bot runtime reads strategy versions from the research service and candles from
    the data service. Without either no bot can be created and no bot decides anything."""
    tokens = ServiceTokenClient.from_env(SERVICE)
    research_url = os.environ.get("AADHI_RESEARCH_URL", "").strip()
    data_url = os.environ.get("AADHI_DATA_SERVICE_URL", "").strip()
    risk_url = os.environ.get("AADHI_RISK_URL", "").strip()
    return Bots(
        oms,
        strategies=HttpStrategies(research_url, tokens) if research_url and tokens else None,
        prices=HttpPrices(data_url, tokens) if data_url and tokens else None,
        signals=HttpSignals(research_url, tokens, timeout_seconds=2.0)
        if research_url and tokens
        else None,
        mandates=HttpMandates(risk_url, tokens) if risk_url and tokens else None,
    )


def _rebalancer_from_env(oms: Oms) -> Rebalancer:
    """A proposal reads the mandate from risk, holdings from the ledger and terms and prices
    from the data service. Without any of them no proposal is made."""
    tokens = ServiceTokenClient.from_env(SERVICE)

    def url(name: str) -> str:
        return os.environ.get(name, "").strip()

    risk_url, ledger_url, data_url = url("AADHI_RISK_URL"), url("AADHI_LEDGER_URL"), url("AADHI_DATA_SERVICE_URL")  # fmt: skip
    return Rebalancer(
        oms,
        mandates=HttpMandates(risk_url, tokens) if risk_url and tokens else None,
        books=HttpBooks(ledger_url) if ledger_url else None,
        terms=HttpTerms(data_url, tokens) if data_url and tokens else None,
        market=HttpMarket(data_url, tokens) if data_url and tokens else None,
    )


def create_app(
    oms: Oms | None = None, bots: Bots | None = None, *, rebalancer: Rebalancer | None = None
) -> FastAPI:
    """Build the app: the order endpoints and, next to them, the bot endpoints and the
    rebalancing proposal."""
    state, venue_prices = (oms, None) if oms else _from_env()
    runtime = bots or _bots_from_env(state)
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[api.router, bots_api.router, rebalance_api.router],
        readiness_checks={"dependencies": state.ready},
        token_verifier=state.verifier,
        configure_logging=oms is None,
    )
    app.state.oms = state
    app.state.bots = runtime
    app.state.rebalancer = proposals = rebalancer or _rebalancer_from_env(state)
    # A preview keeps nothing, and the contract asks no idempotency key of it.
    app.state.idempotency_exempt_paths = frozenset({"/v1/orders/preview"})
    if oms is None and state.database is not None:
        attach_worker(app, state)
        attach_scheduler(app, runtime)
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, state.database, table=OUTBOX))

    async def close() -> None:
        """Let go of the connections to the other services and to the database."""
        ports = (
            venue_prices, state.risk, state.passport,
            runtime.strategies, runtime.prices, runtime.signals, runtime.mandates,
            proposals.mandates, proposals.terms, proposals.market,
        )  # fmt: skip
        for port in ports:
            if isinstance(port, ServiceClient):
                await port.close()
        if state.database is not None:
            await state.database.close()

    app.router.on_shutdown.append(close)
    return app


app = create_app()
