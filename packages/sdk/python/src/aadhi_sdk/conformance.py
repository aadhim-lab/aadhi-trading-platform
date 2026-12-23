"""Check a service against the contract it owns.

Each service test suite calls ``missing_operations`` / ``assert_implements`` so the gap
between the contract and the running code is always known and never silent.
"""

from __future__ import annotations

import re

from aadhi_contracts import operations
from fastapi import FastAPI

__all__ = ["assert_implements", "implemented_operations", "missing_operations", "unexpected_routes"]

_PARAM = re.compile(r"\{[^}]+\}")
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _shape(path: str) -> str:
    return _PARAM.sub("{}", path)


def _routes(app: FastAPI) -> set[tuple[str, str]]:
    """(method, path shape) of every route in the app's own OpenAPI schema.

    Versioned routes must therefore stay in the schema (no ``include_in_schema=False``).
    """
    found: set[tuple[str, str]] = set()
    for path, item in app.openapi().get("paths", {}).items():
        for method in item:
            if method.upper() in _METHODS:
                found.add((method.upper(), _shape(path)))
    return found


def implemented_operations(app: FastAPI, service: str) -> tuple[operations.Operation, ...]:
    routes = _routes(app)
    return tuple(
        op for op in operations.owned_by(service) if (op.method, _shape(op.path)) in routes
    )


def missing_operations(
    app: FastAPI, service: str, *, phase: str | None = "beta"
) -> tuple[operations.Operation, ...]:
    """Contract operations the service owns but does not serve yet."""
    routes = _routes(app)
    return tuple(
        op
        for op in operations.owned_by(service, phase=phase)
        if (op.method, _shape(op.path)) not in routes
    )


def unexpected_routes(app: FastAPI, service: str) -> set[tuple[str, str]]:
    """Versioned routes the service serves that are not in its contract file."""
    contract = {(op.method, _shape(op.path)) for op in operations.owned_by(service)}
    return {
        (method, path)
        for method, path in _routes(app)
        if path.startswith(("/v1/", "/internal/v1/")) and (method, path) not in contract
    }


def assert_implements(app: FastAPI, service: str, *, phase: str | None = "beta") -> None:
    """Fail unless the service serves every operation it owns and nothing undeclared."""
    missing = missing_operations(app, service, phase=phase)
    extra = unexpected_routes(app, service)
    problems = [f"missing {op.method} {op.path} ({op.operation_id})" for op in missing]
    problems += [f"not in the contract: {method} {path}" for method, path in sorted(extra)]
    if problems:
        raise AssertionError(f"{service} does not match its contract:\n  " + "\n  ".join(problems))
