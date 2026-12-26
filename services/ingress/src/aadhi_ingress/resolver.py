"""Matching a row of an imported file to an instrument.

The ingress service owns no instruments. It asks the data service, as the user who is
importing: the user's own token is passed on, so the lookup can see and create nothing the
user could not.

A row that carries an ISIN is matched by exchange and ISIN. The data service returns the
instrument from its master when it has one, and otherwise registers the security for this
user's tenant from the row itself (a provisional record with no price). A row without an
ISIN, such as a futures contract, is matched by exchange and symbol against the master only.
Anything else goes to mapping review.
"""

from __future__ import annotations

import re
from typing import Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError

__all__ = ["DataServiceResolver", "InstrumentResolver", "RowIdentity"]

RowIdentity = tuple[str, str, str | None]  # (venue, symbol, isin)
_BATCH = 500


def _ticker(name: str, isin: str | None) -> str:
    """The symbol to register a security under. Many files carry a company's name, which is no
    symbol: "TATA MOTORS LTD." becomes TATA-MOTORS-LTD. The ISIN is what identifies it."""
    cleaned = re.sub(r"[^A-Z0-9&_.]+", "-", name.upper()).strip("-&_.")[:32].rstrip("-&_.")
    return name if name == cleaned else cleaned or str(isin)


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

    async def _register(
        self, batch: list[RowIdentity], authorization: str
    ) -> list[models.InstrumentRegistrationOutcome]:
        body = {"items": [{"venue": v, "symbol": _ticker(s, i), "isin": i} for v, s, i in batch]}
        try:
            response = await self._client.post(
                "/v1/markets/instruments",
                json=body,
                headers={
                    "Authorization": authorization,
                    # The call is idempotent by its content, so the key is derived from it.
                    "Idempotency-Key": "register-" + sha256_hex(body)[:40],
                },
            )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable("The instrument list") from None
        if response.status_code in (401, 403):
            raise ApiError.unauthenticated()
        if response.status_code != 200:
            raise ApiError.dependency_unavailable("The instrument list")
        return models.InstrumentRegistrationResult.model_validate(response.json()).items

    async def resolve(
        self, rows: set[RowIdentity], *, authorization: str
    ) -> dict[RowIdentity, str]:
        found: dict[RowIdentity, str] = {}
        ordered = sorted(rows, key=lambda r: (r[0], r[1], r[2] or ""))
        with_isin = [row for row in ordered if row[2] and len(row[2]) == 12]
        for start in range(0, len(with_isin), _BATCH):
            batch = with_isin[start : start + _BATCH]
            outcomes = await self._register(batch, authorization)
            for row, outcome in zip(batch, outcomes, strict=True):
                if outcome.instrument is not None:
                    found[row] = outcome.instrument.instrument_id
        for venue, symbol, isin in ordered:
            if isin:
                continue  # identified by ISIN or not at all: a symbol alone may be reused
            exact = [
                i
                for i in await self._search(venue, symbol, authorization)
                if i.symbol == symbol and i.venue == venue and not i.provisional
            ]
            if exact:
                found[(venue, symbol, isin)] = exact[0].instrument_id
        return found
