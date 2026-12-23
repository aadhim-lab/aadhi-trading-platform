"""Shared fixtures: a controllable clock, a stand-in token verifier and a built app."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from aadhi_contracts import models
from aadhi_data.entitlements import EXCHANGE_INTERNAL_SCOPE
from aadhi_data.instruments import InstrumentMaster, load_seed
from aadhi_data.registry import MIGRATIONS
from aadhi_sdk import testing
from aadhi_sdk.db import migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

TENANT = new_id("tenant")
OTHER_TENANT = new_id("tenant")
USER = new_id("user")
COLLEAGUE = new_id("user")


class FakeClock:
    """A clock that moves only when told to. Starts on a Wednesday inside the SIM session."""

    def __init__(self, start: datetime = datetime(2026, 12, 23, 6, 0, 30, tzinfo=UTC)) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class FakeVerifier:
    """Stands in for the control service's verifier (WP-02). The token text picks the claims."""

    async def verify(self, token: str) -> models.AccessTokenClaims:
        scopes = {
            "trader": [],
            "tester": [EXCHANGE_INTERNAL_SCOPE],
            "stranger": [],
            "colleague": [],
        }
        if token not in scopes:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        return models.AccessTokenClaims(
            iss="control", sub=COLLEAGUE if token == "colleague" else USER, aud="aadhi", exp=now + 300, iat=now, jti="j",
            tenant_id=OTHER_TENANT if token == "stranger" else TENANT, roles=[models.Role.RETAIL_TRADER], scopes=scopes[token], mfa=True,
            mode_ceiling=models.ExecutionMode.PAPER, actor_type="USER",
        )  # fmt: skip


@pytest.fixture
def trader() -> dict[str, str]:
    """A signed-in user with no special scope."""
    return {"Authorization": "Bearer trader"}


@pytest.fixture
def tester() -> dict[str, str]:
    """One of our own testers, allowed to see exchange prices."""
    return {"Authorization": "Bearer tester"}


@pytest.fixture
def stranger() -> dict[str, str]:
    """A signed-in user of a different tenant."""
    return {"Authorization": "Bearer stranger"}


@pytest.fixture
def colleague() -> dict[str, str]:
    """Another signed-in user of the trader's own tenant."""
    return {"Authorization": "Bearer colleague"}


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    """One PostgreSQL database with the data service's migrations, for the whole run."""
    created = testing.postgres().create_database()
    asyncio.run(migrate(created.service_dsn("data"), service="data", directory=MIGRATIONS))
    return created


@pytest.fixture
def tenants() -> tuple[str, str]:
    return TENANT, OTHER_TENANT


@pytest.fixture
def verifier() -> FakeVerifier:
    return FakeVerifier()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(scope="session")
def master() -> InstrumentMaster:
    return load_seed()
