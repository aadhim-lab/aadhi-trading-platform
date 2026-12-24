"""Which market data a caller may see (Version 3.0 sections 7.1 and 13.1, plan rule 8 on
data rights).

- ``SYNTHETIC`` and ``USER_HISTORY``: every signed-in caller.
- ``EXCHANGE_PUBLIC_INTERNAL``: an exchange's public prices, which its terms do not let us
  show to other people. Only a caller holding the scope below, which the control service
  grants to our own testers and to internal services.
- ``LICENSED``: nobody, until a data licence is on file and this module is changed with it.

A caller who may not see a source is told the instrument does not exist.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from aadhi_contracts import models
from aadhi_sdk.auth import Principal, TokenVerifier
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import ServiceTokenClient

__all__ = [
    "EXCHANGE_INTERNAL_SCOPE",
    "OPEN_SOURCES",
    "WorkspaceSources",
    "visible_sources",
    "workspace_sources",
]

log = logging.getLogger("aadhi.data.entitlements")

EXCHANGE_INTERNAL_SCOPE = "marketdata:exchange-internal"

OPEN_SOURCES = frozenset({models.DataSource.SYNTHETIC, models.DataSource.USER_HISTORY})


def visible_sources(principal: Principal) -> frozenset[models.DataSource]:
    if EXCHANGE_INTERNAL_SCOPE in principal.scopes:
        return OPEN_SOURCES | {models.DataSource.EXCHANGE_PUBLIC_INTERNAL}
    return OPEN_SOURCES


WorkspaceSources = Callable[[str], Awaitable[frozenset[models.DataSource]]]
"""Which sources a workspace may see right now, for work done with nobody signed in."""


def workspace_sources(
    tokens: ServiceTokenClient | None, verifier: TokenVerifier | None
) -> WorkspaceSources:
    """Asks the control service, through the token it issues to this service for that
    workspace: the token carries the scope exactly while the workspace has the permission.

    The token is reused until shortly before it expires, so a withdrawn permission is
    noticed within a few minutes. It fails closed: when nobody can say, or nobody can be
    asked, only the open sources are named."""

    async def ask(tenant_id: str) -> frozenset[models.DataSource]:
        if tokens is None or verifier is None:
            return OPEN_SOURCES
        try:
            claims = await verifier.verify(await tokens.token_for(tenant_id))
        except ApiError as error:
            log.warning("permission of a workspace unknown", extra={"fields": {"code": error.code}})
            return OPEN_SOURCES
        if claims.tenant_id != tenant_id:
            return OPEN_SOURCES
        return visible_sources(Principal.from_claims(claims))

    return ask
