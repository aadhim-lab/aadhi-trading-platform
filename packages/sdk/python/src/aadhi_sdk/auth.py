"""Who is calling, and for which tenant.

The tenant and the permissions come from the verified access token and from nowhere else
(execution plan rule 6). This module defines the ``Principal`` every service works with and
the FastAPI dependencies that produce it. The token verifier itself is supplied by the
control service work package (WP-02); until a verifier is installed, every protected
endpoint answers 401, so a service can never run open by accident.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Annotated, Protocol

from aadhi_contracts import models
from fastapi import Depends, Request

from aadhi_sdk.errors import ApiError

__all__ = [
    "CurrentPrincipal",
    "Principal",
    "TokenVerifier",
    "current_principal",
    "get_principal",
    "nobody",
    "require_roles",
]

Role = models.Role


@dataclass(frozen=True, slots=True)
class Principal:
    """The verified caller. Built only from a verified token."""

    subject: str
    tenant_id: str
    roles: frozenset[models.Role]
    mfa: bool
    mode_ceiling: models.ExecutionMode
    account_ids: frozenset[str] = field(default_factory=frozenset)
    scopes: frozenset[str] = field(default_factory=frozenset)
    actor_type: str = "USER"
    token_id: str = ""

    @classmethod
    def from_claims(cls, claims: models.AccessTokenClaims) -> Principal:
        return cls(
            subject=claims.sub,
            tenant_id=claims.tenant_id,
            roles=frozenset(claims.roles),
            mfa=claims.mfa,
            mode_ceiling=claims.mode_ceiling,
            account_ids=frozenset(claims.account_ids or ()),
            scopes=frozenset(claims.scopes or ()),
            actor_type=claims.actor_type.value,
            token_id=claims.jti,
        )

    def has_any_role(self, roles: Iterable[models.Role]) -> bool:
        return not self.roles.isdisjoint(roles)

    def can_access_account(self, account_id: str) -> bool:
        return account_id in self.account_ids


class TokenVerifier(Protocol):
    """Verifies a bearer token and returns its claims, or raises ``ApiError``."""

    async def verify(self, token: str) -> models.AccessTokenClaims: ...


_principal: ContextVar[Principal | None] = ContextVar("aadhi_principal", default=None)


def current_principal() -> Principal | None:
    """The principal of the request being handled, for logging and data-access layers."""
    return _principal.get()


@contextmanager
def nobody() -> Iterator[None]:
    """Nobody is the caller inside, and whoever it was before is again afterwards."""
    before = _principal.set(None)
    try:
        yield
    finally:
        _principal.reset(before)


async def get_principal(request: Request) -> Principal:
    """FastAPI dependency: the verified caller. Fails closed."""
    verifier: TokenVerifier | None = getattr(request.app.state, "token_verifier", None)
    if verifier is None:
        raise ApiError.unauthenticated("Sign-in is not configured for this service.")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError.unauthenticated()
    claims = await verifier.verify(token.strip())
    principal = Principal.from_claims(claims)
    _principal.set(principal)
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_roles(*roles: models.Role, mfa: bool = True) -> Callable[..., Principal]:
    """Dependency factory: the caller must hold one of ``roles`` (and have passed MFA)."""
    allowed = frozenset(roles)

    async def dependency(principal: CurrentPrincipal) -> Principal:
        if mfa and not principal.mfa:
            raise ApiError.mfa_required()
        if not principal.has_any_role(allowed):
            raise ApiError.forbidden()
        return principal

    return dependency  # type: ignore[return-value]
