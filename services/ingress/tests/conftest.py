"""Fixtures for the ingress tests.

Every behaviour test runs twice: on the in-memory store and on a real PostgreSQL (the shared
throwaway server from ``aadhi_sdk.testing``) with the service's migrations and row-level
security. Tenant isolation is not something to test against a stand-in.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress.main import create_app
from aadhi_ingress.pg import MIGRATIONS, PostgresStore
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.store import MemoryStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
ACCOUNT_A1, ACCOUNT_A2, ACCOUNT_B1 = new_id("account"), new_id("account"), new_id("account")
USERS = {
    "alice": (TENANT_A, [ACCOUNT_A1, ACCOUNT_A2]),
    "alice-colleague": (TENANT_A, [ACCOUNT_A2]),
    "bob": (TENANT_B, [ACCOUNT_B1]),
}
SUBJECTS = {name: new_id("user") for name in USERS}


class FakeVerifier:
    """Stands in for the control service's verifier (WP-02). The token text is the user."""

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in USERS:
            raise ApiError.unauthenticated("Token is not valid.")
        tenant, accounts = USERS[token]
        now = int(time.time())
        return models.AccessTokenClaims(
            iss="control", sub=SUBJECTS[token], aud="aadhi", exp=now + 300, iat=now, jti="j",
            tenant_id=tenant, roles=[models.Role.RETAIL_TRADER], account_ids=accounts, mfa=True,
            mode_ceiling=models.ExecutionMode.PAPER, actor_type="USER",
        )  # fmt: skip


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    """A fresh database on this run's throwaway PostgreSQL, with the service's migrations."""
    created = testing.postgres().create_database()
    asyncio.run(migrate(created.service_dsn("ingress"), service="ingress", directory=MIGRATIONS))
    return created


@pytest.fixture(scope="session")
def service_database_url(database: testing.TestDatabase) -> str:
    """Connects as the ingress service's own unprivileged role."""
    return database.service_dsn("ingress")


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest) -> Iterator[dict[str, Any]]:
    """An ingress app on the chosen store, resolving instruments through a real data app."""
    verifier = FakeVerifier()
    data_app = create_data_app(token_verifier=verifier)
    resolver = DataServiceResolver(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=data_app), base_url="http://data")
    )
    store: Any
    if request.param == "postgres":
        created = request.getfixturevalue("database")
        with psycopg.connect(created.admin_dsn, autocommit=True) as conn:
            conn.execute(
                "TRUNCATE ingress.upload_sessions, ingress.outbox, ingress.event_sequences, ingress.idempotency_keys, "
                "ingress.trades, ingress.row_trades, ingress.import_rows, ingress.imports"
            )
        store = PostgresStore(Database(created.service_dsn("ingress"), service="ingress"))
    else:
        store = MemoryStore()
    app = create_app(token_verifier=verifier, store=store, resolver=resolver)
    with TestClient(app) as client:

        def trades(tenant: str, account: str) -> list[models.ImportedTrade]:
            async def read() -> list[models.ImportedTrade]:
                async with store.transaction(tenant) as tx:
                    return await tx.list_trades(account)  # type: ignore[no-any-return]

            return client.portal.call(read)  # type: ignore[union-attr,no-any-return]

        def events(tenant: str) -> list[models.EventEnvelope]:
            async def read() -> list[models.EventEnvelope]:
                async with store.transaction(tenant) as tx:
                    return await tx.list_events()  # type: ignore[no-any-return]

            return client.portal.call(read)  # type: ignore[union-attr,no-any-return]

        yield {
            "client": client, "store": store, "kind": request.param, "data_app": data_app,
            "trades": trades, "events": events,
        }  # fmt: skip
