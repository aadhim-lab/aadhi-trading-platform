"""The control service starts, reports its health honestly and serves exactly its contract."""

from __future__ import annotations

import pytest
from aadhi_contracts import models, operations
from aadhi_control.main import SERVICE, create_app
from aadhi_sdk import conformance
from fastapi.testclient import TestClient

from .conftest import World


def test_service_starts_and_reports_health() -> None:
    client = TestClient(create_app())
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/version").json()["live_trading_enabled"] is False


@pytest.mark.req("V3-13.01")
def test_service_serves_every_beta_operation_and_nothing_outside_its_contract() -> None:
    app = create_app()
    conformance.assert_implements(app, SERVICE, phase="beta")
    assert conformance.unexpected_routes(app, SERVICE) == set()
    assert operations.owned_by(SERVICE)


@pytest.mark.req("V3-05.09")
def test_without_a_database_the_service_is_not_ready_and_allows_nothing() -> None:
    """Fail closed: no database means 503, never an answer made up without one."""
    client = TestClient(create_app(), raise_server_exceptions=False)
    assert client.get("/readyz").status_code == 503
    response = client.post("/v1/auth/sign-in", json={"email": "a@example.com", "password": "x"})
    assert response.status_code == 503
    assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE"


def test_with_a_database_the_service_is_ready(world: World) -> None:
    assert world.client.get("/readyz").json()["checks"] == {"database": True}


@pytest.mark.req("V3-06.01")
def test_brand_and_keys_are_public_and_complete(world: World) -> None:
    brand = models.Brand.model_validate(world.client.get("/v1/brand").json())
    assert brand.domain and brand.product_name
    keys = models.Jwks.model_validate(world.client.get("/v1/auth/jwks").json())
    assert len(keys.keys) == 1 and keys.keys[0].alg == "EdDSA"
    assert "d" not in world.client.get("/v1/auth/jwks").json()["keys"][0], "never a private key"


@pytest.mark.req("V3-16.01", "V3-05.09")
def test_in_production_missing_secrets_are_never_replaced_by_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No development key ever signs a production token: without its secrets the service
    starts, says it is not ready and publishes and issues nothing."""
    from aadhi_control.settings import Settings

    for name in ("AADHI_CONTROL_SIGNING_KEY", "AADHI_CONTROL_DATA_KEY", "AADHI_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AADHI_ENV", "production")
    production = Settings.from_env()
    assert production.signing_key is None and production.data_key is None
    assert production.public_keys == ()
    client = TestClient(create_app(production), raise_server_exceptions=False)
    assert client.get("/readyz").status_code == 503
    assert client.get("/v1/auth/jwks").status_code == 503
    assert client.get("/v1/me", headers={"Authorization": "Bearer x.y.z"}).status_code == 401
    monkeypatch.setenv("AADHI_ENV", "development")
    assert Settings.from_env().signing_key is not None
