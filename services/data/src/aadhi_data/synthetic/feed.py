"""The synthetic market as a price feed, behind the same interface as any exchange adapter."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime

from aadhi_contracts import models
from aadhi_sdk.adapters import CapabilityManifest

from aadhi_data.adjustment import ShareChanges, share_changes
from aadhi_data.clock import Clock, system_clock
from aadhi_data.corporate_actions import load_schedule
from aadhi_data.instruments import InstrumentMaster, SyntheticProfile
from aadhi_data.synthetic.model import GENERATOR_VERSION, SyntheticMarket

__all__ = ["SyntheticFeed"]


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
        for instrument_id, actions in (load_schedule() if schedule is None else schedule).items():
            instrument = master.find(instrument_id)
            if instrument is not None and (found := share_changes(instrument, actions)):
                self._changes[instrument_id] = found
        self._manifest = CapabilityManifest(
            adapter="synthetic",
            version=str(GENERATOR_VERSION),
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
        return [i for i in self._master.all() if self._master.profile(i.instrument_id) is not None]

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
        instrument, profile = self._pair(instrument_id)
        # Building a day of prices is pure computation: keep it off the event loop.
        candles, following = await asyncio.to_thread(
            self._market.candles,
            instrument, profile, interval, start, end, now=self._clock(), limit=limit,
        )  # fmt: skip
        changes = self._changes.get(instrument_id)
        return (changes.as_traded(candles) if changes else candles), following

    async def health(self) -> bool:
        return True
