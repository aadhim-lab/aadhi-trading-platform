"""What the bot runtime reads from other services: the strategy version it runs (research)
and instruments and candles (data). Every call carries the order manager's own token for
the bot's tenant. ``Unavailable`` means no answer; the runtime then decides nothing."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from aadhi_contracts import models
from aadhi_contracts.base import ContractModel

from aadhi_oms.orders.ports import Refused, ServiceClient, Unavailable

__all__ = ["HttpPrices", "HttpSignals", "HttpStrategies", "PricePort", "SignalPort", "StrategyPort"]

_PAGE = 500
_MAX_PAGES = 20


class StrategyPort(Protocol):
    async def version(self, tenant_id: str, strategy_version_id: str) -> models.StrategyVersionDetail | None:  # fmt: skip
        """The version, or None when the tenant has no such version."""
        ...

    async def selection(self, tenant_id: str, guided_start_id: str) -> models.GuidedSelection | None:  # fmt: skip
        """Which version of a guided start may buy now, or None when it has no autopilot."""
        ...


class PricePort(Protocol):
    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None: ...

    async def candles(
        self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime
    ) -> list[models.Candle]:
        """Candles with ``start <= candle.start < end``, as they traded."""
        ...

    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        """The latest quote, or None when there is none to be had."""
        ...

    async def quotes(self, tenant_id: str, instrument_ids: list[str]) -> dict[str, models.Quote]:
        """The latest quotes of several instruments, read together. One without a quote is
        left out."""
        ...

    async def adjusted_candles(
        self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime
    ) -> tuple[list[models.Candle], str]:
        """The same candles restated in today's shares for splits and bonus issues, and the
        data service's hash of the corporate actions that were applied."""
        ...

    async def contracts(
        self, tenant_id: str, underlying_id: str, asset_class: str
    ) -> list[models.Instrument]:
        """The futures or options on an instrument that can be traded now."""
        ...

    async def final_settlements(
        self, tenant_id: str, instrument_ids: list[str]
    ) -> dict[str, models.FinalSettlement]:
        """What each of the contracts ended at, for those whose final price is stated."""
        ...


class SignalPort(Protocol):
    async def submit(self, tenant_id: str, signal: dict[str, Any], key: str) -> bool:
        """Tell research what the strategy decided. False when the strategy version has no
        tested forecast, so there is nothing to show yet. Raises when it could not be told."""
        ...


class HttpStrategies(ServiceClient):
    """Research service: strategy versions, and which of them an autopilot lets buy."""

    async def version(self, tenant_id: str, strategy_version_id: str) -> models.StrategyVersionDetail | None:  # fmt: skip
        try:
            body = await self._call(tenant_id, "GET", f"/v1/strategy-versions/{strategy_version_id}")  # fmt: skip
        except Refused as refused:
            if refused.status == 404:
                return None
            raise Unavailable(f"strategy version: {refused.status}") from refused
        return _parse(models.StrategyVersionDetail, body)

    async def selection(self, tenant_id: str, guided_start_id: str) -> models.GuidedSelection | None:  # fmt: skip
        try:
            body = await self._call(tenant_id, "GET", f"/internal/v1/guided-start/plans/{guided_start_id}/selection")  # fmt: skip
        except Refused as refused:
            if refused.status == 404:
                return None
            raise Unavailable(f"autopilot: {refused.status}") from refused
        return _parse(models.GuidedSelection, body)


class HttpSignals(ServiceClient):
    """Research service: ``POST /internal/v1/signals``. The answer is for a person to read
    under Opportunities. The bot never waits for it and never acts on it."""

    async def submit(self, tenant_id: str, signal: dict[str, Any], key: str) -> bool:
        try:
            await self._call(tenant_id, "POST", "/internal/v1/signals", json=signal, key=key, ok=(201,))  # fmt: skip
        except Refused as refused:
            if refused.status == 422 and "NO_TESTED_FORECAST" in (refused.code, *refused.reason_codes):  # fmt: skip
                return False
            raise
        return True


class HttpPrices(ServiceClient):
    """Data service: instruments and candles."""

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        try:
            body = await self._call(tenant_id, "GET", f"/v1/markets/instruments/{instrument_id}")
        except Refused as refused:
            if refused.status == 404:
                return None
            raise Unavailable(f"instrument: {refused.status}") from refused
        return _parse(models.Instrument, body)

    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        try:
            data = await self._call(tenant_id, "GET", "/v1/markets/quotes", params={"instrument_ids": instrument_id})  # fmt: skip
        except (Refused, Unavailable):
            return None
        for item in data.get("items", []) if isinstance(data, dict) else []:
            quote = _parse(models.Quote, item)
            if quote.instrument_id == instrument_id:
                return quote
        return None

    async def quotes(self, tenant_id: str, instrument_ids: list[str]) -> dict[str, models.Quote]:
        try:
            body = await self._call(tenant_id, "GET", "/v1/markets/quotes", params={"instrument_ids": ",".join(instrument_ids)})  # fmt: skip
        except Refused as refused:
            raise Unavailable(f"quotes: {refused.status}") from refused
        items = _parse(models.QuoteList, body).items
        return {q.instrument_id: q for q in items if q.instrument_id in instrument_ids}

    async def contracts(
        self, tenant_id: str, underlying_id: str, asset_class: str
    ) -> list[models.Instrument]:
        params = {
            "underlying_instrument_id": underlying_id, "asset_class": asset_class,
            "status": "ACTIVE", "limit": str(_PAGE),
        }  # fmt: skip
        found: list[models.Instrument] = []
        for _ in range(_MAX_PAGES):
            try:
                body = await self._call(tenant_id, "GET", "/v1/markets/instruments", params=params)
            except Refused as refused:
                raise Unavailable(f"contracts: {refused.status}") from refused
            page = _parse(models.InstrumentPage, body)
            found.extend(page.items)
            if not page.next_cursor:
                return found
            params["cursor"] = page.next_cursor
        raise Unavailable("contracts: too many pages")

    async def final_settlements(
        self, tenant_id: str, instrument_ids: list[str]
    ) -> dict[str, models.FinalSettlement]:
        if not instrument_ids:
            return {}
        try:
            body = await self._call(tenant_id, "GET", "/v1/markets/settlement-prices/final", params={"instrument_ids": ",".join(instrument_ids)})  # fmt: skip
        except Refused as refused:
            raise Unavailable(f"final settlement prices: {refused.status}") from refused
        items = _parse(models.FinalSettlementList, body).items
        return {item.instrument_id: item for item in items if item.instrument_id in instrument_ids}

    async def candles(
        self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime
    ) -> list[models.Candle]:
        return (await self._pages(tenant_id, instrument_id, interval, start, end, adjusted=False))[0]  # fmt: skip

    async def adjusted_candles(
        self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime
    ) -> tuple[list[models.Candle], str]:
        found, basis = await self._pages(tenant_id, instrument_id, interval, start, end, adjusted=True)  # fmt: skip
        assert basis is not None
        return found, basis

    async def _pages(
        self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime,
        *, adjusted: bool,
    ) -> tuple[list[models.Candle], str | None]:  # fmt: skip
        params = {
            "instrument_id": instrument_id, "interval": interval,
            "from": start.isoformat(), "to": end.isoformat(), "limit": str(_PAGE),
        }  # fmt: skip
        if adjusted:
            params["adjustment"] = "SPLITS"
        found: list[models.Candle] = []
        basis: str | None = None
        for _ in range(_MAX_PAGES):
            try:
                body = await self._call(tenant_id, "GET", "/v1/markets/candles", params=params)
            except Refused as refused:
                raise Unavailable(f"candles: {refused.status}") from refused
            page = _parse(models.CandlePage, body)
            if adjusted:
                # Asked for adjusted prices and not clearly given them: never decide on a guess.
                if page.adjustment is None or page.adjustment.value != "SPLITS" or page.adjusted_as_of is None:  # fmt: skip
                    raise Unavailable("candles: the answer does not say it is split-adjusted")
                if basis is not None and page.adjusted_as_of.hash != basis:
                    raise Unavailable("candles: the corporate actions changed while reading")
                basis = page.adjusted_as_of.hash
            found.extend(page.items)
            if not page.next_cursor:
                return found, basis
            params["cursor"] = page.next_cursor
        raise Unavailable("candles: too many pages")


def _parse[T: ContractModel](model: type[T], data: Any) -> T:
    try:
        return model.model_validate(data)
    except ValueError as exc:
        raise Unavailable(f"{model.__name__}: unreadable answer") from exc
