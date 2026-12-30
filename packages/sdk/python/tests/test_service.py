"""The shared service factory. Evidence for V3-13.01 (structured errors, idempotency keys,
request IDs, token-derived tenant) and AT-01."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from aadhi_contracts import models, operations
from aadhi_sdk import conformance, safety
from aadhi_sdk.auth import CurrentPrincipal, Principal, current_principal, require_roles
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.service import create_service, request_id, trace_id
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-13.01"), pytest.mark.at("AT-01")]

TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
IDEMPOTENCY = "test-request-000000000001"


class FakeVerifier:
    """Stands in for the control service's verifier (WP-02). Token text selects the claims."""

    async def verify(self, token: str) -> models.AccessTokenClaims:
        table = {
            "trader-a": (TENANT_A, [models.Role.RETAIL_TRADER], True),
            "risk-b": (TENANT_B, [models.Role.RISK_OFFICER], True),
            "risk-b-no-mfa": (TENANT_B, [models.Role.RISK_OFFICER], False),
        }
        if token not in table:
            raise ApiError.unauthenticated("Token is not valid.")
        tenant, roles, mfa = table[token]
        now = int(time.time())
        return models.AccessTokenClaims(
            iss="control", sub=new_id("user"), aud="aadhi", exp=now + 300, iat=now, jti="j",
            tenant_id=tenant, roles=roles, mfa=mfa, mode_ceiling=models.ExecutionMode.PAPER, actor_type="USER",
        )  # fmt: skip


def build(verifier: FakeVerifier | None = FakeVerifier()) -> TestClient:  # noqa: B008
    router = APIRouter()

    @router.get("/v1/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str]:
        return {"tenant_id": principal.tenant_id}

    @router.post("/v1/risk/halts")
    async def halt(
        body: models.HaltCreate,
        principal: Principal = Depends(require_roles(models.Role.RISK_OFFICER)),  # noqa: B008
    ) -> dict[str, str]:
        return {"tenant_id": principal.tenant_id, "scope": body.scope.value}

    @router.post("/v1/orders")
    async def order(body: models.OrderRequest, principal: CurrentPrincipal) -> dict[str, str]:
        safety.assert_simulated_mode(models.ExecutionMode.AUTONOMOUS)
        return {}

    @router.get("/v1/boom")
    async def boom() -> None:
        raise RuntimeError("secret detail that must not leak")

    async def failing_check() -> bool:
        return False

    app = create_service(
        "risk", routers=[router], token_verifier=verifier, configure_logging=False,
        readiness_checks={"database": failing_check},
    )  # fmt: skip
    return TestClient(app, raise_server_exceptions=False)


def problem(response) -> models.Problem:  # type: ignore[no-untyped-def]
    assert response.headers["content-type"].startswith("application/problem+json")
    return models.Problem.model_validate(response.json())


def test_health_version_and_readiness() -> None:
    client = build()
    assert client.get("/healthz").json() == {"status": "ok", "service": "risk"}
    version = client.get("/version").json()
    assert version["live_trading_enabled"] is False
    ready = client.get("/readyz")
    assert ready.status_code == 503 and ready.json()["checks"] == {"database": False}


def test_protected_endpoints_fail_closed_without_a_verifier_or_token() -> None:
    assert problem(build(verifier=None).get("/v1/whoami")).code is models.ErrorCode.UNAUTHENTICATED
    client = build()
    for headers in [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer nope"}]:
        response = client.get("/v1/whoami", headers=headers)
        assert response.status_code == 401
        assert problem(response).code is models.ErrorCode.UNAUTHENTICATED


def test_tenant_comes_from_the_token_and_cannot_be_overridden_by_the_request() -> None:
    client = build()
    response = client.get(
        "/v1/whoami", params={"tenant_id": TENANT_B},
        headers={"Authorization": "Bearer trader-a", "X-Tenant-Id": TENANT_B},
    )  # fmt: skip
    assert response.json() == {"tenant_id": TENANT_A}


def test_roles_and_mfa_are_enforced() -> None:
    client = build()
    body = {"scope": "TENANT", "reason": "drill"}
    headers = {"Idempotency-Key": IDEMPOTENCY}
    denied = client.post(
        "/v1/risk/halts", json=body, headers={**headers, "Authorization": "Bearer trader-a"}
    )
    assert denied.status_code == 403 and problem(denied).code is models.ErrorCode.FORBIDDEN
    no_mfa = client.post(
        "/v1/risk/halts", json=body, headers={**headers, "Authorization": "Bearer risk-b-no-mfa"}
    )
    assert problem(no_mfa).code is models.ErrorCode.MFA_REQUIRED
    ok = client.post(
        "/v1/risk/halts", json=body, headers={**headers, "Authorization": "Bearer risk-b"}
    )
    assert ok.status_code == 200 and ok.json()["tenant_id"] == TENANT_B


def test_changes_need_an_idempotency_key() -> None:
    client = build()
    auth = {"Authorization": "Bearer risk-b"}
    body = {"scope": "TENANT", "reason": "drill"}
    for headers in [
        auth,
        {**auth, "Idempotency-Key": "short"},
        {**auth, "Idempotency-Key": "bad key!!!!!!!!!!!!!"},
    ]:
        response = client.post("/v1/risk/halts", json=body, headers=headers)
        assert response.status_code == 400
        assert problem(response).code is models.ErrorCode.IDEMPOTENCY_KEY_REQUIRED


def test_validation_errors_are_structured_and_request_bodies_cannot_carry_a_tenant() -> None:
    client = build()
    headers = {"Authorization": "Bearer risk-b", "Idempotency-Key": IDEMPOTENCY}
    response = client.post(
        "/v1/risk/halts",
        json={"scope": "TENANT", "reason": "x", "tenant_id": TENANT_A},
        headers=headers,
    )
    assert response.status_code == 422
    body = problem(response)
    assert body.code is models.ErrorCode.VALIDATION_FAILED
    assert body.errors and any("tenant_id" in e.field for e in body.errors)


def test_floats_are_refused_at_the_api_boundary() -> None:
    client = build()
    order = {
        "account_id": new_id("account"), "instrument_id": new_id("instrument"), "side": "BUY",
        "type": "LIMIT", "quantity": 10.5, "limit_price": "100.05", "time_in_force": "DAY",
        "client_order_id": "client-0001",
    }  # fmt: skip
    headers = {"Authorization": "Bearer trader-a", "Idempotency-Key": IDEMPOTENCY}
    response = client.post("/v1/orders", json=order, headers=headers)
    assert response.status_code == 422
    assert any("quantity" in e.field for e in problem(response).errors or [])


def test_live_modes_are_refused() -> None:
    client = build()
    order = {
        "account_id": new_id("account"), "instrument_id": new_id("instrument"), "side": "BUY",
        "type": "MARKET", "quantity": "10", "time_in_force": "DAY", "client_order_id": "client-0001",
    }  # fmt: skip
    headers = {"Authorization": "Bearer trader-a", "Idempotency-Key": IDEMPOTENCY}
    response = client.post("/v1/orders", json=order, headers=headers)
    assert response.status_code == 403
    assert problem(response).code is models.ErrorCode.LIVE_TRADING_DISABLED


def test_the_live_trading_lock_is_a_constant_not_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    monkeypatch.setenv("AADHI_LIVE_TRADING_ENABLED", "1")
    assert safety.LIVE_TRADING_ENABLED is False
    safety.assert_simulated_mode("PAPER")
    safety.assert_simulated_mode(models.ExecutionMode.RESEARCH)
    for mode in ("ASSISTED", "AUTONOMOUS"):
        with pytest.raises(ApiError) as caught:
            safety.assert_simulated_mode(mode)
        assert caught.value.code is models.ErrorCode.LIVE_TRADING_DISABLED
    safety.assert_execution_venue_allowed("PAPER")
    for venue in ("ZERODHA", "COINDCX", "BINANCE", "paper"):
        with pytest.raises(ApiError):
            safety.assert_execution_venue_allowed(venue)


def test_unhandled_errors_do_not_leak_details_and_carry_trace_ids() -> None:
    client = build()
    trace = "0af7651916cd43dd8448eb211c80319c"
    response = client.get(
        "/v1/boom",
        headers={"X-Request-Id": "req-123", "traceparent": f"00-{trace}-b7ad6b7169203331-01"},
    )
    assert response.status_code == 500
    body = problem(response)
    assert body.code is models.ErrorCode.INTERNAL and body.trace_id == trace
    assert "secret" not in response.text
    assert response.headers["X-Request-Id"] == "req-123"
    assert response.headers["X-Aadhi-Simulated"] == "true"
    missing = client.get("/v1/nothing-here")
    assert missing.status_code == 404 and problem(missing).code is models.ErrorCode.NOT_FOUND


@pytest.mark.req("V3-15.01")
def test_the_request_log_never_shows_what_a_caller_typed_into_an_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="aadhi.risk")
    client, order = build(), new_id("order")
    typed = ["correct horse battery staple", "Zr8-Qm2_xV7tLk0pYw3sNd6aHc9uJf4bGe1i", "a" * 40]
    client.get(f"/v1/orders/{order}/cancel")
    for secret in typed:
        client.get(f"/v1/orders/{secret}", params={"account_id": secret})
    logged = str([vars(r) for r in caplog.records if r.name == "aadhi.risk"])
    assert f"/v1/orders/{order}/cancel" in logged
    assert logged.count("/v1/orders/[redacted]") == len(typed)
    assert not [secret for secret in typed if secret in logged]
    # The web server would write every address with its query, where a token can be.
    assert not logging.getLogger("uvicorn.access").isEnabledFor(logging.INFO)


def test_conformance_reports_missing_and_undeclared_routes() -> None:
    app = build().app
    missing = {op.operation_id for op in conformance.missing_operations(app, "risk")}  # type: ignore[arg-type]
    assert "createHalt" not in missing and "resumeHalt" in missing
    extra = conformance.unexpected_routes(app, "risk")  # type: ignore[arg-type]
    assert ("GET", "/v1/whoami") in extra and ("POST", "/v1/risk/halts") not in extra
    with pytest.raises(AssertionError, match="resumeHalt"):
        conformance.assert_implements(app, "risk")  # type: ignore[arg-type]
    assert {op.owner for op in operations.OPERATIONS} >= {"control", "risk", "oms", "passport"}


@pytest.mark.req("V3-17.03")
@pytest.mark.at("AT-10")
def test_requests_are_counted_by_how_they_ended() -> None:
    router = APIRouter()

    @router.get("/v1/ends/{status}")
    async def ends(status: int) -> None:
        if status == 500:
            raise RuntimeError("a fault of ours")
        raise ApiError(models.ErrorCode.INTERNAL, status, "as asked")

    @router.post("/internal/v1/ok")
    async def ok() -> dict[str, str]:
        return {}

    client = TestClient(
        create_service("control", routers=[router], configure_logging=False),
        raise_server_exceptions=False,
    )

    def counted(audience: str, outcome: str) -> float:
        line = f'aadhi_requests_total{{audience="{audience}",outcome="{outcome}"}} '
        answer = client.get("/metrics").text
        return float(next(x for x in answer.splitlines() if x.startswith(line)).split()[-1])

    assert counted("public", "failed") == 0  # there from the start, so the first one is seen
    for status in (404, 409, 422, 401, 403, 429, 500, 503):
        client.get(f"/v1/ends/{status}")
    client.get("/readyz")
    client.get("/v1/auth/jwks")  # asked by the monitoring every 15 seconds
    client.post("/v1/auth/jwks")
    client.post("/internal/v1/ok")  # without its key: refused as a mistake, which is an answer
    client.post("/internal/v1/ok", headers={"Idempotency-Key": IDEMPOTENCY})
    assert counted("public", "answered") == 3
    assert counted("public", "refused") == 3  # not authorized, or past the caller's own limit
    assert counted("public", "failed") == 2
    assert counted("internal", "answered") == 2
    assert "ends" not in client.get("/metrics").text  # no path and no caller
    assert "None" not in client.get("/metrics").text


def test_a_request_leaves_no_trace_in_whoever_calls_and_logs_no_person() -> None:
    """Services call each other in one process in the tests: the caller stays who it was."""
    app = build().app
    seen = []

    class Spy(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append((record.getMessage(), current_principal(), request_id()))

    async def ask() -> tuple[int, object, str, str]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            answer = await client.get(
                "/v1/whoami", headers={"Authorization": "Bearer trader-a", "X-Request-Id": "mine"}
            )
        assert answer.headers["X-Request-Id"] == "mine"
        return answer.status_code, current_principal(), request_id(), trace_id()

    spy, log = Spy(), logging.getLogger("aadhi.risk")
    log.addHandler(spy)
    log.setLevel(logging.INFO)
    try:
        assert asyncio.run(ask()) == (200, None, "", "")
    finally:
        log.removeHandler(spy)
    assert seen == [("request", None, "mine")]


def test_an_answer_that_breaks_off_is_not_followed_by_a_second_one() -> None:
    router = APIRouter()

    @router.get("/v1/half")
    async def half() -> StreamingResponse:
        async def parts() -> AsyncIterator[bytes]:
            yield b"half"
            raise RuntimeError("broken")

        return StreamingResponse(parts())

    app = create_service("risk", routers=[router], configure_logging=False)
    sent: list[dict[str, Any]] = []

    async def ask() -> None:
        async def receive() -> dict[str, Any]:
            await asyncio.sleep(5)
            return {"type": "http.disconnect"}

        async def send(message: Any) -> None:
            sent.append(message)

        scope = {
            "type": "http", "method": "GET", "path": "/v1/half", "raw_path": b"/v1/half",
            "query_string": b"", "headers": [], "http_version": "1.1", "scheme": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"}, "server": ("test", 80), "client": None,
        }  # fmt: skip
        with pytest.raises((RuntimeError, ExceptionGroup)):
            await app(scope, receive, send)

    asyncio.run(ask())
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
