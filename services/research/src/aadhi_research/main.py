"""Entry point of the research service: ``uvicorn aadhi_research.main:app``."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import FastAPI

from aadhi_research import __version__
from aadhi_research.backtest import api as backtest_api
from aadhi_research.backtest import confined
from aadhi_research.backtest.data import HttpMarketData, MarketData, UnavailableMarketData
from aadhi_research.backtest.evaluation import EvaluationService
from aadhi_research.backtest.service import BacktestService
from aadhi_research.guided.api import build_router as build_guided_router
from aadhi_research.guided.autopilot import Autopilot, Monitor, next_check
from aadhi_research.guided.ports import (
    GuidedStore,
    HttpInstrumentFinder,
    InMemoryGuidedStore,
    InstrumentFinder,
    PostgresGuidedStore,
    UnavailableFinder,
    UnavailableGuidedStore,
)
from aadhi_research.guided.service import GuidedStartService
from aadhi_research.guided.worker import attach_checker
from aadhi_research.strategy import api as strategy_api
from aadhi_research.strategy.grid_range import GridRangeService
from aadhi_research.strategy.grid_range import build_router as build_grid_range_router
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.signing import HttpVersionSigner, NoVersionSigner, VersionSigner
from aadhi_research.strategy.store import (
    InMemoryResearchStore,
    ResearchStore,
    UnavailableResearchStore,
)
from aadhi_research.voro.api import build_router as build_voro_router
from aadhi_research.voro.arbitrage import ArbitrageService, HttpQuoteFeed
from aadhi_research.voro.arbitrage import build_router as build_arbitrage_router
from aadhi_research.voro.calibration import (
    CalibrationService,
    CalibrationStore,
    InMemoryCalibrationStore,
    PostgresCalibrationStore,
)
from aadhi_research.voro.calibration import build_router as build_calibration_router
from aadhi_research.voro.context_api import EventFeed, HttpEventFeed, MarketContextService
from aadhi_research.voro.context_api import build_router as build_context_router
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import (
    AccountPort,
    CandidateStore,
    HttpAccountPort,
    HttpMarketPort,
    HttpPassportPort,
    InMemoryCandidateStore,
    MarketPort,
    UnconfiguredPassport,
)
from aadhi_research.voro.releases import (
    PostgresReleaseStore,
    ReleaseService,
    ReleaseStore,
)
from aadhi_research.voro.releases import build_router as build_release_router
from aadhi_research.voro.service import VoroService
from aadhi_research.voro.signals import SignalService, TradeEvidence
from aadhi_research.voro.signals import build_router as build_signal_router

SERVICE = "research"
OUTBOX = OutboxTable(topic_column="topic")
_LOCAL_ENVIRONMENTS = {"development", "test"}
PASSPORT_URL_ENV = "AADHI_PASSPORT_URL"
DATA_URL_ENV = "AADHI_DATA_SERVICE_URL"
DEFAULT_DATA_URL = "http://data:8000"
LEDGER_URL_ENV = "AADHI_LEDGER_URL"
DEFAULT_LEDGER_URL = "http://ledger:8000"


def store_from_env() -> CandidateStore | None:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it, memory in development and
    tests only; anywhere else there is no store and the service refuses work rather than
    keep candidates it would lose at the next restart."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresCandidateStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return InMemoryCandidateStore()
    return None


def passport_from_env() -> tuple[HttpPassportPort | UnconfiguredPassport, httpx.AsyncClient | None]:
    """The Passport service at ``AADHI_PASSPORT_URL``, called with this service's own token
    (``AADHI_CONTROL_URL`` and ``AADHI_SERVICE_SECRET``). If any of the three is missing
    VORO has nobody to sign for it and refuses every submission."""
    url = os.environ.get(PASSPORT_URL_ENV, "").strip()
    tokens = ServiceTokenClient.from_env(SERVICE)
    if not url or tokens is None:
        return UnconfiguredPassport(), None
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpPassportPort(client, tokens.token_for), client


def version_signer_from_env() -> tuple[VersionSigner | None, httpx.AsyncClient | None]:
    """Who signs strategy versions: the Passport service, called with this service's own token.
    In development and tests of this service alone there may be none, and then nothing is
    signed. A deployed service without one saves no version and tests none."""
    url = os.environ.get(PASSPORT_URL_ENV, "").strip()
    tokens = ServiceTokenClient.from_env(SERVICE)
    if not url or tokens is None:
        local = os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS
        return (None if local else NoVersionSigner()), None
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpVersionSigner(client, tokens.token_for), client


def market_from_env() -> tuple[MarketPort | None, httpx.AsyncClient | None]:
    """The market data service, read with this service's own token. It is connected
    whenever this service has an identity (``AADHI_CONTROL_URL``, ``AADHI_SERVICE_SECRET``),
    at ``AADHI_DATA_SERVICE_URL`` or the default address. VORO then prices every candidate
    against the quote served there. Without an identity, as in a unit test, VORO uses the
    quote sent with the candidate."""
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is None:
        return None, None
    url = os.environ.get(DATA_URL_ENV, "").strip() or DEFAULT_DATA_URL
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpMarketPort(client, tokens.token_for), client


def accounts_from_env() -> tuple[AccountPort | None, httpx.AsyncClient | None]:
    """The ledger, asked what an account settles in, at ``AADHI_LEDGER_URL`` or the default
    address. Connected whenever this service has an identity, like the market data service."""
    tokens = ServiceTokenClient.from_env(SERVICE)
    if tokens is None:
        return None, None
    url = os.environ.get(LEDGER_URL_ENV, "").strip() or DEFAULT_LEDGER_URL
    client = httpx.AsyncClient(base_url=url, timeout=3.0)
    return HttpAccountPort(client, tokens.token_for), client


def research_store_from_env(candidate_store: CandidateStore | None = None) -> ResearchStore:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set, on the connection pool VORO already
    opened when there is one. Without it, memory in development and tests only; anywhere
    else the store refuses every call rather than keep work it would lose at a restart."""
    if isinstance(candidate_store, PostgresCandidateStore):
        return PostgresResearchStore(candidate_store.database)
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresResearchStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return InMemoryResearchStore()
    return UnavailableResearchStore()


def backtest_market_from_env() -> MarketData:
    """Prices for backtests, read from the data service with the caller's own token. The
    address is ``AADHI_DATA_SERVICE_URL``. Without it a deployed service uses the default
    address; in development and tests there is no data service and a backtest fails closed."""
    url = os.environ.get(DATA_URL_ENV, "").strip()
    if not url and os.environ.get("AADHI_ENV", "development") not in _LOCAL_ENVIRONMENTS:
        url = DEFAULT_DATA_URL
    return HttpMarketData(url) if url else UnavailableMarketData()


def guided_finder_from_env() -> InstrumentFinder:
    """Where a guided start finds its instruments: the data service, as for backtests."""
    url = os.environ.get(DATA_URL_ENV, "").strip()
    if not url and os.environ.get("AADHI_ENV", "development") not in _LOCAL_ENVIRONMENTS:
        url = DEFAULT_DATA_URL
    return HttpInstrumentFinder(url) if url else UnavailableFinder()


def guided_store_for(research_store: ResearchStore) -> GuidedStore:
    """Guided starts are kept where strategies and backtests are."""
    if isinstance(research_store, PostgresResearchStore):
        return PostgresGuidedStore(research_store.database, next_check)
    if isinstance(research_store, InMemoryResearchStore):
        return InMemoryGuidedStore(next_check)
    return UnavailableGuidedStore()


def create_app(
    *,
    voro: VoroService | None = None,
    calibrations: CalibrationService | None = None,
    trade_evidence: TradeEvidence | None = None,
    releases: ReleaseService | None = None,
    arbitrage: ArbitrageService | None = None,
    store: ResearchStore | None = None,
    market: MarketData | None = None,
    events: EventFeed | None = None,
    token_verifier: TokenVerifier | None = None,
    clock: Callable[[], datetime] | None = None,
    guided_instruments: InstrumentFinder | None = None,
    guided_monitor: Monitor | None = None,
    service_token: Callable[[str], Awaitable[str]] | None = None,
    version_signer: VersionSigner | None = None,
) -> FastAPI:
    """Build the app. Routers for the operations in ``packages/contracts/openapi/research.yaml``
    are added here by WP-10, WP-14.

    Without a ``voro`` argument VORO is configured from the environment
    (``store_from_env``, ``passport_from_env``). If it has no store or no Passport service
    it refuses every submission.

    Signals (``voro/signals.py``) take their forecast from the stored trades of gate-passing
    backtests, read from the backtest service here unless ``trade_evidence`` is given.

    Cost learning and the calibration registry (``voro/calibration.py``) are kept in the
    same database as VORO's candidates and read instruments from the same market data
    service.

    Governed model changes (``voro/releases.py``) are kept beside them and signed by the
    same Passport service. VORO asks them which cost schedule version prices a candidate.
    A ``voro`` given from outside is given its ``releases`` by the caller.

    Strategy versions are signed by ``version_signer``, or by the Passport service that
    ``version_signer_from_env`` finds.

    Without a ``store`` strategies and backtests are kept where ``research_store_from_env``
    says. Without a ``market`` prices are read from the data service named by
    ``AADHI_DATA_SERVICE_URL`` (``backtest_market_from_env``).

    The market-context view reads corporate actions and headlines from ``events``. Without
    it they come from the same data service when prices do; with a ``market`` given and no
    ``events``, the view reports both event feeds as unavailable."""
    client: httpx.AsyncClient | None = None
    market_client: httpx.AsyncClient | None = None
    accounts_client: httpx.AsyncClient | None = None
    candidate_store: CandidateStore | None = None
    voro_market: MarketPort | None = None
    configured = voro is not None
    if voro is None:
        candidate_store = store_from_env()
        passport, client = passport_from_env()
        if candidate_store is None:
            passport = UnconfiguredPassport()
        voro_market, market_client = market_from_env()
        accounts, accounts_client = accounts_from_env()
        if releases is None:
            release_store: ReleaseStore | None = None
            calibration_source: CalibrationStore | None = None
            if isinstance(candidate_store, PostgresCandidateStore):
                release_store = PostgresReleaseStore(candidate_store.database)
                calibration_source = PostgresCalibrationStore(candidate_store.database)
            releases = (
                ReleaseService(release_store, calibration_source, passport, clock=clock)
                if clock is not None
                else ReleaseService(release_store, calibration_source, passport)
            )
        voro = VoroService(
            candidate_store or InMemoryCandidateStore(), passport, market=voro_market,
            accounts=accounts, releases=releases,
        )  # fmt: skip
    if releases is None:
        # A VORO given from outside without its registry: nothing can be proposed.
        releases = ReleaseService(None, None, UnconfiguredPassport())
    voro_service = voro
    if calibrations is None:
        # Kept beside VORO's candidates. A deployed service without a database keeps
        # nothing and refuses, as VORO does.
        calibration_store: CalibrationStore | None
        if isinstance(candidate_store, PostgresCandidateStore):
            calibration_store = PostgresCalibrationStore(candidate_store.database)
        elif configured or candidate_store is not None:
            calibration_store = InMemoryCalibrationStore()
        else:
            calibration_store = None
        calibrations = CalibrationService(
            calibration_store, voro_market, **({"clock": clock} if clock is not None else {})
        )

    async def voro_store_ready() -> bool:
        if configured:
            return True
        ping = getattr(candidate_store, "ping", None)
        return candidate_store is not None and (ping is None or bool(await ping()))

    research_store = store or research_store_from_env(candidate_store)
    if arbitrage is None:
        # Quotes come from the data service that serves prices here; the orders behind the
        # failed-leg likelihood are the cost observations kept beside VORO's candidates.
        arbitrage = ArbitrageService(
            HttpQuoteFeed(os.environ.get(DATA_URL_ENV, "").strip() or DEFAULT_DATA_URL)
            if market is None
            else None,
            PostgresCalibrationStore(candidate_store.database)
            if isinstance(candidate_store, PostgresCandidateStore)
            else None,
            clock=clock,
        )
    if guided_instruments is None:
        # The instruments of a guided start come from the data service that serves prices here.
        guided_instruments = guided_finder_from_env() if market is None else UnavailableFinder()
    if market is None:
        market = backtest_market_from_env()
        if events is None and isinstance(market, HttpMarketData):
            events = HttpEventFeed(os.environ.get(DATA_URL_ENV, "").strip() or DEFAULT_DATA_URL)
    options: dict[str, Any] = {"clock": clock} if clock is not None else {}
    signer_client: httpx.AsyncClient | None = None
    if version_signer is None:
        version_signer, signer_client = version_signer_from_env()
    strategies = StrategyService(research_store, signer=version_signer, **options)
    if service_token is None:
        # This service's own identity, when it has one. Only monitoring runs use it.
        own = ServiceTokenClient.from_env(SERVICE)
        service_token = own.token_for if own is not None else None
    backtests = BacktestService(research_store, strategies, market, service_token=service_token, **options)  # fmt: skip
    evaluations = EvaluationService(research_store, strategies, backtests, **options)
    guided_plans = guided_store_for(research_store)
    guided = GuidedStartService(
        guided_plans, research_store, strategies, backtests, guided_instruments, **options
    )
    autopilot = Autopilot(
        guided_plans,
        guided,
        guided_monitor or backtests,
        clock=clock or (lambda: datetime.now(UTC)),
    )
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[
            build_voro_router(voro_service),
            build_calibration_router(calibrations),
            build_release_router(releases),
            build_arbitrage_router(arbitrage),
            build_signal_router(SignalService(voro_service, trade_evidence or backtests)),
            build_context_router(MarketContextService(market, events=events, **options)),
            strategy_api.build_router(strategies),
            build_grid_range_router(GridRangeService(market, **options)),
            backtest_api.build_router(backtests, evaluations),
            build_guided_router(guided, autopilot),
        ],
        readiness_checks={
            "voro_store": voro_store_ready,
            "store": research_store.ping,
            "sandbox": confined.ready,
        },
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.idempotency_exempt_paths = strategy_api.IDEMPOTENCY_EXEMPT
    app.state.voro = voro_service
    app.state.calibrations = calibrations
    app.state.strategies = strategies
    app.state.backtests = backtests
    app.state.evaluations = evaluations
    app.state.guided_plans = guided_plans
    app.state.autopilot = autopilot
    if store is None and isinstance(guided_plans, PostgresGuidedStore):
        # Runs whether or not anybody is signed in. A test that gives a store runs its own rounds.
        attach_checker(app, autopilot)
    for opened in (client, market_client, accounts_client, signer_client):
        if opened is not None:
            app.router.on_shutdown.append(opened.aclose)
    if isinstance(candidate_store, PostgresCandidateStore):
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, candidate_store.database, table=OUTBOX))
    # One pool may serve both stores; it is closed once.
    closing: dict[int, Any] = {}
    for kept in (candidate_store, research_store if store is None else None):
        close = getattr(kept, "close", None)
        if close is not None:
            closing[id(getattr(kept, "database", kept))] = close
    for close in closing.values():
        app.router.on_shutdown.append(close)
    return app


app = create_app()
