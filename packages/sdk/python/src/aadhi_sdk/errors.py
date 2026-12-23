"""Structured errors: one shape for every service (``application/problem+json``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aadhi_contracts import models

__all__ = ["PROBLEM_CONTENT_TYPE", "ApiError"]

PROBLEM_CONTENT_TYPE = "application/problem+json"
_PROBLEM_BASE = "https://quant.aadhi.io/problems/"
E = models.ErrorCode


class ApiError(Exception):
    """An error that is safe to show to the caller. Anything else becomes INTERNAL."""

    def __init__(
        self,
        code: models.ErrorCode,
        status: int,
        title: str,
        detail: str | None = None,
        *,
        reason_codes: Sequence[str] = (),
        errors: Sequence[models.FieldError] = (),
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.code = code
        self.status = status
        self.title = title
        self.detail = detail
        self.reason_codes = list(reason_codes)
        self.errors = list(errors)
        self.headers = headers or {}

    def to_problem(self, trace_id: str, request_id: str | None = None) -> dict[str, Any]:
        problem = models.Problem(
            type=_PROBLEM_BASE + self.code.value.lower().replace("_", "-"),
            title=self.title,
            status=self.status,
            detail=self.detail,
            code=self.code,
            trace_id=trace_id,
            request_id=request_id,
            reason_codes=self.reason_codes or None,
            errors=self.errors or None,
        )
        return problem.model_dump(mode="json", exclude_none=True)

    # Named constructors keep status codes and wording the same in every service. --------
    @classmethod
    def validation(cls, detail: str, errors: Sequence[models.FieldError] = ()) -> ApiError:
        return cls(E.VALIDATION_FAILED, 422, "Request is not valid", detail, errors=errors)

    @classmethod
    def unauthenticated(cls, detail: str = "Sign in to continue.") -> ApiError:
        return cls(
            E.UNAUTHENTICATED, 401, "Not signed in", detail, headers={"WWW-Authenticate": "Bearer"}
        )

    @classmethod
    def mfa_required(cls) -> ApiError:
        return cls(E.MFA_REQUIRED, 401, "Multi-factor sign-in required")

    @classmethod
    def forbidden(cls, detail: str = "You do not have access to this.") -> ApiError:
        return cls(E.FORBIDDEN, 403, "Not allowed", detail)

    @classmethod
    def not_found(cls, what: str = "Resource") -> ApiError:
        # Also used when a record belongs to another tenant, so its existence is not revealed.
        return cls(E.NOT_FOUND, 404, f"{what} not found")

    @classmethod
    def conflict(cls, detail: str) -> ApiError:
        return cls(E.CONFLICT, 409, "Conflict", detail)

    @classmethod
    def idempotency_key_required(cls) -> ApiError:
        return cls(
            E.IDEMPOTENCY_KEY_REQUIRED, 400, "Idempotency-Key header is required",
            "Send a unique Idempotency-Key header with every change.",
        )  # fmt: skip

    @classmethod
    def idempotency_conflict(cls) -> ApiError:
        return cls(
            E.IDEMPOTENCY_CONFLICT, 409, "Idempotency key was reused with a different request"
        )

    @classmethod
    def precondition_failed(cls) -> ApiError:
        return cls(
            E.PRECONDITION_FAILED, 412, "The record changed since you loaded it",
            "Reload and try again.",
        )  # fmt: skip

    @classmethod
    def rate_limited(cls, retry_after_seconds: int) -> ApiError:
        return cls(
            E.RATE_LIMITED, 429, "Too many requests",
            headers={"Retry-After": str(retry_after_seconds)},
        )  # fmt: skip

    @classmethod
    def live_trading_disabled(cls, detail: str | None = None) -> ApiError:
        return cls(
            E.LIVE_TRADING_DISABLED, 403, "Live trading is disabled",
            detail or "Only research and paper modes are available. Every order is simulated.",
            reason_codes=["LIVE_TRADING_DISABLED"],
        )  # fmt: skip

    @classmethod
    def not_entitled(cls, detail: str) -> ApiError:
        return cls(E.NOT_ENTITLED, 403, "Not available on this account", detail)

    @classmethod
    def risk_rejected(cls, reason_codes: Sequence[str], detail: str | None = None) -> ApiError:
        return cls(
            E.RISK_REJECTED, 422, "Rejected by the risk engine", detail, reason_codes=reason_codes
        )

    @classmethod
    def halted(cls, detail: str = "Trading is halted for this scope.") -> ApiError:
        return cls(E.HALTED, 423, "Trading is halted", detail, reason_codes=["HALTED"])

    @classmethod
    def stale_data(cls, detail: str) -> ApiError:
        return cls(E.STALE_DATA, 409, "Market data is stale", detail, reason_codes=["STALE_DATA"])

    @classmethod
    def unsupported(cls, detail: str) -> ApiError:
        return cls(E.UNSUPPORTED_OPERATION, 422, "Not supported", detail)

    @classmethod
    def dependency_unavailable(cls, dependency: str) -> ApiError:
        # Fail closed: when a dependency such as risk is down, nothing new is allowed.
        return cls(
            E.DEPENDENCY_UNAVAILABLE, 503, "Temporarily unavailable",
            f"{dependency} is unavailable. No change was made.",
            headers={"Retry-After": "5"},
        )  # fmt: skip

    @classmethod
    def internal(cls) -> ApiError:
        return cls(E.INTERNAL, 500, "Something went wrong", "The error was logged.")
