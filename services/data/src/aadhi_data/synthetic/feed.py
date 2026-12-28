"""The synthetic market as a price feed, behind the same interface as any exchange adapter."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.adapters import CapabilityManifest
from aadhi_sdk.calendars import get_calendar

from aadhi_data.adjustment import ShareChanges, share_changes
from aadhi_data.clock import Clock, system_clock
from aadhi_data.corporate_actions import load_schedule
from aadhi_data.instruments import InstrumentMaster, SyntheticProfile
from aadhi_data.synthetic import pricing
from aadhi_data.synthetic.model import GENERATOR_VERSION, INTERVAL_MINUTES, SyntheticMarket
from aadhi_data.synthetic.pricing import PRICING_VERSION

__all__ = ["SyntheticFeed"]

_OPTION_SPREAD_BPS = Decimal(100)
"""Options are quoted wider than what they are written on: one per cent of the premium."""
_FUTURE_TURNOVER = 5
_OPTION_TURNOVER = 2
"""A contract trades this many times the underlying's volume, in whole lots. The same for
every strike: how busy a strike is on a real exchange is not modelled."""
_DEPTH_STEPS = 8


class SyntheticFeed:
    """Implements ``aadhi_sdk.adapters.MarketDataAdapter`` for venue ``SIM``."""

    def __init__(
        self,
        master: InstrumentMaster,
        market: SyntheticMarket | None = None,
        *,
        schedule: Mapping[str, Sequence[models.CorporateAction]] | None = None,
        clock: Clock = system_clock,
    ) -> None:
        self._master = master
        self._market = market or SyntheticMarket()
        self._clock = clock
        # The generator writes every series in today's shares. Where the simulated schedule
        # has a split or bonus issue, history before its ex-date is served as it would have
        # traded then: a higher price and fewer shares. An instrument without one is
        # served exactly as generated.
        self._changes: dict[str, ShareChanges] = {}
        schedule_ids: list[str] = []
        for instrument_id, actions in (load_schedule() if schedule is None else schedule).items():
            instrument = master.find(instrument_id)
            if actions:
                schedule_ids.append(instrument_id)
            if instrument is not None and (found := share_changes(instrument, actions)):
                self._changes[instrument_id] = found
        # Dividends are not in a contract's price either, so an underlying with any recorded
        # action has no priced contracts until that is modelled.
        self._with_actions = frozenset(schedule_ids)
        self._manifest = CapabilityManifest(
            adapter="synthetic",
            version=f"{GENERATOR_VERSION}.{PRICING_VERSION}",
            venue="SIM",
            kind="MARKET_DATA",
            asset_classes=frozenset(i.asset_class for i in self._instruments()),
            supports_streaming=True,
            data_source=models.DataSource.SYNTHETIC,
            simulated=True,
            notes="Generated prices. Not a real market.",
            extra={"candle_intervals": "1m,5m,15m,1h,1d"},
        )

    def _instruments(self) -> list[models.Instrument]:
        return [
            i
            for i in self._master.all()
            if self._master.profile(i.instrument_id) is not None or self._underlying(i) is not None
        ]

    def _underlying(
        self, instrument: models.Instrument
    ) -> tuple[models.Instrument, SyntheticProfile] | None:
        """What a simulated future or option is priced from, or None when it is not one this
        feed can price."""
        if instrument.underlying_instrument_id is None or instrument.expiry is None:
            return None
        if instrument.data_source is not models.DataSource.SYNTHETIC:
            return None
        under = self._master.find(instrument.underlying_instrument_id)
        if under is None or under.instrument_id in self._with_actions:
            return None
        profile = self._master.profile(under.instrument_id)
        return None if profile is None else (under, profile)

    @property
    def manifest(self) -> CapabilityManifest:
        return self._manifest

    @property
    def market(self) -> SyntheticMarket:
        return self._market

    async def list_instruments(self) -> Sequence[models.Instrument]:
        return self._instruments()

    def _pair(self, instrument_id: str) -> tuple[models.Instrument, SyntheticProfile]:
        instrument = self._master.find(instrument_id)
        profile = self._master.profile(instrument_id)
        if instrument is None or profile is None:
            raise KeyError(f"{instrument_id} is not a synthetic instrument")
        return instrument, profile

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]:
        now = self._clock()
        quotes = []
        for instrument_id in instrument_ids:
            contract = self._master.find(instrument_id)
            priced_from = self._underlying(contract) if contract is not None else None
            if contract is not None and contract.underlying_instrument_id is not None:
                # A contract this feed cannot price has no quote. It is not an error, and
                # it must not cost the other instruments of the request theirs.
                derived = (
                    self._contract_quote(contract, *priced_from, now=now)
                    if priced_from is not None
                    else None
                )
                if derived is not None:
                    quotes.append(derived)
                continue
            quote = self._market.quote(*self._pair(instrument_id), now=now)
            if quote is not None:
                changes = self._changes.get(instrument_id)
                quotes.append(changes.quote_as_traded(quote) if changes else quote)
        return quotes

    async def stream_quotes(self, instrument_ids: Sequence[str]) -> AsyncIterator[models.Quote]:
        """One quote per instrument per second while its venue is open."""
        sent: dict[str, int] = {}
        while True:
            for quote in await self.get_quotes(instrument_ids):
                if sent.get(quote.instrument_id) != quote.sequence:
                    sent[quote.instrument_id] = quote.sequence
                    yield quote
            await asyncio.sleep(1)

    async def get_candles(
        self, instrument_id: str, interval: models.CandleInterval, start: datetime, end: datetime
    ) -> Sequence[models.Candle]:
        candles, _ = await self.get_candles_page(instrument_id, interval, start, end, limit=5000)
        return candles

    async def get_candles_page(
        self,
        instrument_id: str,
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        *,
        limit: int,
    ) -> tuple[list[models.Candle], datetime | None]:
        contract = self._master.find(instrument_id)
        priced_from = self._underlying(contract) if contract is not None else None
        if contract is not None and contract.underlying_instrument_id is not None:
            if priced_from is None:
                return [], None
            return await asyncio.to_thread(
                self._contract_candles, contract, *priced_from, interval, start, end, limit
            )
        instrument, profile = self._pair(instrument_id)
        # Building a day of prices is pure computation: keep it off the event loop.
        candles, following = await asyncio.to_thread(
            self._market.candles,
            instrument, profile, interval, start, end, now=self._clock(), limit=limit,
        )  # fmt: skip
        changes = self._changes.get(instrument_id)
        return (changes.as_traded(candles) if changes else candles), following

    # -- futures and options: priced from the underlying ---------------------------------

    @staticmethod
    def _to_tick(instrument: models.Instrument, raw: Decimal) -> Decimal:
        """A whole number of ticks and never below one: an option far from its strike is
        still quoted at the smallest price, not at nothing."""
        tick = instrument.tick_size
        return max(tick, (raw / tick).to_integral_value(ROUND_HALF_EVEN) * tick)

    def _price(
        self,
        contract: models.Instrument,
        profile: SyntheticProfile,
        spot: Decimal,
        at: datetime,
    ) -> Decimal:
        assert contract.expiry is not None
        t = pricing.years((contract.expiry - at).total_seconds())
        volatility = pricing.annual_volatility(profile.daily_volatility)
        return self._to_tick(contract, pricing.value(contract, spot, volatility, t))

    def _contract_quote(
        self,
        contract: models.Instrument,
        under: models.Instrument,
        profile: SyntheticProfile,
        *,
        now: datetime,
    ) -> models.Quote | None:
        """The contract's quote at ``now``. None before it was listed. From expiry on it is
        the final settlement value, timed at expiry, with nothing to trade against."""
        assert contract.expiry is not None and contract.listed_at is not None
        if now < contract.listed_at:
            return None
        expired = now >= contract.expiry
        source = self._market.quote(under, profile, now=contract.expiry if expired else now)
        if source is None or source.last is None:
            return None
        as_of = contract.expiry if expired else source.as_of
        last = self._price(contract, profile, source.last, as_of)
        bid = ask = bid_size = ask_size = None
        lot = contract.lot_size
        if not expired and source.bid is not None and source.ask is not None:
            tick = contract.tick_size
            if contract.asset_class is models.AssetClass.OPTION:
                width = last * _OPTION_SPREAD_BPS / 10000
            else:
                width = source.ask - source.bid
            half = max(1, int((width / (2 * tick)).to_integral_value(ROUND_HALF_EVEN))) * tick
            bid, ask = max(tick, last - half), last + half
            if bid >= ask:  # pragma: no cover - half is at least one tick
                ask = bid + tick
            bid_size = lot * (1 + int((source.bid_size or 0) / under.lot_size) % _DEPTH_STEPS)
            ask_size = lot * (1 + int((source.ask_size or 0) / under.lot_size) % _DEPTH_STEPS)
        return models.Quote(
            instrument_id=contract.instrument_id,
            bid=bid,
            ask=ask,
            last=last,
            bid_size=bid_size,
            ask_size=ask_size,
            volume=self._contract_volume(contract, source.volume),
            currency=contract.quote_currency,
            as_of=as_of,
            received_at=now.replace(microsecond=0),
            stale=False,
            data_source=models.DataSource.SYNTHETIC,
            sequence=int(as_of.timestamp()),
        )

    @staticmethod
    def _contract_volume(contract: models.Instrument, underlying: Decimal | None) -> Decimal:
        option = contract.asset_class is models.AssetClass.OPTION
        times = _OPTION_TURNOVER if option else _FUTURE_TURNOVER
        lots = int((underlying or Decimal(0)) * times / contract.lot_size)
        return contract.lot_size * lots

    def _contract_candles(
        self,
        contract: models.Instrument,
        under: models.Instrument,
        profile: SyntheticProfile,
        interval: models.CandleInterval,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> tuple[list[models.Candle], datetime | None]:
        """Candles of a contract, each worked out from the underlying's candle of the same
        time. None exist before the contract was listed or from its expiry on."""
        assert contract.expiry is not None and contract.listed_at is not None
        start, end = max(start, contract.listed_at), min(end, contract.expiry)
        if end <= start:
            return [], None
        source, following = self._market.candles(
            under, profile, interval, start, end, now=self._clock(), limit=limit
        )
        calendar = get_calendar(under.calendar or "24x7")
        minutes = INTERVAL_MINUTES[interval]
        rising = pricing.rises_with_underlying(contract)
        candles = []
        for bar in source:
            session = calendar.session_at(bar.start)
            closes = bar.start + timedelta(minutes=minutes) if minutes is not None else None
            if session is not None and (closes is None or closes > session.close):
                closes = session.close
            if closes is None:  # pragma: no cover - a candle starts inside a session
                continue
            opened = self._price(contract, profile, bar.open, bar.start)
            closed = self._price(contract, profile, bar.close, closes)
            # Time only takes value away, so the dearest moment of the bar is priced at its
            # start and the cheapest at its end.
            top = self._price(contract, profile, bar.high if rising else bar.low, bar.start)
            bottom = self._price(contract, profile, bar.low if rising else bar.high, closes)
            candles.append(
                models.Candle(
                    start=bar.start,
                    open=opened,
                    high=max(top, opened, closed),
                    low=min(bottom, opened, closed),
                    close=closed,
                    volume=self._contract_volume(contract, bar.volume),
                )
            )
        return candles, following

    async def get_option_chain(
        self, underlying_id: str, expiry: date | None
    ) -> models.OptionChain | None:
        """The open options on one underlying for one expiry, with the Greeks of the formula
        their prices come from. None when this feed prices nothing on the underlying."""
        under = self._master.find(underlying_id)
        profile = self._master.profile(underlying_id) if under is not None else None
        if under is None or profile is None or underlying_id in self._with_actions:
            return None
        now = self._clock()
        source = self._market.quote(under, profile, now=now)
        if source is None or source.last is None:
            return None
        open_now = [
            i
            for i in self._master.all()
            if i.underlying_instrument_id == underlying_id
            and i.expiry is not None
            and i.listed_at is not None
            and i.listed_at <= now < i.expiry
            and self._underlying(i) is not None
        ]
        options = [i for i in open_now if i.asset_class is models.AssetClass.OPTION]
        expiries = sorted({i.expiry for i in options if i.expiry is not None})
        volatility = pricing.annual_volatility(profile.daily_volatility)
        answer: dict[str, Any] = {
            "underlying_instrument_id": underlying_id, "underlying_price": source.last,
            "currency": under.quote_currency, "as_of": source.as_of, "expiries": [{"day": e.astimezone(UTC).date(), "expires_at": e} for e in expiries],
            "interest_rate": pricing.RATE, "volatility": volatility.quantize(Decimal("0.000001")),
            "model": f"BLACK_SCHOLES_EUROPEAN@{PRICING_VERSION}", "rows": [],
            "data_source": models.DataSource.SYNTHETIC, "simulated": True,
        }  # fmt: skip
        chosen = next(
            (e for e in expiries if expiry is None or e.astimezone(UTC).date() == expiry), None
        )
        if chosen is None:
            return models.OptionChain.model_validate(answer)
        listed = [o for o in options if o.expiry == chosen]
        future = next(
            (i for i in open_now
             if i.asset_class is models.AssetClass.FUTURE and i.expiry == chosen),
            None,
        )  # fmt: skip
        answer |= await asyncio.to_thread(
            self._chain, listed, future, under, profile, source.last, source.as_of, now=now
        )
        return models.OptionChain.model_validate(answer | {"expiry": chosen})

    def _chain(
        self,
        options: Sequence[models.Instrument],
        future: models.Instrument | None,
        under: models.Instrument,
        profile: SyntheticProfile,
        spot: Decimal,
        as_of: datetime,
        *,
        now: datetime,
    ) -> dict[str, Any]:
        """The rows of a chain and the future beside it: a few dozen prices and as many
        Greeks, worked out from what is handed in."""
        volatility = pricing.annual_volatility(profile.daily_volatility)
        rows: dict[Decimal, dict[str, Any]] = {}
        for option in options:
            assert option.strike is not None and option.expiry is not None
            quote = self._contract_quote(option, under, profile, now=now)
            call = option.option_type is models.OptionType.CALL
            intrinsic = max(spot - option.strike if call else option.strike - spot, Decimal(0))
            found = pricing.greeks(
                option, spot, volatility, pricing.years((option.expiry - as_of).total_seconds())
            )
            last = quote.last if quote is not None else None
            row = rows.setdefault(option.strike, {"strike": option.strike})
            row["call" if call else "put"] = {
                "instrument_id": option.instrument_id, "symbol": option.symbol,
                "bid": quote.bid if quote else None, "ask": quote.ask if quote else None,
                "last": last, "bid_size": quote.bid_size if quote else None,
                "ask_size": quote.ask_size if quote else None,
                "intrinsic_value": intrinsic,
                # Below zero for a put deep in the money: it can only be exercised at the
                # end, so its strike is worth less today than on the day it is paid.
                "time_value": None if last is None else last - intrinsic,
                "delta": found.delta if found else None, "gamma": found.gamma if found else None,
                "theta": found.theta if found else None, "vega": found.vega if found else None,
                "implied_volatility": volatility.quantize(Decimal("0.000001")) if found else None,
            }  # fmt: skip
        ahead = self._contract_quote(future, under, profile, now=now) if future else None
        return {
            "rows": [rows[strike] for strike in sorted(rows)],
            "lot_size": options[0].lot_size if options else None,
            "future_instrument_id": future.instrument_id if future else None,
            "future_price": ahead.last if ahead else None,
        }

    async def get_settlement_prices(
        self, instrument_id: str, first: date, last: date
    ) -> list[models.SettlementPrice]:
        """The price each completed session of a contract was settled at, oldest first.
        Nothing for an instrument that is not a contract this feed can price."""
        contract = self._master.find(instrument_id)
        priced_from = self._underlying(contract) if contract is not None else None
        if contract is None or priced_from is None:
            return []
        return await asyncio.to_thread(self._settlements, contract, *priced_from, first, last)

    def _settlements(
        self,
        contract: models.Instrument,
        under: models.Instrument,
        profile: SyntheticProfile,
        first: date,
        last: date,
    ) -> list[models.SettlementPrice]:
        assert contract.expiry is not None and contract.listed_at is not None
        calendar = get_calendar(under.calendar or "24x7")
        now = self._clock()
        sessions = []
        day = max(first, calendar.local_date(contract.listed_at))
        while day <= last:
            session = calendar.session(day)
            day += timedelta(days=1)
            if session is None or session.close <= contract.listed_at:
                continue
            if session.close > now or session.close > contract.expiry:
                break
            sessions.append(session)
        if not sessions:
            return []
        bars, _ = self._market.candles(
            under, profile, models.CandleInterval.field_1d, sessions[0].open, sessions[-1].close,
            now=now, limit=len(sessions) + 1,
        )  # fmt: skip
        closes = {bar.start: bar.close for bar in bars}
        volatility = pricing.annual_volatility(profile.daily_volatility)
        found = []
        for session in sessions:
            close = closes.get(session.open)
            if close is None:  # pragma: no cover - a completed session has a candle
                continue
            final = session.close == contract.expiry
            found.append(
                models.SettlementPrice(
                    instrument_id=contract.instrument_id,
                    trading_date=session.trading_date,
                    settled_at=session.close,
                    kind="FINAL" if final else "DAILY",
                    # The final value is exact, not rounded to the tick and not held up by
                    # it: an option that expires worthless is settled at nothing.
                    price=pricing.value(contract, close, volatility, Decimal(0))
                    if final
                    else self._price(contract, profile, close, session.close),
                    currency=contract.quote_currency,
                    underlying_price=close if final else None,
                    data_source=models.DataSource.SYNTHETIC,
                )
            )
        return found

    async def health(self) -> bool:
        return True
