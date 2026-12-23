"""Matching a row of an imported file to an instrument in the instrument master.

The ingress service owns no instruments. It asks the data service, as the user who is
importing: the user's own token is passed on, so the lookup can see nothing the user could
not see directly.

Matching rule for a Zerodha row: the instrument on the same exchange with the same symbol.
If both the file and the instrument carry an ISIN and they differ, the row is **not**
matched, because the symbol now names a different security. If the symbol is unknown but
exactly one instrument on that exchange has the row's ISIN, that instrument is used (the
company changed its symbol). Anything else goes to mapping review.
"""

from __future__ import annotations

from typing import Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

__all__ = ["DataServiceResolver", "InstrumentResolver", "RowIdentity"]

RowIdentity = tuple[str, str, str | None]  # (venue, symbol, isin)


class InstrumentResolver(Protocol):
    async def resolve(
        self, rows: set[RowIdentity], *, authorization: str
    ) -> dict[RowIdentity, str]:
        """Instrument IDs for the identities that are recognised. Others are left out."""


class DataServiceResolver:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def _search(self, venue: str, q: str, authorization: str) -> list[models.Instrument]:
        try:
            response = await self._client.get(
                "/v1/markets/instruments",
                params={"venue": venue, "q": q, "limit": 50},
                headers={"Authorization": authorization},
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The instrument list") from None
        if response.status_code in (401, 403):
            raise ApiError.unauthenticated()
        if response.status_code != 200:
            raise ApiError.dependency_unavailable("The instrument list")
        return models.InstrumentPage.model_validate(response.json()).items

    async def resolve(
        self, rows: set[RowIdentity], *, authorization: str
    ) -> dict[RowIdentity, str]:
        found: dict[RowIdentity, str] = {}
        for venue, symbol, isin in sorted(rows, key=lambda r: (r[0], r[1], r[2] or "")):
            exact = [
                i
                for i in await self._search(venue, symbol, authorization)
                if i.symbol == symbol and i.venue == venue
            ]
            if exact:
                instrument = exact[0]
                if isin and instrument.isin and instrument.isin != isin:
                    continue  # same symbol, different security
                found[(venue, symbol, isin)] = instrument.instrument_id
            elif isin:
                by_isin = [
                    i
                    for i in await self._search(venue, isin, authorization)
                    if i.isin == isin and i.venue == venue
                ]
                if len(by_isin) == 1:
                    found[(venue, symbol, isin)] = by_isin[0].instrument_id
        return found
