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

from aadhi_contracts import models
from aadhi_sdk.auth import Principal

__all__ = ["EXCHANGE_INTERNAL_SCOPE", "visible_sources"]

EXCHANGE_INTERNAL_SCOPE = "marketdata:exchange-internal"

_OPEN = frozenset({models.DataSource.SYNTHETIC, models.DataSource.USER_HISTORY})


def visible_sources(principal: Principal) -> frozenset[models.DataSource]:
    if EXCHANGE_INTERNAL_SCOPE in principal.scopes:
        return _OPEN | {models.DataSource.EXCHANGE_PUBLIC_INTERNAL}
    return _OPEN
