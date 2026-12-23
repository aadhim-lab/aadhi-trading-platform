"""Entry point of the data service: ``uvicorn aadhi_data.main:app``."""

from __future__ import annotations

import os
from typing import Any

from aadhi_adapter_coindcx import VENUE as COINDCX
from aadhi_adapter_coindcx import CoinDCXFeed
from aadhi_contracts import models
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.service import ReadinessCheck, create_service
from aadhi_sdk.tokens import verifier_from_env
from fastapi import FastAPI

from aadhi_data import __version__
from aadhi_data.api import build_router
from aadhi_data.clock import Clock, system_clock
from aadhi_data.events import EventSink, MarketEvents, MemoryEventSink
from aadhi_data.instruments import InstrumentMaster, load_seed
from aadhi_data.market import MarketService
from aadhi_data.quality import QualityMonitor
from aadhi_data.registry import MemoryRegistry, PostgresRegistry, Registry, UnavailableRegistry
from aadhi_data.synthetic import SyntheticFeed, SyntheticMarket

SERVICE = "data"


def create_app(
    *,
    token_verifier: TokenVerifier | None = None,
    master: InstrumentMaster | None = None,
    feeds: dict[models.DataSource, Any] | None = None,
    event_sink: EventSink | None = None,
    registry: Registry | None = None,
    clock: Clock = system_clock,
) -> FastAPI:
    """Build the app.

    Everything it depends on can be passed in, which is how tests control time and break
    feeds. With no arguments it serves the seeded instruments and the synthetic market, and
    verifies sign-in tokens against the key set named by ``AADHI_AUTH_JWKS_URL``. Without
    that variable every request answers 401.
    """
    master = master or load_seed()
    sink = event_sink or MemoryEventSink()
    events = MarketEvents(sink)
    monitor = QualityMonitor(on_issue=events.quality, on_quote=events.quote)
    exchange_feed: CoinDCXFeed | None = None
    if feeds is None:
        seed = os.environ.get("AADHI_DATA_SYNTHETIC_SEED", "aadhi-synthetic-market")
        feeds = {
            models.DataSource.SYNTHETIC: SyntheticFeed(master, SyntheticMarket(seed), clock=clock)
        }
        if os.environ.get("AADHI_DATA_COINDCX_ENABLED", "").strip().lower() == "true":
            # Off unless switched on. Its prices are served only to callers holding the
            # internal scope (entitlements.py), whatever this switch says.
            exchange_feed = CoinDCXFeed(
                [i for i in master.all() if i.venue == COINDCX], clock=clock
            )
            feeds[models.DataSource.EXCHANGE_PUBLIC_INTERNAL] = exchange_feed
    registry = registry or _default_registry()
    service = MarketService(master, feeds, monitor, registry=registry, clock=clock)

    async def feeds_ready() -> bool:
        # An exchange being down must not take the simulated market out of service: its
        # quotes go stale and say so. Readiness follows the synthetic feed.
        synthetic = feeds.get(models.DataSource.SYNTHETIC)
        return synthetic is None or await synthetic.health()

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        token_verifier=token_verifier or verifier_from_env(),
        readiness_checks={"instruments": _has(master), "feeds": feeds_ready},
    )
    if exchange_feed is not None:
        app.router.on_shutdown.append(exchange_feed.aclose)
    closer = getattr(registry, "close", None)
    if closer is not None:
        app.router.on_shutdown.append(closer)
    app.state.market = service
    app.state.event_sink = sink
    return app


def _default_registry() -> Registry:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it: memory in development; in
    production registration is refused, and everything else the service does still works."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresRegistry(database)
    if os.environ.get("AADHI_ENV", "development") == "production":
        return UnavailableRegistry()
    return MemoryRegistry()


def _has(master: InstrumentMaster) -> ReadinessCheck:
    async def check() -> bool:
        return len(master) > 0

    return check


app = create_app()
