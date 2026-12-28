"""The market service: instruments, quotes and candles, each from the feed of its source."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.calendars import get_calendar
from aadhi_sdk.errors import ApiError
from prometheus_client import CollectorRegistry

from aadhi_data.adjustment import ShareChanges, share_changes
from aadhi_data.clock import Clock, system_clock
from aadhi_data.connectors import CapabilityTable
from aadhi_data.entitlements import visible_sources
from aadhi_data.instruments import InstrumentMaster
from aadhi_data.payoff import payoff
from aadhi_data.price_lag import PriceLag
from aadhi_data.provenance import marked, marks
from aadhi_data.quality import QualityMonitor
from aadhi_data.registry import MemoryRegistry, Registry, check_item

if TYPE_CHECKING:
    from aadhi_data.derivatives import Listing

__all__ = ["MAX_CANDLE_RANGE", "MarketService", "ShareChangeSource"]

ShareChangeSource = Callable[[Principal, models.Instrument], Awaitable[ShareChanges]]

log = logging.getLogger("aadhi.data.market")

MAX_CANDLE_RANGE = timedelta(days=366 * 10)
_FEED_TIMEOUT_SECONDS = 3.0
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _encode_time(moment: datetime) -> str:
    return base64.urlsafe_b64encode(moment.isoformat().encode()).decode().rstrip("=")


def _decode_time(cursor: str) -> datetime:
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        moment = datetime.fromisoformat(text)
    except Exception:
        raise ApiError.validation("The cursor is not valid.") from None
    if moment.tzinfo is None:
        raise ApiError.validation("The cursor is not valid.")
    return moment


class MarketService:
    """Feeds are keyed by data source. A source with no feed has no prices to serve."""

    def __init__(
        self,
        master: InstrumentMaster,
        feeds: dict[models.DataSource, Any],
        monitor: QualityMonitor,
        *,
        registry: Registry | None = None,
        check_feeds: Mapping[models.DataSource, Any] | None = None,
        listing: Listing | None = None,
        clock: Clock = system_clock,
    ) -> None:
        self._lag = PriceLag()
        self._listing = listing
        if listing is not None:
            listing.roll(clock())  # before the capability table reads the master
        self._registry: Registry = registry or MemoryRegistry()
        self._master = master
        self._feeds = feeds
        # A second, independent source per data source, read only to be compared with the
        # first. Its prices are never served.
        self._check_feeds = dict(check_feeds or {})
        if set(self._check_feeds) - set(feeds):
            raise ValueError("a check feed needs a feed to be compared with")
        self._capabilities = CapabilityTable(master, feeds, cross_checked=set(self._check_feeds))
        self._monitor = monitor
        self._clock = clock
        self._share_changes: ShareChangeSource | None = None

    def use_share_changes(self, source: ShareChangeSource) -> None:
        """Where splits and bonus issues come from when adjusted history is asked for."""
        self._share_changes = source

    def measure_in(self, registry: CollectorRegistry) -> None:
        """Where the monitoring reads how old the prices are."""
        self._lag = PriceLag(registry)

    @property
    def monitor(self) -> QualityMonitor:
        return self._monitor

    # -- instruments ------------------------------------------------------------------

    def _roll(self) -> None:
        """List the contracts that are due and retire the expired ones, before the master
        is read."""
        if self._listing is not None:
            self._listing.roll(self._clock())

    async def _visible(self, principal: Principal, instrument_id: str) -> models.Instrument:
        self._roll()
        instrument = self._master.find(instrument_id)
        if instrument is None:
            # Not in the master: perhaps one this tenant registered. Never another tenant's.
            instrument = await self._registry.get(principal.tenant_id, instrument_id)
        if instrument is None or instrument.data_source not in visible_sources(principal):
            # The same answer for "does not exist" and "not yours to see".
            raise ApiError.not_found("Instrument")
        return marked(instrument)

    @property
    def capabilities(self) -> CapabilityTable:
        return self._capabilities

    @property
    def master(self) -> InstrumentMaster:
        return self._master

    async def visible_instrument(
        self, principal: Principal, instrument_id: str
    ) -> models.Instrument:
        """The instrument, or 404 when it does not exist or is not the caller's to see."""
        return await self._visible(principal, instrument_id)

    async def fresh_quotes(
        self, instruments: Sequence[models.Instrument]
    ) -> dict[str, models.Quote]:
        """Quotes that may be acted on now: from a switched-on connector, with a last price,
        not stale, and from a market that is open. Anything else is left out."""
        self._roll()
        priced = [i for i in instruments if self._capabilities.serves_prices(i)]
        await self.refresh(priced)
        now = self._clock()
        fresh: dict[str, models.Quote] = {}
        for instrument in priced:
            if instrument.expiry is not None and instrument.expiry <= now:
                continue  # an expired contract has a final value, not a price to act on
            if not get_calendar(instrument.calendar or "24x7").is_open(now):
                continue
            quote = self._monitor.latest(instrument.instrument_id, now=now, market_open=True)
            if quote is not None and not quote.stale and quote.last is not None:
                fresh[instrument.instrument_id] = quote
        return fresh

    def list_connectors(self, principal: Principal) -> models.ConnectorList:
        return self._capabilities.visible(principal)

    async def list_instruments(
        self,
        principal: Principal,
        *,
        q: str | None,
        asset_class: models.AssetClass | None,
        venue: str | None,
        underlying_instrument_id: str | None = None,
        status: str | None = None,
        cursor: str | None,
        limit: int,
    ) -> models.InstrumentPage:
        self._roll()
        own = await self._registry.all(principal.tenant_id)
        try:
            items, next_cursor = self._master.search(
                q=q, asset_class=asset_class, venue=venue, cursor=cursor, limit=limit,
                underlying_instrument_id=underlying_instrument_id, status=status,
                sources=visible_sources(principal), extra=own,
            )  # fmt: skip
        except ValueError:
            raise ApiError.validation("The cursor is not valid.") from None
        return models.InstrumentPage(items=[marked(i) for i in items], next_cursor=next_cursor)

    async def get_instrument(self, principal: Principal, instrument_id: str) -> models.Instrument:
        return await self._visible(principal, instrument_id)

    async def register_instruments(
        self, principal: Principal, request: models.InstrumentRegistrationRequest
    ) -> models.InstrumentRegistrationResult:
        """Give each security in the caller's own records an instrument (see ``registry``).

        A security already in the master is returned from there; the rest are registered
        for the caller's tenant only.
        """
        cleaned = [
            (item.venue.strip().upper(), item.symbol.strip().upper(), item.isin.strip().upper())
            for item in request.items
        ]
        refused = {index: check_item(*item) for index, item in enumerate(cleaned)}
        known: dict[int, models.Instrument] = {}
        to_register: list[tuple[str, str, str]] = []
        for index, (venue, symbol, isin) in enumerate(cleaned):
            if refused[index] is not None:
                continue
            listed = self._master.by_isin(venue, isin)
            if listed is not None:
                known[index] = listed
            elif (venue, symbol, isin) not in to_register:
                to_register.append((venue, symbol, isin))
        registered = await self._registry.register(principal.tenant_id, to_register)
        outcomes = []
        for index, (venue, symbol, isin) in enumerate(cleaned):
            instrument = known.get(index) or registered.get((venue, isin))
            reason = refused[index]
            if instrument is None and reason is None:
                reason = "LIMIT_REACHED"
            outcomes.append(
                models.InstrumentRegistrationOutcome(
                    venue=venue,
                    symbol=symbol,
                    isin=isin,
                    instrument=marked(instrument) if instrument is not None else None,
                    refused=None if instrument is not None else reason,
                )
            )
        return models.InstrumentRegistrationResult(items=outcomes)

    async def option_chain(
        self, principal: Principal, *, instrument_id: str, expiry: date | None
    ) -> models.OptionChain:
        """The open options on an underlying for one expiry, with their Greeks. An
        underlying without options has an answer with no rows."""
        instrument = await self._visible(principal, instrument_id)
        feed = self._feeds.get(instrument.data_source)
        chain: models.OptionChain | None = None
        if feed is not None and hasattr(feed, "get_option_chain"):
            try:
                chain = await feed.get_option_chain(instrument_id, expiry)
            except Exception as error:
                log.warning(
                    "option chain unavailable", extra={"fields": {"error": type(error).__name__}}
                )
                raise ApiError.dependency_unavailable("The option price source") from None
        if chain is None:
            chain = models.OptionChain(
                underlying_instrument_id=instrument_id, expiries=[], rows=[],
                data_source=instrument.data_source,
                simulated=instrument.data_source is models.DataSource.SYNTHETIC,
            )  # fmt: skip
        if expiry is not None and chain.expiry is None and chain.expiries:
            raise ApiError.validation("No options on this instrument end on that day.")
        return chain.model_copy(update=marks(instrument))

    async def contract_payoff(
        self, principal: Principal, *, instrument_id: str
    ) -> models.ContractPayoff:
        """What one bought lot comes to at its end, from the price asked now."""
        instrument = await self._visible(principal, instrument_id)
        now = self._clock()
        if self._capabilities.serves_prices(instrument):
            under = instrument.underlying_instrument_id
            asked = [instrument_id, under] if under is not None else [instrument_id]
            quote, *rest = (await self.get_quotes(principal, asked)).items
        else:
            quote, rest = self._no_price(instrument, now), []
        return payoff(instrument, quote, rest[0] if rest else None, now).model_copy(
            update=marks(instrument)
        )

    async def list_settlement_prices(
        self, principal: Principal, *, instrument_id: str, first: date, last: date
    ) -> models.SettlementPriceList:
        """What a contract was settled at on each completed session, and at expiry. These
        are stated once and do not change, so another service may record them as facts."""
        instrument = await self._visible(principal, instrument_id)
        if last < first:
            raise ApiError.validation("'to' may not be before 'from'.")
        if last - first > MAX_SETTLEMENT_RANGE:
            raise ApiError.validation("The range is too long. Ask for at most 400 days.")
        feed = self._feeds.get(instrument.data_source)
        items: list[models.SettlementPrice] = []
        if feed is not None and hasattr(feed, "get_settlement_prices"):
            try:
                items = await feed.get_settlement_prices(instrument_id, first, last)
            except Exception as error:
                log.warning(
                    "settlement prices unavailable",
                    extra={"fields": {"error": type(error).__name__}},
                )
                raise ApiError.dependency_unavailable("The settlement price source") from None
        return models.SettlementPriceList(
            instrument_id=instrument_id,
            data_source=instrument.data_source,
            simulated=instrument.data_source is models.DataSource.SYNTHETIC,
            items=items,
            **marks(instrument),
        )

    async def list_final_settlements(
        self, principal: Principal, instrument_ids: Sequence[str]
    ) -> models.FinalSettlementList:
        """What each contract asked for ended at. One that has not expired, or has no final
        price yet, is left out, so a caller closes a position only from a stated fact."""
        if not instrument_ids:
            raise ApiError.validation("Give at least one instrument.")
        if len(instrument_ids) > 100:
            raise ApiError.validation("At most 100 instruments per request.")
        instruments = [await self._visible(principal, i) for i in dict.fromkeys(instrument_ids)]
        now = self._clock()
        items: list[models.FinalSettlement] = []
        for instrument in instruments:
            if instrument.expiry is None or instrument.expiry > now:
                continue
            feed = self._feeds.get(instrument.data_source)
            if feed is None or not hasattr(feed, "get_settlement_prices"):
                continue
            # The feed names the session by the exchange's own date; a day either side of
            # the expiry covers every time zone, and only the FINAL item is taken.
            day = instrument.expiry.astimezone(UTC).date()
            try:
                found = await feed.get_settlement_prices(
                    instrument.instrument_id, day - timedelta(days=1), day + timedelta(days=1)
                )
            except Exception as error:
                log.warning(
                    "settlement prices unavailable",
                    extra={"fields": {"error": type(error).__name__}},
                )
                raise ApiError.dependency_unavailable("The settlement price source") from None
            for row in found:
                if row.kind.value != "FINAL" or row.settled_at != instrument.expiry:
                    continue
                items.append(
                    models.FinalSettlement(
                        instrument_id=instrument.instrument_id,
                        trading_date=row.trading_date,
                        settled_at=row.settled_at,
                        price=row.price,
                        currency=row.currency,
                        underlying_price=row.underlying_price,
                        data_source=instrument.data_source,
                        simulated=instrument.data_source is models.DataSource.SYNTHETIC,
                        **marks(instrument),
                    )
                )
        return models.FinalSettlementList(items=items)

    # -- quotes -----------------------------------------------------------------------

    async def refresh(self, instruments: Sequence[models.Instrument]) -> None:
        """Pull the feeds for ``instruments`` and pass every quote through the monitor.

        A feed that fails or answers late changes nothing: the last good quotes stay and age.
        """
        by_source: dict[models.DataSource, list[models.Instrument]] = {}
        for instrument in instruments:
            by_source.setdefault(instrument.data_source, []).append(instrument)
        now = self._clock()
        for source, group in by_source.items():
            feed = self._feeds.get(source)
            if feed is None:
                continue
            try:
                quotes = await asyncio.wait_for(
                    feed.get_quotes([i.instrument_id for i in group]), _FEED_TIMEOUT_SECONDS
                )
            except Exception as error:
                log.warning(
                    "feed did not answer",
                    extra={"fields": {"source": source.value, "error": type(error).__name__}},
                )
                continue
            wanted = {i.instrument_id: i for i in group}
            for quote in quotes:
                target = wanted.get(quote.instrument_id)
                if target is None or quote.data_source is not source:
                    continue  # a feed may only speak for its own instruments and source
                self._monitor.observe(
                    quote,
                    now=now,
                    open_since=self._open_since(target, now),
                    tick=target.tick_size,
                )
            await self._cross_check(source, wanted, now)

    async def _cross_check(
        self, source: models.DataSource, wanted: dict[str, models.Instrument], now: datetime
    ) -> None:
        """Compare what was just read with the second source, where there is one. A second
        source that fails or is late changes nothing: a dispute already raised stays."""
        check = self._check_feeds.get(source)
        if check is None:
            return
        try:
            quotes = await asyncio.wait_for(check.get_quotes(list(wanted)), _FEED_TIMEOUT_SECONDS)
        except Exception as error:
            log.warning(
                "second source did not answer",
                extra={"fields": {"source": source.value, "error": type(error).__name__}},
            )
            return
        for quote in quotes:
            if quote.instrument_id in wanted:
                self._monitor.compare(quote, now=now)

    def _open_since(self, instrument: models.Instrument, now: datetime) -> datetime | None:
        session = get_calendar(instrument.calendar or "24x7").session_at(now)
        return session.open if session is not None else None

    async def get_quotes(
        self,
        principal: Principal,
        instrument_ids: Sequence[str],
        *,
        screen_lag_ms: int | None = None,
    ) -> models.QuoteList:
        if not instrument_ids:
            raise ApiError.validation("Give at least one instrument.")
        if len(instrument_ids) > 100:
            raise ApiError.validation("At most 100 instruments per request.")
        instruments = [await self._visible(principal, i) for i in dict.fromkeys(instrument_ids)]
        for instrument in instruments:
            self._capabilities.require(instrument)
        await self.refresh(instruments)
        now = self._clock()
        items = []
        trading: list[models.Quote] = []
        for instrument in instruments:
            market_open = get_calendar(instrument.calendar or "24x7").is_open(now)
            quote = self._monitor.latest(instrument.instrument_id, now=now, market_open=market_open)
            quote = quote if quote is not None else self._no_price(instrument, now)
            if market_open:
                trading.append(quote)
            items.append(quote.model_copy(update=marks(instrument)))
        self._lag.answered(trading, now=now, screen_lag_ms=screen_lag_ms)
        return models.QuoteList(items=items, served_at=now)

    @staticmethod
    def _no_price(instrument: models.Instrument, now: datetime) -> models.Quote:
        """There is no price to show. Said plainly, as a stale quote without prices."""
        return models.Quote(
            instrument_id=instrument.instrument_id,
            currency=instrument.quote_currency,
            as_of=_EPOCH,
            received_at=now,
            stale=True,
            data_source=instrument.data_source,
            sequence=0,
        )

    # -- candles ----------------------------------------------------------------------

    async def get_candle_series(
        self,
        principal: Principal,
        *,
        instrument_ids: Sequence[str],
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        limit: int,
        adjustment: str = "NONE",
    ) -> models.CandleSeriesSet:
        """Several instruments on one time axis. If any series is longer than ``limit``,
        every series is cut at the same moment, so side-by-side charts stay aligned."""
        if not instrument_ids:
            raise ApiError.validation("Give at least one instrument.")
        if len(instrument_ids) > MAX_SERIES:
            raise ApiError.validation(f"At most {MAX_SERIES} instruments per request.")
        if len(set(instrument_ids)) != len(instrument_ids):
            raise ApiError.validation("An instrument appears twice.")
        # Every instrument is checked before any price is read: one hidden or unsupported
        # instrument refuses the whole request.
        instruments = [await self._visible(principal, i) for i in instrument_ids]
        for instrument in instruments:
            self._capabilities.require(instrument, interval)
        as_of = self._clock()
        pages = await asyncio.gather(
            *(
                self.get_candles(
                    principal, instrument_id=i.instrument_id, interval=interval,
                    start=start, end=end, cursor=None, limit=limit, adjustment=adjustment,
                )
                for i in instruments
            )
        )  # fmt: skip
        cuts = [_decode_time(page.next_cursor) for page in pages if page.next_cursor]
        cut = min(cuts) if cuts else None
        series = [
            models.CandleSeries(
                instrument_id=instrument.instrument_id,
                data_source=instrument.data_source,
                simulated=instrument.data_source is models.DataSource.SYNTHETIC,
                items=[c for c in page.items if cut is None or c.start < cut],
                adjustment=page.adjustment,
                adjusted_as_of=page.adjusted_as_of,
                **marks(instrument),
            )
            for instrument, page in zip(instruments, pages, strict=True)
        ]
        return models.CandleSeriesSet.model_validate(
            {
                "interval": interval,
                "from": start,
                "to": cut or end,
                "as_of": as_of,
                "next_from": cut,
                "series": series,
            }
        )

    async def get_candles(
        self,
        principal: Principal,
        *,
        instrument_id: str,
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        cursor: str | None,
        limit: int,
        adjustment: str = "NONE",
    ) -> models.CandlePage:
        instrument = await self._visible(principal, instrument_id)
        self._capabilities.require(instrument, interval)
        if end <= start:
            raise ApiError.validation("'to' must be after 'from'.")
        if end - start > MAX_CANDLE_RANGE:
            raise ApiError.validation("The range is too long. Ask for at most ten years.")
        if cursor:
            resume = _decode_time(cursor)
            if not start <= resume < end:
                raise ApiError.validation("The cursor does not belong to this range.")
            start = resume
        feed = self._feeds.get(instrument.data_source)
        items: list[models.Candle] = []
        following: datetime | None = None
        if feed is not None:
            try:
                if hasattr(feed, "get_candles_page"):
                    items, following = await feed.get_candles_page(
                        instrument_id, interval, start, end, limit=limit
                    )
                else:
                    now = self._clock()
                    fetched = [
                        c
                        for c in await feed.get_candles(instrument_id, interval, start, end)
                        if start <= c.start < end and c.start <= now and _well_formed(c)
                    ]
                    fetched.sort(key=lambda c: c.start)
                    items = fetched[:limit]
                    following = fetched[limit].start if len(fetched) > limit else None
            except ApiError:
                raise
            except Exception as error:
                log.warning(
                    "candles unavailable",
                    extra={
                        "fields": {
                            "source": instrument.data_source.value,
                            "error": type(error).__name__,
                        }
                    },
                )
                raise ApiError.dependency_unavailable("The price history source") from None
        basis: models.PriceAdjustment | None = None
        if adjustment == "SPLITS":
            # The raw page is read exactly as without the parameter, then restated. So the
            # paging, the order and the number of candles are the same in both views.
            changes = (
                await self._share_changes(principal, instrument)
                if self._share_changes is not None
                else share_changes(instrument, [])
            )
            items, basis = changes.adjusted(items), changes.record()
        return models.CandlePage.model_validate(
            {
                "instrument_id": instrument_id,
                "interval": interval,
                "data_source": instrument.data_source,
                "items": items,
                "next_cursor": _encode_time(following) if following is not None else None,
                "adjustment": adjustment,
                "adjusted_as_of": basis,
                **marks(instrument),
            }
        )


MAX_SETTLEMENT_RANGE = timedelta(days=400)
MAX_SERIES = 8


def _well_formed(candle: models.Candle) -> bool:
    """A candle from an outside source is served only if its four prices are consistent."""
    return (
        candle.low > 0
        and candle.volume >= 0
        and candle.low <= min(candle.open, candle.close)
        and candle.high >= max(candle.open, candle.close)
    )
