"""What VORO needs from outside: the Passport service, and somewhere to keep candidates."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, date, datetime
from typing import Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.canonical import canonical_json
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import is_valid_id

from aadhi_research.voro.intake import ADMITTED, Count

__all__ = [
    "SIGNAL_OWNER",
    "CandidateStore",
    "HttpMarketPort",
    "HttpPassportPort",
    "IdempotencyMismatch",
    "InMemoryCandidateStore",
    "MarketPort",
    "MarketUnavailable",
    "PassportPort",
    "PassportUnavailable",
    "UnconfiguredPassport",
]

Record = dict[str, Any]


class PassportUnavailable(Exception):
    """The Passport service did not sign the event. Nothing may be proposed."""


class IdempotencyMismatch(Exception):
    """An idempotency key was reused with a different request."""


class PassportPort(Protocol):
    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_type: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Have one event signed and stored. Returns the signed event or raises."""
        ...

    async def risk_decision(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        """What risk decided, as signed in the decision's record. None while it has not."""
        ...

    async def admitted(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        """The candidate as it was signed when it was admitted."""
        ...


class UnconfiguredPassport:
    """Used until the Passport service's address and a service token are configured.
    Every candidate is refused: without a signed record there is no decision."""

    async def append(self, tenant_id: str, **_: Any) -> dict[str, Any]:
        raise PassportUnavailable("the Passport service is not configured")

    async def risk_decision(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        raise PassportUnavailable("the Passport service is not configured")

    async def admitted(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        raise PassportUnavailable("the Passport service is not configured")

    async def append_model_change(self, tenant_id: str, **_: Any) -> dict[str, Any]:
        raise PassportUnavailable("the Passport service is not configured")


class HttpPassportPort:
    """Calls ``POST /internal/v1/passport/events`` with this service's own token."""

    def __init__(
        self, client: httpx.AsyncClient, token_for_tenant: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client = client
        self._token_for_tenant = token_for_tenant

    async def append(
        self,
        tenant_id: str,
        *,
        decision_id: str,
        event_type: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.post(
                "/internal/v1/passport/events",
                json={
                    "decision_id": decision_id,
                    "event_type": event_type,
                    "event_time": event_time.isoformat().replace("+00:00", "Z"),
                    "payload": payload,
                },
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": idempotency_key},
            )
        except httpx.HTTPError as exc:
            raise PassportUnavailable(type(exc).__name__) from exc
        if response.status_code != 201:
            raise PassportUnavailable(f"the Passport service answered {response.status_code}")
        signed: dict[str, Any] = response.json()
        if not signed.get("signature") or signed.get("decision_id") != decision_id:
            raise PassportUnavailable("the Passport service did not return a signed event")
        return signed

    async def _signed(
        self, tenant_id: str, decision_id: str, event_type: str
    ) -> list[dict[str, Any]]:
        """The payloads of the decision's signed events of one type, in order."""
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.get(
                f"/v1/decisions/{decision_id}/timeline",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise PassportUnavailable(type(exc).__name__) from exc
        if response.status_code != 200:
            raise PassportUnavailable(f"the Passport service answered {response.status_code}")
        events = response.json()["events"]
        return [dict(e["payload"]) for e in events if e["event_type"] == event_type]

    async def risk_decision(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        decided = await self._signed(tenant_id, decision_id, "RISK_DECIDED")
        return decided[-1] if decided else None

    async def admitted(self, tenant_id: str, decision_id: str) -> dict[str, Any] | None:
        admitted = await self._signed(tenant_id, decision_id, "CANDIDATE_ADMITTED")
        return admitted[0] if admitted else None

    async def append_model_change(
        self,
        tenant_id: str,
        *,
        record_id: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Have one step of a governed model change signed into its own record
        (``POST /internal/v1/passport/model-changes``). Returns the signed step or raises
        ``PassportUnavailable``; a step the Passport service refuses is an ``ApiError``."""
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.post(
                "/internal/v1/passport/model-changes",
                json={
                    "record_id": record_id,
                    "event_time": event_time.isoformat().replace("+00:00", "Z"),
                    "payload": payload,
                },
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": idempotency_key},
            )
        except httpx.HTTPError as exc:
            raise PassportUnavailable(type(exc).__name__) from exc
        if response.status_code in (409, 422):
            # The Passport service enforces the order of steps and the second person too.
            raise ApiError.conflict("The Passport service refused this step of the model change.")
        if response.status_code != 201:
            raise PassportUnavailable(f"the Passport service answered {response.status_code}")
        signed: dict[str, Any] = response.json()
        if not signed.get("signature") or signed.get("decision_id") != record_id:
            raise PassportUnavailable("the Passport service did not return a signed step")
        return signed


SIGNAL_OWNER: Final = "signal_owner"
"""Key added to a draft handed to a duplicate of a signal: the first request's idempotency
key, under which that decision is continued and kept."""


class MarketUnavailable(Exception):
    """The market data service could not be asked. Nothing is decided on a guess."""


class AccountsUnavailable(Exception):
    """The ledger could not be asked what an account settles in."""


class AccountPort(Protocol):
    async def settlement(
        self, tenant_id: str, account_id: str, currency: str
    ) -> models.SettlementCurrency | None:
        """The currency the account settles in, with the rate recorded for converting
        ``currency`` into it. None when the account is not known."""
        ...


class HttpAccountPort:
    """The ledger: ``GET /internal/v1/accounts/{account_id}/settlement-currency``."""

    def __init__(
        self, client: httpx.AsyncClient, token_for_tenant: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client = client
        self._token_for_tenant = token_for_tenant

    async def settlement(
        self, tenant_id: str, account_id: str, currency: str
    ) -> models.SettlementCurrency | None:
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.get(
                f"/internal/v1/accounts/{account_id}/settlement-currency",
                params={"currency": currency},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise AccountsUnavailable(type(exc).__name__) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise AccountsUnavailable(f"the ledger answered {response.status_code}")
        try:
            found = models.SettlementCurrency.model_validate(response.json())
        except ValueError as exc:
            raise AccountsUnavailable("the ledger sent an unreadable answer") from exc
        rate = found.rate
        if found.account_id != account_id or (
            rate is not None
            and (rate.from_currency, rate.to_currency) != (currency, found.base_currency)
        ):
            raise AccountsUnavailable("the ledger answered for something else")
        return found


class MarketPort(Protocol):
    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot | None:
        """The current top of the book as the market data service serves it, with its
        freshness flag. None when the service has no quote for the instrument."""
        ...

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        """The instrument as the market data service lists it. None when it is not listed."""
        ...


class HttpMarketPort:
    """Reads ``GET /v1/markets/quotes`` with this service's own token."""

    def __init__(
        self, client: httpx.AsyncClient, token_for_tenant: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client = client
        self._token_for_tenant = token_for_tenant

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.get(
                f"/v1/markets/instruments/{instrument_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise MarketUnavailable(type(exc).__name__) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise MarketUnavailable(f"the market data service answered {response.status_code}")
        try:
            return models.Instrument.model_validate(response.json())
        except ValueError as exc:
            raise MarketUnavailable("the market data service sent an unreadable answer") from exc

    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot | None:
        try:
            token = await self._token_for_tenant(tenant_id)
            response = await self._client.get(
                "/v1/markets/quotes",
                params={"instrument_ids": instrument_id},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise MarketUnavailable(type(exc).__name__) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise MarketUnavailable(f"the market data service answered {response.status_code}")
        try:
            quotes = models.QuoteList.model_validate(response.json()).items
        except ValueError as exc:
            raise MarketUnavailable("the market data service sent an unreadable answer") from exc
        served = next((q for q in quotes if q.instrument_id == instrument_id), None)
        if served is None:
            return None
        # A side the service does not show stays empty; VORO names it missing.
        return models.QuoteSnapshot(
            as_of=served.as_of,
            bid=served.bid,
            ask=served.ask,
            bid_size=served.bid_size,
            ask_size=served.ask_size,
            snapshot_id=f"{served.data_source.value}:{instrument_id}:{served.sequence}",
            stale=served.stale,
            data_source=served.data_source.value,
        )


class CandidateStore(Protocol):
    async def begin(
        self,
        tenant_id: str,
        idempotency_key: str,
        request_hash: str,
        draft: Record,
        *,
        signal_key: str | None = None,
        frozen: Mapping[str, Record] | None = None,
    ) -> Record:
        """Remember a draft for this request, or return the one already remembered, so a
        retry continues the same decision instead of starting a second one.

        With ``signal_key``, the first request for a signal owns it. A different request
        for the same signal gets the owner's draft back, with the owner's idempotency key
        under ``SIGNAL_OWNER``, and nothing of its own is kept.

        ``frozen`` is what the draft was based on, by content hash (``snapshot.py``). It is
        kept with the draft that is remembered, in one step, and never changes."""
        ...

    async def frozen(self, tenant_id: str, content_hash: str) -> Record | None: ...

    async def complete(
        self, tenant_id: str, idempotency_key: str, record: Record, envelopes: list[Record],
        *, day: date | None = None,
    ) -> bool:  # fmt: skip
        """Store the finished evidence and its events together, and count the candidate as
        admitted on ``day``. False when another request had already finished it: then nothing
        is stored and nothing counted."""
        ...

    async def count(self, tenant_id: str, day: date, outcome: str, reason: str = "") -> None:
        """One more input with this outcome (``intake.py``)."""
        ...

    async def counts(self, tenant_id: str) -> tuple[list[Count], int]: ...

    async def get(self, tenant_id: str, candidate_id: str) -> Record | None: ...

    async def page(
        self,
        tenant_id: str,
        *,
        account_ids: frozenset[str] | None,
        decision_code: str | None,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[Record], str | None]:
        """Newest first. ``account_ids`` of ``None`` means every account in the tenant."""
        ...

    async def outbox(self, tenant_id: str) -> list[Record]:
        """The tenant's events, stored with their evidence and not yet handed to the bus."""
        ...


def _encode_cursor(candidate_id: str) -> str:
    return base64.urlsafe_b64encode(candidate_id.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        candidate_id = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        ).decode()
    except (ValueError, UnicodeDecodeError):
        raise ValueError("not a cursor") from None
    if not is_valid_id(candidate_id, "candidate"):
        raise ValueError("not a cursor")
    return candidate_id


class InMemoryCandidateStore:
    """Keeps everything in the process. For tests and local development only."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._drafts: dict[tuple[str, str], tuple[str, Record]] = {}
        self._signals: dict[tuple[str, str], str] = {}
        self._records: dict[tuple[str, str], Record] = {}
        self._frozen: dict[tuple[str, str], str] = {}
        self._outbox: list[tuple[str, Record]] = []
        self._counts: dict[tuple[str, date, str, str], int] = {}

    async def begin(
        self,
        tenant_id: str,
        idempotency_key: str,
        request_hash: str,
        draft: Record,
        *,
        signal_key: str | None = None,
        frozen: Mapping[str, Record] | None = None,
    ) -> Record:
        async with self._lock:
            if signal_key is not None:
                owner = self._signals.setdefault((tenant_id, signal_key), idempotency_key)
                if owner != idempotency_key:
                    return {**self._drafts[(tenant_id, owner)][1], SIGNAL_OWNER: owner}
            seen = self._drafts.get((tenant_id, idempotency_key))
            if seen is None:
                self._drafts[(tenant_id, idempotency_key)] = (request_hash, draft)
                for content_hash, content in (frozen or {}).items():
                    self._frozen.setdefault((tenant_id, content_hash), canonical_json(content))
                return draft
            if seen[0] != request_hash:
                raise IdempotencyMismatch
            return seen[1]

    async def frozen(self, tenant_id: str, content_hash: str) -> Record | None:
        content = self._frozen.get((tenant_id, content_hash))
        return None if content is None else json.loads(content)

    async def complete(
        self, tenant_id: str, idempotency_key: str, record: Record, envelopes: list[Record],
        *, day: date | None = None,
    ) -> bool:  # fmt: skip
        async with self._lock:
            request_hash, draft = self._drafts[(tenant_id, idempotency_key)]
            if draft["record"] is not None:
                return False
            self._drafts[(tenant_id, idempotency_key)] = (request_hash, {**draft, "record": record})
            self._records[(tenant_id, str(record["candidate"]["candidate_id"]))] = record
            self._outbox.extend((tenant_id, envelope) for envelope in envelopes)
            await self.count(tenant_id, day or datetime.now(UTC).date(), ADMITTED)
            return True

    async def count(self, tenant_id: str, day: date, outcome: str, reason: str = "") -> None:
        key = (tenant_id, day, outcome, reason)
        self._counts[key] = self._counts.get(key, 0) + 1

    async def counts(self, tenant_id: str) -> tuple[list[Count], int]:
        counts = [
            Count(day, outcome, reason, inputs)
            for (tenant, day, outcome, reason), inputs in self._counts.items()
            if tenant == tenant_id
        ]
        return counts, sum(tenant == tenant_id for tenant, _ in self._records)

    async def get(self, tenant_id: str, candidate_id: str) -> Record | None:
        return self._records.get((tenant_id, candidate_id))

    async def page(
        self,
        tenant_id: str,
        *,
        account_ids: frozenset[str] | None,
        decision_code: str | None,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[Record], str | None]:
        before = _decode_cursor(cursor) if cursor else None
        matching = sorted(
            (
                record
                for (tenant, candidate_id), record in self._records.items()
                if tenant == tenant_id
                and (before is None or candidate_id < before)
                and (account_ids is None or record["candidate"]["account_scope"] in account_ids)
                and (decision_code is None or record["candidate"]["decision_code"] == decision_code)
            ),
            key=lambda record: str(record["candidate"]["candidate_id"]),
            reverse=True,
        )
        items = matching[:limit]
        more = len(matching) > limit
        return items, _encode_cursor(str(items[-1]["candidate"]["candidate_id"])) if more else None

    async def outbox(self, tenant_id: str) -> list[Record]:
        return [envelope for owner, envelope in self._outbox if owner == tenant_id]
