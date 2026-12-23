"""Entry point of the assistant service: ``uvicorn aadhi_assistant.main:app``."""

from __future__ import annotations

import os
from collections.abc import Mapping

import httpx
from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.errors import ApiError
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import verifier_from_env
from fastapi import FastAPI

from aadhi_assistant import __version__
from aadhi_assistant.api import build_router
from aadhi_assistant.evidence import clients_from_env
from aadhi_assistant.pg import PostgresStore
from aadhi_assistant.providers import Provider, provider_for
from aadhi_assistant.service import AssistantService
from aadhi_assistant.settings import GatewaySettings
from aadhi_assistant.store import MemoryStore, Store

SERVICE = "assistant"
_LOCAL_ENVIRONMENTS = {"development", "test"}


def store_from_env() -> Store | None:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it, memory in development and
    tests only: anywhere else there is no store, because a budget kept in memory would be
    forgotten at the next restart."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return MemoryStore()
    return None


def create_app(
    *,
    store: Store | None = None,
    provider: Provider | None = None,
    clients: Mapping[str, httpx.AsyncClient] | None = None,
    settings: GatewaySettings | None = None,
    token_verifier: TokenVerifier | None = None,
) -> FastAPI:
    """Build the app. Arguments left out come from the environment. With no store outside
    development the service is not ready and refuses every run."""
    settings = settings or GatewaySettings.from_env()
    own_clients = clients is None
    readable = clients if clients is not None else clients_from_env()
    kept = store if store is not None else store_from_env()
    service = AssistantService(
        kept if kept is not None else _NoStore(),
        provider or provider_for(settings),
        readable,
        settings,
    )

    async def store_ready() -> bool:
        ping = getattr(kept, "ping", None)
        return kept is not None and (ping is None or bool(await ping()))

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        readiness_checks={"store": store_ready},
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.assistant = service
    if own_clients:
        for client in readable.values():
            app.router.on_shutdown.append(client.aclose)
    close = getattr(kept, "close", None)
    if close is not None and store is None:
        app.router.on_shutdown.append(close)
    return app


class _NoStore(MemoryStore):
    """Production without a database: nothing can be kept, so nothing is started."""

    async def find(self, tenant_id: str, idempotency_key: str, request_hash: str) -> None:
        raise ApiError.dependency_unavailable("The database")

    async def get(self, tenant_id: str, run_id: str) -> None:
        raise ApiError.dependency_unavailable("The database")


app = create_app()
