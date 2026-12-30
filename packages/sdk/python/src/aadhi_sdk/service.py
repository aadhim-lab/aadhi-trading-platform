"""The one way to build a service.

``create_service`` gives every service the same behaviour: request and trace IDs,
``application/problem+json`` errors, health endpoints, the idempotency-key rule on changes,
JSON logs without secrets, a count of answered and failed requests for the monitoring, and
protected endpoints that fail closed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import psycopg
from aadhi_contracts import models
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry, Counter, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aadhi_sdk import __version__ as sdk_version
from aadhi_sdk.auth import TokenVerifier, current_principal, nobody
from aadhi_sdk.errors import PROBLEM_CONTENT_TYPE, ApiError
from aadhi_sdk.ids import is_valid_id
from aadhi_sdk.safety import LIVE_TRADING_ENABLED

__all__ = ["ReadinessCheck", "create_service", "request_id", "trace_id"]

ReadinessCheck = Callable[[], Awaitable[bool]]

_trace_id: ContextVar[str] = ContextVar("aadhi_trace_id", default="")
_request_id: ContextVar[str] = ContextVar("aadhi_request_id", default="")
_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_\-:.]{1,128}$")
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_\-:.]{16,128}$")
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
# A part of a path that may be logged: a word of the route, or one of our own IDs. Anything
# else was typed by the caller and may be a password or a token.
_LOGGED_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,30}$")
_REDACTED_KEYS = ("authorization", "password", "secret", "token", "api_key", "cookie", "otp")


def trace_id() -> str:
    return _trace_id.get()


def request_id() -> str:
    return _request_id.get()


class _JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "service": self._service,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": _trace_id.get() or None,
            "request_id": _request_id.get() or None,
        }
        principal = current_principal()
        if principal is not None:
            entry["tenant_id"] = principal.tenant_id
            entry["actor"] = principal.subject
        for key, value in getattr(record, "fields", {}).items():
            entry[key] = "[redacted]" if any(k in key.lower() for k in _REDACTED_KEYS) else value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def _audience(path: str) -> str | None:
    """Who a path of the API is for, or None for health, version and the public keys. The
    monitoring and the other services ask for the keys all the time. That would drown the
    requests of people, and with them the share that failed."""
    if path == "/v1/auth/jwks":
        return None
    if path.startswith("/v1/"):
        return "public"
    return "internal" if path.startswith("/internal/v1/") else None


def _outcome(status: int) -> str:
    """``failed`` is our fault. ``refused`` was not an authorized request (V3-17.03), or one
    past the caller's limit. Everything else got the answer it should."""
    if status >= 500:
        return "failed"
    return "refused" if status in (401, 403, 429) else "answered"


def _loggable_path(path: str) -> str:
    return "/".join(
        part if not part or _LOGGED_SEGMENT.match(part) or is_valid_id(part) else "[redacted]"
        for part in path.split("/")
    )


def _configure_logging(service: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(os.environ.get("AADHI_LOG_LEVEL", "INFO"))
    # The HTTP client writes the full address of every request, filters included.
    # So does the server for every one it gets, and an address can carry a token (ADR 0092).
    # Every request has a line of our own without it.
    for client in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(client).setLevel(logging.WARNING)


def _problem(error: ApiError) -> JSONResponse:
    return JSONResponse(
        error.to_problem(trace_id=_trace_id.get(), request_id=_request_id.get() or None),
        status_code=error.status,
        media_type=PROBLEM_CONTENT_TYPE,
        headers=error.headers,
    )


class _Context:
    """Around every request: its IDs, the idempotency-key rule, the headers of every answer, the
    count and one line in the log. It is a plain ASGI application and not a function for
    ``app.middleware``, because that starts a task and passes every message through a queue,
    for every one of the dozen requests between services that an order needs."""

    def __init__(
        self, inner: ASGIApp, app: FastAPI, requests: Counter, log: logging.Logger
    ) -> None:
        self._inner, self._app, self._requests, self._log = inner, app, requests, log

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return
        headers, method, path = Headers(scope=scope), scope["method"], scope["path"]
        incoming = headers.get("x-request-id", "")
        rid = incoming if _SAFE_ID.match(incoming) else uuid.uuid4().hex
        match = _TRACEPARENT.match(headers.get("traceparent", ""))
        tid = match.group(1) if match else uuid.uuid4().hex
        kept = [(_request_id, _request_id.set(rid)), (_trace_id, _trace_id.set(tid))]
        started = time.perf_counter()
        audience = _audience(path)
        answered = False

        async def answer(message: Message) -> None:
            nonlocal answered
            if message["type"] == "http.response.start" and not answered:
                answered = True
                status = message["status"]
                if audience is not None:
                    self._requests.labels(audience, _outcome(status)).inc()
                added = MutableHeaders(scope=message)
                added["X-Request-Id"] = rid
                added["traceparent"] = f"00-{tid}-{uuid.uuid4().hex[:16]}-01"
                added["X-Content-Type-Options"] = "nosniff"
                added["Cache-Control"] = "no-store"
                added["X-Aadhi-Simulated"] = "true"
                fields = {
                    "method": method,
                    "path": _loggable_path(path),
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                }
                with nobody():  # the line says what was asked, not who asked
                    self._log.info("request", extra={"fields": fields})
            await send(message)

        try:
            with nobody():
                if method in _MUTATING and path.startswith(("/v1/", "/internal/v1/")):
                    key = headers.get("idempotency-key")
                    exempt: frozenset[str] = getattr(
                        self._app.state, "idempotency_exempt_paths", frozenset()
                    )
                    if path not in exempt and (key is None or not _IDEMPOTENCY_KEY.match(key)):
                        refused = _problem(ApiError.idempotency_key_required())
                        refused.headers["X-Request-Id"] = rid
                        if audience is not None:
                            self._requests.labels(audience, "answered").inc()
                        await refused(scope, receive, send)
                        return
                try:
                    await self._inner(scope, receive, answer)
                except Exception:
                    if answered:
                        raise  # half an answer is out: only the connection can still end
                    self._log.exception("unhandled error")
                    await _problem(ApiError.internal())(scope, receive, answer)
        finally:
            for variable, token in reversed(kept):
                variable.reset(token)


def create_service(
    name: str,
    *,
    version: str = "0.1.0",
    routers: Sequence[APIRouter] = (),
    readiness_checks: dict[str, ReadinessCheck] | None = None,
    token_verifier: TokenVerifier | None = None,
    configure_logging: bool = True,
) -> FastAPI:
    """Build a FastAPI app for the service called ``name`` (its folder under ``services/``)."""
    if configure_logging:
        _configure_logging(name)
    log = logging.getLogger(f"aadhi.{name}")
    environment = os.environ.get("AADHI_ENV", "development")
    checks = dict(readiness_checks or {})

    app = FastAPI(
        title=f"{name} service",
        version=version,
        docs_url="/docs" if environment != "production" else None,
        redoc_url=None,
        openapi_url="/openapi.json" if environment != "production" else None,
    )
    app.state.service_name = name
    app.state.token_verifier = token_verifier
    # What the monitoring reads at /metrics. Counts only: no path, caller or workspace.
    app.state.metrics = CollectorRegistry()
    requests = Counter(
        "aadhi_requests",
        "API requests by how they ended",
        ["audience", "outcome"],
        registry=app.state.metrics,
    )
    for audience in ("public", "internal"):
        for outcome in ("answered", "refused", "failed"):
            requests.labels(audience, outcome)  # starts at 0, so the first one is seen too

    app.add_middleware(_Context, app=app, requests=requests, log=log)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _problem(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            models.FieldError(
                field=".".join(str(part) for part in err.get("loc", ())),
                message=str(err.get("msg", "invalid")),
                code=str(err.get("type", "")),
            )
            for err in exc.errors()
        ]
        return _problem(ApiError.validation("One or more fields are not valid.", errors))

    @app.exception_handler(psycopg.DataError)
    async def _unstorable_text(_: Request, exc: psycopg.DataError) -> JSONResponse:
        # PostgreSQL has no NUL character in text or jsonb. One in a path, a filter or a
        # body is the caller's mistake; any other data error is ours and stays a 500.
        if isinstance(exc, psycopg.errors.UntranslatableCharacter) or "NUL (0x00)" in str(exc):
            return _problem(ApiError.validation("Text cannot contain a NUL character."))
        log.error("unhandled database error", exc_info=exc)
        return _problem(ApiError.internal())

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        mapping = {
            401: ApiError.unauthenticated(),
            403: ApiError.forbidden(),
            404: ApiError.not_found(),
        }
        error = mapping.get(exc.status_code)
        if error is None:
            code = (
                models.ErrorCode.VALIDATION_FAILED
                if exc.status_code < 500
                else models.ErrorCode.INTERNAL
            )
            error = ApiError(code, exc.status_code, str(exc.detail))
        return _problem(error)

    ops = APIRouter(tags=["operations"])

    @ops.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up."""
        return {"status": "ok", "service": name}

    @ops.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        """Readiness: every dependency this service needs is reachable."""
        results: dict[str, bool] = {}
        for check_name, check in checks.items():
            try:
                results[check_name] = bool(await check())
            except Exception:
                log.exception("readiness check failed", extra={"fields": {"check": check_name}})
                results[check_name] = False
        ready = all(results.values())
        return JSONResponse(
            {"status": "ready" if ready else "not_ready", "service": name, "checks": results},
            status_code=200 if ready else 503,
        )

    @ops.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        """For the monitoring, on the private network. The edge routes no path but the API's."""
        return Response(generate_latest(app.state.metrics), media_type=CONTENT_TYPE_LATEST)

    @ops.get("/version", include_in_schema=False)
    async def version_info() -> dict[str, Any]:
        return {
            "service": name,
            "version": version,
            "sdk_version": sdk_version,
            "commit": os.environ.get("AADHI_COMMIT", "unknown"),
            "environment": environment,
            "live_trading_enabled": LIVE_TRADING_ENABLED,
        }

    app.include_router(ops)
    for router in routers:
        app.include_router(router)
    return app
