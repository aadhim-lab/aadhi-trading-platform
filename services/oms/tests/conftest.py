"""Shared set-up for the order manager tests: the real order manager, risk service and
Passport on a real PostgreSQL, with the simulated venue."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from aadhi_oms.testing import OmsHarness, migrated_database
from aadhi_sdk import testing


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    return migrated_database()


class World:
    """One tenant, one funded account, one instrument and a trader."""

    def __init__(self, harness: OmsHarness, **limit_changes: Any) -> None:
        self.h = harness
        self.tenant, self.account, self.instrument = harness.open(**limit_changes)
        self.trader = harness.user(self.tenant, account=self.account)

    def submit(self, **fields: Any) -> dict[str, Any]:
        response = self.h.client.post(
            "/v1/orders", headers=self.trader | self.h.key(),
            json=self.h.request(self.account, self.instrument, **fields),
        )  # fmt: skip
        assert response.status_code == 202, response.text
        order: dict[str, Any] = response.json()
        return order

    def get(self, order_id: str) -> dict[str, Any]:
        response = self.h.client.get(f"/v1/orders/{order_id}", headers=self.trader)
        assert response.status_code == 200, response.text
        order: dict[str, Any] = response.json()
        return order

    def act(self, order_id: str, action: str, **body: Any) -> Any:
        return self.h.client.post(
            f"/v1/orders/{order_id}/{action}", headers=self.trader | self.h.key(),
            json=body if action == "replace" else None,
        )  # fmt: skip

    def held(self) -> list[dict[str, Any]]:
        """What the risk service holds for the account right now."""
        with psycopg.connect(self.h.risk.database.admin_dsn, row_factory=psycopg.rows.dict_row) as conn:  # fmt: skip
            return conn.execute(
                "SELECT status, remaining_quantity FROM risk.reservations WHERE account_id = %s "
                "AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN') ORDER BY created_at",
                [self.account],
            ).fetchall()

    def position(self) -> Any:
        with psycopg.connect(self.h.risk.database.admin_dsn, row_factory=psycopg.rows.dict_row) as conn:  # fmt: skip
            row = conn.execute(
                "SELECT quantity FROM risk.positions WHERE account_id = %s AND instrument_id = %s",
                [self.account, self.instrument],
            ).fetchone()
            return row["quantity"] if row else 0

    def timeline(self, order: dict[str, Any]) -> list[str]:
        events = self.h.timeline(self.tenant, order["intent"]["decision_id"])
        return [f"{kind}:{payload.get('state') or payload.get('decision_code') or payload.get('outcome') or ''}".rstrip(":") for kind, payload in events]  # fmt: skip


@pytest.fixture
def harness(database: testing.TestDatabase) -> Iterator[OmsHarness]:
    h = OmsHarness(database)
    yield h
    h.to_risk.down = h.to_passport.down = False
    h.pump()  # leave nothing waiting for the next test's services
    h.close()


@pytest.fixture
def world(harness: OmsHarness) -> World:
    return World(harness)
