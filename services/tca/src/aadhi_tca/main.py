"""Entry point of the tca service: ``uvicorn aadhi_tca.main:app``."""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.errors import ApiError
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import verifier_from_env
from fastapi import FastAPI

from aadhi_tca import __version__
from aadhi_tca.api import build_router
from aadhi_tca.ports import DataServiceMarket, Market
from aadhi_tca.service import TcaService
from aadhi_tca.store import MemoryStore, TcaStore, Tx

SERVICE = "tca"


def secret(name: str) -> str | None:
    """A setting that may be secret: the content of the file named by ``<name>_FILE`` (how
    the server passes secrets), otherwise the environment variable. Never defaulted."""
    file = os.environ.get(f"{name}_FILE", "").strip()
    if file:
        return Path(file).read_text(encoding="utf-8").strip() or None
    return os.environ.get(name, "").strip() or None


class _UnavailableStore:
    """No database is configured. Every request is refused and the service is not ready."""

    def transaction(self, tenant_id: str) -> AbstractAsyncContextManager[Tx]:
        raise ApiError.dependency_unavailable("The cost analysis store")

    async def ready(self) -> bool:
        return False


def _default_store() -> TcaStore:
    """PostgreSQL when configured. Without it: memory in development, and in production a
    store that refuses everything."""
    url = secret("AADHI_DATABASE_URL") or secret("AADHI_TCA_DATABASE_URL")
    if url:
        from aadhi_tca.pg import PostgresStore

        return PostgresStore(url)
    if os.environ.get("AADHI_ENV", "development") == "production":
        return _UnavailableStore()
    return MemoryStore()


def create_app(
    *,
    token_verifier: TokenVerifier | None = None,
    store: TcaStore | None = None,
    market: Market | None = None,
) -> FastAPI:
    """Build the app. Everything it depends on can be passed in, which is how tests run it."""
    store = store or _default_store()
    if market is None:
        base_url = os.environ.get("AADHI_DATA_SERVICE_URL", "http://data:8000")
        market = DataServiceMarket(httpx.AsyncClient(base_url=base_url, timeout=5.0))
    service = TcaService(store, market)
    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        token_verifier=token_verifier or verifier_from_env(),
        readiness_checks={"store": store.ready},
    )
    app.state.tca = service
    app.state.store = store
    opener, closer = getattr(store, "open", None), getattr(store, "close", None)
    if opener is not None and closer is not None:
        app.router.on_startup.append(opener)
        app.router.on_shutdown.append(closer)
    return app


app = create_app()
