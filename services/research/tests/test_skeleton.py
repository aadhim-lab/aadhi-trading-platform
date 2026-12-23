"""Foundation checks for the research service. WP-10, WP-14 adds the behaviour tests."""

from __future__ import annotations

from aadhi_contracts import operations
from aadhi_research.main import SERVICE, create_app
from aadhi_sdk import conformance
from fastapi.testclient import TestClient


def test_service_starts_and_reports_health() -> None:
    client = TestClient(create_app())
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/readyz").status_code == 200
    assert client.get("/version").json()["live_trading_enabled"] is False


def test_service_serves_nothing_outside_its_contract() -> None:
    app = create_app()
    assert conformance.unexpected_routes(app, SERVICE) == set()
    owned = operations.owned_by(SERVICE)
    assert owned, "every service owns at least one contract operation"
    implemented = conformance.implemented_operations(app, SERVICE)
    assert set(implemented) <= set(owned)
