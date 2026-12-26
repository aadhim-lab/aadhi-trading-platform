"""The signed record of a strategy version (Version 3.0 section 8.1, step 3; ADR 0062).

A version is signed by the Passport service when it is saved. Before every test this service
asks for that record again and compares it with the rules it is about to run. The record is
kept where this service cannot write, so rules changed here after they were signed are found
out and not run.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

__all__ = ["HttpVersionSigner", "NoVersionSigner", "VersionSigner", "require_signed"]

_WHAT = "The Passport service, which signs strategy versions,"


class VersionSigner(Protocol):
    async def record(
        self, tenant_id: str, statement: models.StrategyVersionStatement
    ) -> models.StrategyVersionRecord:
        """The signed record of this version, made now if it has none. ``ApiError`` 409 when
        the version was signed with other content, 503 when nobody can say."""
        ...


class NoVersionSigner:
    """A deployed service that does not know its Passport service. It saves no version and
    tests none."""

    async def record(
        self, tenant_id: str, statement: models.StrategyVersionStatement
    ) -> models.StrategyVersionRecord:
        raise ApiError.dependency_unavailable(_WHAT)


class HttpVersionSigner:
    """Asks ``POST /internal/v1/passport/strategy-versions`` with this service's own token."""

    def __init__(
        self, client: httpx.AsyncClient, token_for_tenant: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client = client
        self._token_for_tenant = token_for_tenant

    async def record(
        self, tenant_id: str, statement: models.StrategyVersionStatement
    ) -> models.StrategyVersionRecord:
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.post(
                "/internal/v1/passport/strategy-versions",
                json=statement.to_wire(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": f"sign-{statement.strategy_version_id}",
                },
            )
        except httpx.HTTPError as error:
            raise ApiError.dependency_unavailable(_WHAT) from error
        if response.status_code == 409:
            raise ApiError.conflict("The version was signed with other content.")
        if response.status_code != 201:
            raise ApiError.dependency_unavailable(_WHAT)
        try:
            return models.StrategyVersionRecord.model_validate(response.json())
        except ValueError as error:
            raise ApiError.dependency_unavailable(_WHAT) from error


async def require_signed(
    signer: VersionSigner | None, tenant_id: str, version: models.StrategyVersion
) -> None:
    """Raise ``ApiError`` unless ``version`` is what was signed, or is signed now for the
    first time. Without a ``signer`` (development and tests of this service alone) nothing is
    asked."""
    if signer is None:
        return
    statement = models.StrategyVersionStatement(
        strategy_version_id=version.strategy_version_id,
        strategy_id=version.strategy_id,
        spec_hash=version.spec_hash,
        sdk_version=version.sdk_version,
        created_by=version.created_by,
        created_at=version.created_at,
        simulated=True,
    )
    try:
        record = await signer.record(tenant_id, statement)
    except ApiError as error:
        if error.status == 409:
            raise ApiError.conflict(
                "These are not the rules that were signed when this version was saved, so they "
                "are not run. Save them as a new version."
            ) from None
        raise
    if record.payload != statement or record.tenant_id != tenant_id or not record.signature:
        raise ApiError.dependency_unavailable(_WHAT)
