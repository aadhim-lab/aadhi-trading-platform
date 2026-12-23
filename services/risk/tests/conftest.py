"""Shared set-up for the risk service tests: the real application on a real PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk.testing import RiskHarness, limits, migrated_database
from aadhi_sdk import testing
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

R = models.Role


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    return migrated_database()


class World:
    """One workspace with one account, an instrument, a policy and the people around it."""

    def __init__(self, harness: RiskHarness, client: TestClient) -> None:
        self.h = harness
        self.client = client
        self.tenant = new_id("tenant")
        self.account = new_id("account")
        self.instrument = harness.market.add()
        harness.portfolio.set(self.account, "1000000")
        self.officer = harness.user(self.tenant, R.RISK_OFFICER)
        self.trader = harness.user(self.tenant, R.TRADER_OPERATOR, account_ids=[self.account])
        self.oms = harness.service(self.tenant)

    def key(self) -> dict[str, str]:
        return self.h.key()

    def set_policy(self, version: int = 0, account: str | None = None, **changes: Any) -> Any:
        return self.client.put(
            f"/v1/risk/policies/{account or self.account}",
            headers=self.officer | self.key() | {"If-Match": f'"{version}"'},
            json=limits(**changes),
        )

    def intent(self, **fields: Any) -> models.OrderIntent:
        base = {"tenant_id": self.tenant, "account_id": self.account, "instrument_id": self.instrument}  # fmt: skip
        return self.h.intent(**(base | fields))

    def reserve(self, intent: models.OrderIntent | None = None, **fields: Any) -> dict[str, Any]:
        response = self.client.post(
            "/internal/v1/risk/reservations",
            headers=self.oms | self.key(),
            json=(intent or self.intent(**fields)).to_wire(),
        )
        assert response.status_code == 200, response.text
        decision: dict[str, Any] = response.json()
        return decision

    def step(self, reservation_id: str, action: str, **body: Any) -> Any:
        return self.client.post(
            f"/internal/v1/risk/reservations/{reservation_id}/{action}",
            headers=self.oms | self.key(),
            json=body,
        )

    def halt(self, scope: str = "ACCOUNT", scope_id: str | None = None, **kwargs: Any) -> Any:
        if scope == "ACCOUNT" and scope_id is None:
            scope_id = self.account
        return self.client.post(
            "/v1/risk/halts",
            headers=kwargs.pop("headers", self.trader) | self.key(),
            json={"scope": scope, "scope_id": scope_id, "reason": "test halt"} | kwargs,
        )

    def sql(self, query: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        """Look at the data as the database superuser, outside the service."""
        with psycopg.connect(self.h.database.admin_dsn, autocommit=True) as conn:
            conn.execute("SET search_path = risk, shared")
            cursor = conn.execute(query, params)  # type: ignore[arg-type]
            return cursor.fetchall() if cursor.description else []


def failed(decision: dict[str, Any]) -> set[str]:
    return {check["check"] for check in decision["checks"] if not check["passed"]}


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[World]:
    harness = RiskHarness(database)
    with TestClient(harness.app, raise_server_exceptions=False) as client:
        yield World(harness, client)
