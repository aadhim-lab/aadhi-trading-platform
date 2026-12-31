"""Entry point of the data service: ``uvicorn aadhi_data.main:app``."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any

from aadhi_adapter_coindcx import VENUE as COINDCX
from aadhi_adapter_coindcx import CoinDCXFeed
from aadhi_contracts import models
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import Database, database_from_env
from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import ReadinessCheck, create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_data import __version__
from aadhi_data.api import (
    build_actions_router,
    build_gap_watch_router,
    build_news_router,
    build_personal_router,
    build_router,
)
from aadhi_data.clock import Clock, system_clock
from aadhi_data.corporate_actions import (
    ActionStore,
    CorporateActions,
    MemoryActionStore,
    PostgresActionStore,
    UnavailableActionStore,
)
from aadhi_data.derivatives import Listing
from aadhi_data.entitlements import WorkspaceSources, workspace_sources
from aadhi_data.events import EventSink, MarketEvents, MemoryEventSink
from aadhi_data.gap_watch import GapWatch, MemoryWatchStore, PostgresWatchStore
from aadhi_data.instruments import InstrumentMaster, load_seed
from aadhi_data.market import MarketService
from aadhi_data.news import GdeltNews, NewsService, NewsSource
from aadhi_data.personal import AlertEvaluator, PersonalService
from aadhi_data.personal_store import (
    MemoryPersonalStore,
    PersonalStore,
    PostgresPersonalStore,
    UnavailablePersonalStore,
)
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
    personal_store: PersonalStore | None = None,
    action_store: ActionStore | None = None,
    news_source: NewsSource | None = None,
    check_feeds: Mapping[models.DataSource, Any] | None = None,
    listing: Listing | None = None,
    gap_watch: GapWatch | None = None,
    sources: WorkspaceSources | None = None,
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
        market = SyntheticMarket(seed)
        # Futures and options of the simulated exchange are listed by rule as time passes.
        listing = Listing(master, market)
        listing.roll(clock())
        feeds = {models.DataSource.SYNTHETIC: SyntheticFeed(master, market, clock=clock)}
        if os.environ.get("AADHI_DATA_COINDCX_ENABLED", "").strip().lower() == "true":
            # Off unless switched on. Its prices are served only to callers holding the
            # internal scope (entitlements.py), whatever this switch says.
            exchange_feed = CoinDCXFeed(
                [i for i in master.all() if i.venue == COINDCX], clock=clock
            )
            feeds[models.DataSource.EXCHANGE_PUBLIC_INTERNAL] = exchange_feed
    database = (
        database_from_env(SERVICE)
        if registry is None or personal_store is None or action_store is None
        else None
    )
    registry = registry or _default_registry(database)
    own_store = personal_store is None
    if personal_store is None:
        personal_store = _default_personal_store(database)
    # No second source is set up by default: the simulated market has only one, and the
    # exchange connector has no lawful free second source yet (decision record 0039).
    service = MarketService(
        master, feeds, monitor, registry=registry, check_feeds=check_feeds, listing=listing,
        clock=clock,
    )  # fmt: skip

    personal = PersonalService(service, personal_store, clock=clock)
    if action_store is None:
        action_store = _default_action_store(database)
    actions = CorporateActions(service, action_store, clock=clock)
    own_news: GdeltNews | None = None
    if (
        news_source is None
        and os.environ.get("AADHI_DATA_NEWS_ENABLED", "").strip().lower() == "true"
    ):
        # Off unless switched on: it is the one part of this service that shows text
        # written by third parties.
        news_source = own_news = GdeltNews(clock=clock)
    news = NewsService(service, news_source, clock=clock)
    own_watch = gap_watch is None
    if gap_watch is None:
        # Off unless switched on. Shown only to callers holding the internal scope.
        switched_on = (
            os.environ.get("AADHI_DATA_PRICE_GAP_WATCH_ENABLED", "").strip().lower() == "true"
        )
        gap_watch = GapWatch(
            {COINDCX: exchange_feed} if exchange_feed is not None and switched_on else {},
            PostgresWatchStore(database) if database is not None else MemoryWatchStore(),
            clock=clock,
        )
    verifier = token_verifier or verifier_from_env()
    if sources is None:
        sources = workspace_sources(ServiceTokenClient.from_env(SERVICE), verifier)
    evaluator = AlertEvaluator(service, personal_store, sources=sources, clock=clock)

    async def feeds_ready() -> bool:
        # An exchange being down must not take the simulated market out of service: its
        # quotes go stale and say so. Readiness follows the synthetic feed.
        synthetic = feeds.get(models.DataSource.SYNTHETIC)
        return synthetic is None or await synthetic.health()

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[
            build_router(service),
            build_personal_router(personal),
            build_actions_router(actions),
            build_news_router(news),
            build_gap_watch_router(gap_watch),
        ],
        token_verifier=verifier,
        readiness_checks={"instruments": _has(master), "feeds": feeds_ready},
    )
    service.measure_in(app.state.metrics)
    if own_news is not None:
        app.router.on_shutdown.append(own_news.aclose)
    if own_watch and gap_watch.on:
        _run_with_app(app, gap_watch)
    if exchange_feed is not None:
        app.router.on_shutdown.append(exchange_feed.aclose)
    closer = getattr(registry, "close", None)
    if closer is not None:
        app.router.on_shutdown.append(closer)
    if own_store:
        # A store passed in belongs to the caller (a test), which checks alerts itself.
        attach_relay(app, relay_from_env(SERVICE, database, table=OutboxTable()))
        _run_with_app(app, evaluator)
    app.state.market = service
    app.state.personal = personal
    app.state.alert_evaluator = evaluator
    app.state.event_sink = sink
    return app


def _production() -> bool:
    return os.environ.get("AADHI_ENV", "development") == "production"


def _default_registry(database: Database | None) -> Registry:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it: memory in development; in
    production registration is refused, and everything else the service does still works."""
    if database is not None:
        return PostgresRegistry(database)
    return UnavailableRegistry() if _production() else MemoryRegistry()


def _default_personal_store(database: Database | None) -> PersonalStore:
    """Watchlists and alerts follow the same rule as the registry."""
    if database is not None:
        return PostgresPersonalStore(database)
    store: PersonalStore = UnavailablePersonalStore() if _production() else MemoryPersonalStore()
    return store


def _default_action_store(database: Database | None) -> ActionStore:
    if database is not None:
        return PostgresActionStore(database)
    store: ActionStore = UnavailableActionStore() if _production() else MemoryActionStore()
    return store


def _run_with_app(app: FastAPI, evaluator: AlertEvaluator | GapWatch) -> None:
    """Check alerts, or look for price gaps, for as long as the app runs. Several processes may do so together."""
    tasks: list[asyncio.Task[None]] = []

    async def start() -> None:
        tasks.append(asyncio.create_task(evaluator.run_forever()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)


def _has(master: InstrumentMaster) -> ReadinessCheck:
    async def check() -> bool:
        return len(master) > 0

    return check


app = create_app()
