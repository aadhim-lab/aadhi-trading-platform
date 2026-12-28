"""What the order manager asks of other services, and how.

- the risk service decides every intent, and is told about every fill and every ending;
- the Passport signs the record of what happened to an approved order, and the candidate of
  an order a person placed by hand;
- the data service gives the quote the simulated venue fills against.

Each is called over its API with the order manager's own token for the tenant. ``Unavailable``
means no usable answer came, and is never read as permission. ``Refused`` carries the other
service's reasoned no.
"""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

import httpx
from aadhi_adapter_paper.venue import ContractTerms
from aadhi_contracts import ContractModel, models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from pydantic import ValidationError

__all__ = [
    "HttpMarket",
    "HttpPassport",
    "HttpRisk",
    "MarketPort",
    "PassportPort",
    "Refused",
    "RiskPort",
    "ServiceClient",
    "TokenSource",
    "Unavailable",
]

_HALT_PAGE = 500
_MAX_HALT_PAGES = 20


class Unavailable(Exception):
    """The other service gave no usable answer."""


class Refused(Exception):
    """The other service answered, and the answer is no."""

    def __init__(self, status: int, code: str, detail: str, reason_codes: list[str]) -> None:
        super().__init__(f"{status} {code}: {detail}")
        self.status, self.code, self.detail, self.reason_codes = status, code, detail, reason_codes


class TokenSource(Protocol):
    def token_for(self, tenant_id: str) -> Awaitable[str]: ...


class RiskPort(Protocol):
    async def reserve(self, intent: models.OrderIntent, key: str) -> models.RiskDecision: ...

    async def preview(self, intent: models.OrderIntent) -> models.RiskPreview: ...

    async def reservation(self, tenant_id: str, reservation_id: str, action: str, body: dict[str, Any], key: str) -> models.RiskReservation:  # fmt: skip
        """``action`` is confirm, unknown or release."""
        ...

    async def active_halts(self, tenant_id: str) -> list[models.Halt]: ...

    async def loss_limits_reached(self, tenant_id: str) -> list[models.ReachedAccount]:
        """Accounts at a loss limit now, with the intents in flight that would add exposure."""
        ...

    async def not_in_force(self, tenant_id: str) -> list[models.ReachedAccount]:
        """Accounts with intents in flight whose connector or legal rule is no longer in force."""
        ...


class PassportPort(Protocol):
    async def append(self, tenant_id: str, *, decision_id: str, event_type: str, event_time: datetime, payload: dict[str, Any], key: str) -> dict[str, Any]: ...  # fmt: skip


class MarketPort(Protocol):
    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None: ...

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        """The instrument's terms, or None when the data service does not list it. Raises
        ``Unavailable`` when it cannot be asked."""
        ...


class ServiceClient:
    def __init__(
        self,
        base_url: str,
        tokens: TokenSource,
        *,
        timeout_seconds: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url, self._tokens = base_url.rstrip("/"), tokens
        # One client for good: making one takes some ten milliseconds and opens a connection of
        # its own. It lets go of an idle connection before the other service does (130 s), and
        # nothing is ever sent a second time by itself: not sent and not answered look alike.
        self._http = httpx.AsyncClient(
            base_url=self._base_url, timeout=timeout_seconds, transport=transport,
            limits=httpx.Limits(keepalive_expiry=60),
        )  # fmt: skip

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(
        self,
        tenant_id: str,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        key: str | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> Any:
        try:
            token = await self._tokens.token_for(tenant_id)
            headers = {"Authorization": f"Bearer {token}"}
            if key:
                headers["Idempotency-Key"] = key
            response = await self._http.request(method, path, json=json, params=params, headers=headers)  # fmt: skip
        except (httpx.HTTPError, ApiError, OSError) as exc:
            raise Unavailable(f"{path}: {type(exc).__name__}") from exc
        if response.status_code in ok:
            try:
                return response.json()
            except ValueError as exc:
                raise Unavailable(f"{path}: unreadable answer") from exc
        if 400 <= response.status_code < 500 and response.status_code not in (401, 408, 429):
            try:
                problem = response.json()
            except ValueError:
                problem = {}
            raise Refused(
                response.status_code,
                str(problem.get("code", "")),
                str(problem.get("detail", "")),
                [str(c) for c in problem.get("reason_codes") or []],
            )
        raise Unavailable(f"{path}: {response.status_code}")


class HttpRisk(ServiceClient):
    """The risk service (``packages/contracts/openapi/risk.yaml``)."""

    async def reserve(self, intent: models.OrderIntent, key: str) -> models.RiskDecision:
        data = await self._call(intent.tenant_id, "POST", "/internal/v1/risk/reservations", json=intent.to_wire(), key=key)  # fmt: skip
        return _parse(models.RiskDecision, data)

    async def preview(self, intent: models.OrderIntent) -> models.RiskPreview:
        data = await self._call(intent.tenant_id, "POST", "/internal/v1/risk/preview", json=intent.to_wire(), key=f"preview-{intent.intent_id}")  # fmt: skip
        return _parse(models.RiskPreview, data)

    async def reservation(self, tenant_id: str, reservation_id: str, action: str, body: dict[str, Any], key: str) -> models.RiskReservation:  # fmt: skip
        path = f"/internal/v1/risk/reservations/{reservation_id}/{action}"
        return _parse(models.RiskReservation, await self._call(tenant_id, "POST", path, json=body, key=key))  # fmt: skip

    async def active_halts(self, tenant_id: str) -> list[models.Halt]:
        """Every active halt, however many past ones there are: only active halts are
        asked for, and every page is read. A list that cannot be read to its end is an
        error, never a shorter list."""
        found: list[models.Halt] = []
        params = {"limit": str(_HALT_PAGE), "status": "ACTIVE"}
        for _ in range(_MAX_HALT_PAGES):
            page = _parse(models.HaltPage, await self._call(tenant_id, "GET", "/v1/risk/halts", params=params))  # fmt: skip
            found += [h for h in page.items if h.status.value == "ACTIVE"]
            if page.next_cursor is None:
                return found
            params = {**params, "cursor": page.next_cursor}
        raise Unavailable("/v1/risk/halts: more active halts than can be read")

    async def loss_limits_reached(self, tenant_id: str) -> list[models.ReachedAccount]:
        return await self._limit_check(tenant_id)

    async def not_in_force(self, tenant_id: str) -> list[models.ReachedAccount]:
        return await self._limit_check(tenant_id, {"not_in_force_only": "true"})

    async def _limit_check(
        self, tenant_id: str, params: dict[str, str] | None = None
    ) -> list[models.ReachedAccount]:
        # Each question is a new one: an answer stored for an earlier key must never be replayed.
        data = await self._call(
            tenant_id, "POST", "/internal/v1/risk/limit-checks", params=params,
            key=f"limit-check-{new_id('event')}",
        )  # fmt: skip
        return _parse(models.LossLimitCheck, data).items


class HttpPassport(ServiceClient):
    """The Passport service: ``POST /internal/v1/passport/events``."""

    async def append(self, tenant_id: str, *, decision_id: str, event_type: str, event_time: datetime, payload: dict[str, Any], key: str) -> dict[str, Any]:  # fmt: skip
        body = {
            "decision_id": decision_id,
            "event_type": event_type,
            "event_time": event_time.isoformat().replace("+00:00", "Z"),
            "payload": payload,
        }
        signed: dict[str, Any] = await self._call(tenant_id, "POST", "/internal/v1/passport/events", json=body, key=key, ok=(201,))  # fmt: skip
        if not signed.get("signature"):
            raise Unavailable("the Passport returned an unsigned event")
        return signed


class HttpMarket(ServiceClient):
    """The data service: the latest quote of one instrument, and its terms."""

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        try:
            data = await self._call(tenant_id, "GET", f"/v1/markets/instruments/{instrument_id}")
        except Refused as refused:
            if refused.status == 404:
                return None
            raise Unavailable(f"instrument: {refused.status}") from refused
        return _parse(models.Instrument, data)

    async def calendar(self, tenant_id: str, instrument_id: str) -> str | None:
        """The trading calendar of the instrument. None: its market never closes."""
        found = await self.instrument(tenant_id, instrument_id)
        if found is None:
            raise Unavailable("the instrument is not known")
        return found.calendar

    async def terms(self, tenant_id: str, instrument_id: str) -> ContractTerms | None:
        """What the simulated venue needs to know of the instrument: whether it is a
        future or option, what one unit stands for, and when it ends. None: not known."""
        found = await self.instrument(tenant_id, instrument_id)
        return None if found is None else contract_terms(found)

    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        try:
            data = await self._call(tenant_id, "GET", "/v1/markets/quotes", params={"instrument_ids": instrument_id})  # fmt: skip
        except (Refused, Unavailable):
            return None  # no answer is no quote, and nothing fills without one
        items = data.get("items", []) if isinstance(data, dict) else []
        for item in items:
            quote = _parse(models.Quote, item)
            if quote.instrument_id == instrument_id:
                return quote
        return None


def contract_terms(found: models.Instrument) -> ContractTerms:
    """The venue's view of an instrument from the instrument list."""
    return ContractTerms(
        found.asset_class.value,
        found.contract_multiplier or Decimal(1),
        found.expiry,
        found.quote_currency,
    )


def _parse[T: ContractModel](model: type[T], data: Any) -> T:
    try:
        return model.model_validate(data)
    except (ValidationError, ValueError) as exc:
        raise Unavailable(f"unreadable {model.__name__}") from exc
