"""What an adapter must provide (Version 3.0 section 14.2).

Adapters live in ``adapters/<name>`` and keep venue- and broker-specific details out of the
services, so adding a broker or exchange means adding an adapter, not changing a service.

Three separate roles, deliberately not one interface:

- ``MarketDataAdapter``  prices only. Has no way to place an order.
- ``ImportParser``       reads files a user exported from a broker. Read-only.
- ``ExecutionVenue``     accepts orders. The only implementation allowed is the simulated
                         venue in ``adapters/paper``; ``tests/guards`` enforces that.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import BinaryIO, Protocol, runtime_checkable

from aadhi_contracts import models

__all__ = [
    "CapabilityManifest",
    "ExecutionVenue",
    "ImportParser",
    "MarketDataAdapter",
    "ParsedImport",
]


@dataclass(frozen=True, slots=True)
class CapabilityManifest:
    """What an adapter supports. Anything not listed is rejected deterministically."""

    adapter: str
    version: str
    venue: str
    kind: str  # "MARKET_DATA" | "IMPORT" | "EXECUTION_SIMULATED"
    asset_classes: frozenset[models.AssetClass]
    order_types: frozenset[models.OrderType] = frozenset()
    time_in_force: frozenset[models.TimeInForce] = frozenset()
    countries: frozenset[str] = frozenset()
    supports_streaming: bool = False
    data_source: models.DataSource | None = None
    simulated: bool = True
    notes: str = ""
    certification_expires_at: datetime | None = None
    extra: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class MarketDataAdapter(Protocol):
    """Prices and instruments from one source. No order methods exist on this interface."""

    @property
    def manifest(self) -> CapabilityManifest: ...

    async def list_instruments(self) -> Sequence[models.Instrument]: ...

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]: ...

    def stream_quotes(self, instrument_ids: Sequence[str]) -> AsyncIterator[models.Quote]: ...

    async def get_candles(
        self, instrument_id: str, interval: models.CandleInterval, start: datetime, end: datetime
    ) -> Sequence[models.Candle]: ...

    async def health(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class ParsedImport:
    """Result of parsing one file. Nothing is stored by the parser itself."""

    source_sha256: str
    trades: Sequence[models.ImportedTrade]
    issues: Sequence[models.ImportIssue]
    rows_total: int


@runtime_checkable
class ImportParser(Protocol):
    """Turns a broker's exported file into normalised trades. Untrusted input, read-only."""

    @property
    def manifest(self) -> CapabilityManifest: ...

    @property
    def source(self) -> models.ImportSource: ...

    def parse(self, file: BinaryIO, *, account_id: str, import_id: str) -> ParsedImport: ...


@runtime_checkable
class ExecutionVenue(Protocol):
    """A venue that accepts orders. Only the simulated paper venue may implement this."""

    @property
    def manifest(self) -> CapabilityManifest: ...

    async def submit(self, order: models.Order) -> models.Order: ...

    async def query(self, account_id: str, client_order_id: str) -> models.Order | None: ...

    async def cancel(self, order: models.Order) -> models.Order: ...

    async def replace(self, order: models.Order, change: models.OrderReplace) -> models.Order: ...

    def stream_fills(self, account_id: str) -> AsyncIterator[models.Fill]: ...

    async def health(self) -> bool: ...
