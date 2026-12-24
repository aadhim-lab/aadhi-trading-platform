"""Watchlists and price alerts (Version 3.0 sections 1.1 and 4.1).

Both belong to the signed-in person. The owner comes from the verified token, never from
the request.

A price alert only informs. It is checked here on the server, against a fresh quote from
a connector that is switched on: never a stale quote, never a closed market, never an
instrument without a price source. It fires once and then waits until its owner re-arms
it. Firing writes one event to the outbox in the same transaction as the change of state;
the service that owns notices delivers it. Nothing in this module can place an order.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import unicodedata
from collections.abc import Sequence
from datetime import datetime, timedelta

from aadhi_contracts import models, topics
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_data.clock import Clock, system_clock
from aadhi_data.entitlements import OPEN_SOURCES, WorkspaceSources, workspace_sources
from aadhi_data.market import MarketService
from aadhi_data.personal_store import (
    LimitReached,
    MakeEvent,
    Page,
    PersonalStore,
    VersionMismatch,
)
from aadhi_data.provenance import sharing_notice

__all__ = ["AlertEvaluator", "PersonalService"]

log = logging.getLogger("aadhi.data.alerts")

SERVICE = "data"
MAX_EXPIRY = timedelta(days=366)
Status = models.PriceAlertStatus
Condition = models.PriceAlertCondition


def _text(value: str, what: str) -> str:
    """Trimmed text with no control or formatting characters."""
    cleaned = unicodedata.normalize("NFC", value).strip()
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Co", "Zl", "Zp"} for c in cleaned):
        raise ApiError.validation(f"The {what} contains characters that cannot be shown.")
    return cleaned


def _encode(page: Page) -> str:
    raw = json.dumps([page[0].isoformat(), page[1]]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(cursor: str) -> Page:
    try:
        moment, price_alert_id = json.loads(
            base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        )
        parsed = datetime.fromisoformat(moment)
        if parsed.tzinfo is None or not isinstance(price_alert_id, str):
            raise ValueError
    except Exception:
        raise ApiError.validation("The cursor is not valid.") from None
    return parsed, price_alert_id


def _version(if_match: str) -> int:
    text = if_match.strip().removeprefix("W/").strip('"')
    if not text.isascii() or not text.isdigit() or len(text) > 9:
        raise ApiError.precondition_failed()
    return int(text)


class PersonalService:
    def __init__(
        self, market: MarketService, store: PersonalStore, *, clock: Clock = system_clock
    ) -> None:
        self._market = market
        self._store = store
        self._clock = clock

    @property
    def store(self) -> PersonalStore:
        return self._store

    # -- watchlists --------------------------------------------------------------------

    async def _checked(
        self, principal: Principal, body: models.WatchlistInput
    ) -> tuple[str, list[str]]:
        name = _text(body.name, "name")
        if not name:
            raise ApiError.validation("Give the watchlist a name.")
        ids = list(body.instrument_ids or [])
        if len(set(ids)) != len(ids):
            raise ApiError.validation("An instrument appears twice in the list.")
        for instrument_id in ids:
            try:
                await self._market.visible_instrument(principal, instrument_id)
            except ApiError:
                # The same answer for "does not exist" and "not yours to see".
                raise ApiError.validation(f"Instrument {instrument_id} was not found.") from None
        return name, ids

    async def list_watchlists(self, principal: Principal) -> models.WatchlistList:
        items = await self._store.list_watchlists(principal.tenant_id, principal.subject)
        return models.WatchlistList(items=items)

    async def create_watchlist(
        self, principal: Principal, body: models.WatchlistInput, key: str
    ) -> models.Watchlist:
        name, ids = await self._checked(principal, body)
        now = self._clock()
        watchlist = models.Watchlist(
            watchlist_id=new_id("watchlist"),
            name=name,
            instrument_ids=ids,
            version=1,
            created_at=now,
            updated_at=now,
        )
        try:
            return await self._store.create_watchlist(
                principal.tenant_id, principal.subject, watchlist, key
            )
        except LimitReached:
            raise ApiError.conflict(
                "You have the most watchlists allowed. Delete one first."
            ) from None

    async def get_watchlist(self, principal: Principal, watchlist_id: str) -> models.Watchlist:
        found = await self._store.get_watchlist(
            principal.tenant_id, principal.subject, watchlist_id
        )
        if found is None:
            raise ApiError.not_found("Watchlist")
        return found

    async def replace_watchlist(
        self,
        principal: Principal,
        watchlist_id: str,
        body: models.WatchlistInput,
        if_match: str,
    ) -> models.Watchlist:
        expected = _version(if_match)
        name, ids = await self._checked(principal, body)
        try:
            changed = await self._store.replace_watchlist(
                principal.tenant_id,
                principal.subject,
                watchlist_id,
                name=name,
                instrument_ids=ids,
                expected_version=expected,
                now=self._clock(),
            )
        except VersionMismatch:
            raise ApiError.precondition_failed() from None
        if changed is None:
            raise ApiError.not_found("Watchlist")
        return changed

    async def delete_watchlist(self, principal: Principal, watchlist_id: str) -> None:
        if not await self._store.delete_watchlist(
            principal.tenant_id, principal.subject, watchlist_id
        ):
            raise ApiError.not_found("Watchlist")

    # -- alerts ------------------------------------------------------------------------

    def _expiry(self, expires_at: datetime | None) -> datetime | None:
        if expires_at is None:
            return None
        now = self._clock()
        if expires_at <= now:
            raise ApiError.validation("The expiry must be in the future.")
        if expires_at - now > MAX_EXPIRY:
            raise ApiError.validation("The expiry can be at most one year away.")
        return expires_at

    async def create_alert(
        self, principal: Principal, body: models.PriceAlertInput, key: str
    ) -> models.PriceAlert:
        instrument = await self._market.visible_instrument(principal, body.instrument_id)
        if not self._market.capabilities.serves_prices(instrument):
            raise ApiError.unsupported(
                f"{instrument.symbol} on {instrument.venue} has no price source, "
                "so an alert on it could never fire."
            )
        self._market.capabilities.require(instrument)
        if body.price <= 0:
            raise ApiError.validation("The price must be above zero.")
        if body.price % instrument.tick_size != 0:
            raise ApiError.validation(
                f"The price must be a multiple of the tick size {instrument.tick_size}."
            )
        note = _text(body.note, "note") if body.note else None
        alert = models.PriceAlert(
            price_alert_id=new_id("price_alert"),
            user_id=principal.subject,
            instrument_id=instrument.instrument_id,
            symbol=instrument.symbol,
            venue=instrument.venue,
            condition=body.condition,
            price=body.price,
            currency=instrument.quote_currency,
            note=note or None,
            expires_at=self._expiry(body.expires_at),
            status=Status.ACTIVE,
            created_at=self._clock(),
            data_source=instrument.data_source,
            simulated=instrument.data_source is models.DataSource.SYNTHETIC,
            sharing_notice=sharing_notice(instrument),
        )
        try:
            return await self._store.create_alert(principal.tenant_id, alert, key)
        except LimitReached:
            raise ApiError.conflict(
                "You have the most active alerts allowed. Delete one first."
            ) from None

    async def get_alert(self, principal: Principal, price_alert_id: str) -> models.PriceAlert:
        found = await self._store.get_alert(principal.tenant_id, principal.subject, price_alert_id)
        if found is None:
            raise ApiError.not_found("Alert")
        return found

    async def list_alerts(
        self, principal: Principal, *, status: Status | None, cursor: str | None, limit: int
    ) -> models.PriceAlertPage:
        items = await self._store.list_alerts(
            principal.tenant_id,
            principal.subject,
            status=status,
            after=_decode(cursor) if cursor else None,
            limit=limit + 1,
        )
        more = len(items) > limit
        items = items[:limit]
        last = items[-1] if items else None
        return models.PriceAlertPage(
            items=items,
            next_cursor=_encode((last.created_at, last.price_alert_id)) if more and last else None,
        )

    async def delete_alert(self, principal: Principal, price_alert_id: str) -> None:
        if not await self._store.delete_alert(
            principal.tenant_id, principal.subject, price_alert_id
        ):
            raise ApiError.not_found("Alert")

    async def rearm_alert(
        self, principal: Principal, price_alert_id: str, body: models.PriceAlertRearm | None
    ) -> models.PriceAlert:
        expires_at = self._expiry(body.expires_at if body else None)
        try:
            changed = await self._store.rearm_alert(
                principal.tenant_id, principal.subject, price_alert_id, expires_at
            )
        except LimitReached:
            raise ApiError.conflict(
                "You have the most active alerts allowed. Delete one first."
            ) from None
        if changed is None:
            raise ApiError.not_found("Alert")
        return changed


def _event(topic: topics.Topic, tenant_id: str, at: datetime) -> MakeEvent:
    def make(alert: models.PriceAlert, sequence: int) -> models.EventEnvelope:
        return new_event(
            topic,
            alert,
            producer=SERVICE,
            correlation_id=alert.price_alert_id,
            sequence=sequence,
            tenant_id=tenant_id,
            event_time=at,
            simulated=alert.simulated,
        )

    return make


def reached(alert: models.PriceAlert, quote: models.Quote) -> bool:
    """Whether ``quote`` satisfies the alert. Exact decimal comparison."""
    if quote.last is None or quote.stale:
        return False
    if alert.condition is Condition.ABOVE:
        return quote.last >= alert.price
    return quote.last <= alert.price


class AlertEvaluator:
    """Checks active alerts against fresh quotes. Safe to run in several processes: an
    alert changes state in one conditional update, so it fires once.

    Nobody is signed in here, so ``sources`` says which prices each workspace may see right
    now. An alert on prices its workspace may not see waits: the exchange is not asked for
    it, no price is stored and nobody is told. It goes on when the permission returns. The
    default names only the open sources."""

    def __init__(
        self,
        market: MarketService,
        store: PersonalStore,
        *,
        sources: WorkspaceSources | None = None,
        clock: Clock = system_clock,
        batch: int = 5000,
    ) -> None:
        self._sources = sources or workspace_sources(None, None)
        self._market = market
        self._store = store
        self._clock = clock
        self._batch = batch

    async def run_once(self) -> tuple[int, int]:
        """One pass. Returns how many alerts fired and how many expired."""
        active = await self._store.active_alerts(self._batch)
        now = self._clock()
        fired = expired = 0
        waiting: list[tuple[str, models.PriceAlert]] = []
        for tenant_id, alert in active:
            if alert.expires_at is not None and alert.expires_at <= now:
                settled = alert.model_copy(update={"status": Status.EXPIRED})
                make = _event(topics.MARKET_ALERT_EXPIRED_V1, tenant_id, now)
                expired += await self._store.settle_alert(tenant_id, settled, make)
            else:
                waiting.append((tenant_id, alert))
        # Open prices first: they never wait for an answer about a permission.
        fired += await self._fire([w for w in waiting if w[1].data_source in OPEN_SOURCES], now)
        closed = [w for w in waiting if w[1].data_source not in OPEN_SOURCES]
        seen = {tenant_id: await self._sources(tenant_id) for tenant_id in {t for t, _ in closed}}
        fired += await self._fire([(t, a) for t, a in closed if a.data_source in seen[t]], now)
        return fired, expired

    async def _fire(self, alerts: list[tuple[str, models.PriceAlert]], now: datetime) -> int:
        fired = 0
        quotes = await self._quotes([alert for _, alert in alerts])
        for tenant_id, alert in alerts:
            quote = quotes.get(alert.instrument_id)
            if quote is None or quote.data_source is not alert.data_source:
                continue
            if not reached(alert, quote):
                continue
            settled = alert.model_copy(
                update={
                    "status": Status.TRIGGERED,
                    "triggered_at": now,
                    "triggered_price": quote.last,
                }
            )
            make = _event(topics.MARKET_ALERT_TRIGGERED_V1, tenant_id, now)
            fired += await self._store.settle_alert(tenant_id, settled, make)
        return fired

    async def _quotes(self, alerts: Sequence[models.PriceAlert]) -> dict[str, models.Quote]:
        instruments = []
        for instrument_id in dict.fromkeys(a.instrument_id for a in alerts):
            instrument = self._market.master.find(instrument_id)
            if instrument is not None:
                instruments.append(instrument)
        quotes: dict[str, models.Quote] = {}
        for start in range(0, len(instruments), 100):
            quotes.update(await self._market.fresh_quotes(instruments[start : start + 100]))
        return quotes

    async def run_forever(self, *, every_seconds: float = 5.0) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("alert check failed; trying again", exc_info=True)
            await asyncio.sleep(every_seconds)
