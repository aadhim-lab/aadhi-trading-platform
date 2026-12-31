"""The instrument master: canonical instruments with their trading rules.

One record per (venue, symbol). The same symbol on two venues is two instruments, and an
ISIN is kept so a reused symbol is never mistaken for the security it used to name.

The beta universe is a reviewed file, ``seed/instruments.json``. Its identifiers were issued
once by ``aadhi_sdk.ids.new_id`` and are fixed, so every service, test and export refers to
the same instrument by the same ID. Four kinds of instrument are in it:

- venue ``SIM``, data source ``SYNTHETIC``: fictional instruments priced by the synthetic
  market generator. These are what paper trading and backtests run on.
- venue ``SIM2``, a second simulated exchange that lists some of the same things (ADR 0094).
- venues ``NSE`` and ``BSE``, data source ``USER_HISTORY``: reference records for mapping a
  user's imported trades. No prices are served for them, because no licence allows it yet.
- venues added by price adapters (WP-06), data source ``EXCHANGE_PUBLIC_INTERNAL``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from importlib import resources
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.calendars import get_calendar
from aadhi_sdk.ids import is_valid_id
from aadhi_sdk.money import to_decimal

__all__ = ["InstrumentMaster", "SyntheticProfile", "load_seed"]


@dataclass(frozen=True, slots=True)
class SyntheticProfile:
    """How the generator prices one synthetic instrument. Exact decimals throughout."""

    base_price: Decimal
    daily_volatility: Decimal
    spread_bps: Decimal
    volume_per_minute: Decimal
    overnight_gap_ratio: Decimal
    mirrors: str | None = None
    """The instrument this one is the same thing as, on another simulated exchange. Its price
    follows that one's, with gaps of the generator's own making (ADR 0094)."""
    gap_pct: Decimal = Decimal(0)
    """The widest such gap, in percent of the price."""

    @classmethod
    def from_seed(cls, data: dict[str, Any]) -> SyntheticProfile:
        profile = cls(
            mirrors=data.get("mirrors"),
            **{key: to_decimal(value) for key, value in data.items() if key != "mirrors"},
        )
        if profile.base_price <= 0 or profile.daily_volatility <= 0:
            raise ValueError("a synthetic profile needs a positive price and volatility")
        if not 0 <= profile.overnight_gap_ratio < 1:
            raise ValueError("overnight_gap_ratio must be in [0, 1)")
        if not 0 <= profile.gap_pct <= 10 or (profile.mirrors is None and profile.gap_pct):
            raise ValueError("gap_pct must be from 0 to 10 and belongs to a mirrored instrument")
        return profile


def _check(instrument: models.Instrument) -> None:
    """Refuse a record whose trading rules could not be used to validate an order."""
    where = f"{instrument.venue}:{instrument.symbol}"
    if not is_valid_id(instrument.instrument_id, "instrument"):
        raise ValueError(f"{where}: not an instrument ID")
    if instrument.tick_size <= 0 or instrument.lot_size <= 0:
        raise ValueError(f"{where}: tick and lot size must be positive")
    if instrument.min_quantity is not None and instrument.min_quantity % instrument.lot_size:
        raise ValueError(f"{where}: minimum quantity must be a whole number of lots")
    if instrument.contract_multiplier is not None and instrument.contract_multiplier <= 0:
        raise ValueError(f"{where}: contract multiplier must be positive")
    if instrument.calendar is None:
        raise ValueError(f"{where}: a trading calendar is required")
    get_calendar(instrument.calendar)
    derivative = instrument.asset_class in {models.AssetClass.FUTURE, models.AssetClass.OPTION}
    if derivative and instrument.expiry is None:
        raise ValueError(f"{where}: a derivative needs an expiry")
    option = instrument.asset_class is models.AssetClass.OPTION
    terms = (instrument.option_type, instrument.strike, instrument.exercise_style)
    if not option and any(term is not None for term in terms):
        raise ValueError(f"{where}: only an option has a strike, a type and an exercise style")
    if instrument.underlying_instrument_id is None:
        if option:
            raise ValueError(f"{where}: an option needs an underlying")
        return
    # A contract with an underlying is priced from it, so every term must be there.
    if not derivative:
        raise ValueError(f"{where}: only a future or an option has an underlying")
    if instrument.settlement_type is None or instrument.listed_at is None:
        raise ValueError(f"{where}: a contract needs a settlement type and a listing time")
    if instrument.expiry is None or instrument.listed_at >= instrument.expiry:
        raise ValueError(f"{where}: a contract must be listed before it expires")
    if option and (
        instrument.option_type is None
        or instrument.exercise_style is None
        or instrument.strike is None
        or instrument.strike <= 0
    ):
        raise ValueError(f"{where}: an option needs a type, an exercise style and a strike")


SortKey = tuple[str, str, str]  # (venue, symbol, instrument_id)


def _encode_cursor(key: SortKey) -> str:
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> SortKey:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        venue, symbol, instrument_id = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except Exception:
        raise ValueError("cursor is not valid") from None
    if not all(isinstance(part, str) for part in (venue, symbol, instrument_id)):
        raise ValueError("cursor is not valid")
    return venue, symbol, instrument_id


def _sort_key(instrument: models.Instrument) -> SortKey:
    return instrument.venue, instrument.symbol, instrument.instrument_id


class InstrumentMaster:
    """Read-only lookup over the instrument records."""

    def __init__(
        self,
        instruments: Iterable[models.Instrument],
        profiles: dict[str, SyntheticProfile] | None = None,
    ) -> None:
        self._by_id: dict[str, models.Instrument] = {}
        self._by_key: dict[tuple[str, str], models.Instrument] = {}
        self._profiles = dict(profiles or {})
        for instrument in instruments:
            self.add(instrument)
        for instrument_id in self._profiles:
            if self.get(instrument_id).data_source is not models.DataSource.SYNTHETIC:
                raise ValueError("only a SYNTHETIC instrument may have a synthetic profile")
            self._check_mirror(instrument_id)

    def _check_mirror(self, instrument_id: str) -> None:
        """What mirrors another instrument is that same thing, on another exchange."""
        mirrored = self._profiles[instrument_id].mirrors
        if mirrored is None:
            return
        one, other = self.get(instrument_id), self.get(mirrored)
        origin = self._profiles.get(mirrored)
        same = ("symbol", "asset_class", "base_currency", "quote_currency", "calendar")
        if origin is None or origin.mirrors is not None or one.venue == other.venue:
            raise ValueError(f"{one.venue}:{one.symbol} mirrors nothing it could follow")
        if any(getattr(one, name) != getattr(other, name) for name in same):
            raise ValueError(f"{one.venue}:{one.symbol} is not what it mirrors")

    def add(self, instrument: models.Instrument, profile: SyntheticProfile | None = None) -> None:
        _check(instrument)
        key = (instrument.venue, instrument.symbol)
        if instrument.instrument_id in self._by_id or key in self._by_key:
            raise ValueError(f"duplicate instrument {key[0]}:{key[1]}")
        self._by_id[instrument.instrument_id] = instrument
        self._by_key[key] = instrument
        if profile is not None:
            if instrument.data_source is not models.DataSource.SYNTHETIC:
                raise ValueError("only a SYNTHETIC instrument may have a synthetic profile")
            self._profiles[instrument.instrument_id] = profile

    def replace(self, instrument: models.Instrument) -> None:
        """Put a changed record in place of the one with the same ID, venue and symbol."""
        _check(instrument)
        key = (instrument.venue, instrument.symbol)
        current = self._by_id.get(instrument.instrument_id)
        if current is None or (current.venue, current.symbol) != key:
            raise ValueError(f"no instrument {key[0]}:{key[1]} to replace")
        self._by_id[instrument.instrument_id] = instrument
        self._by_key[key] = instrument

    def __len__(self) -> int:
        return len(self._by_id)

    def find(self, instrument_id: str) -> models.Instrument | None:
        return self._by_id.get(instrument_id)

    def get(self, instrument_id: str) -> models.Instrument:
        try:
            return self._by_id[instrument_id]
        except KeyError:
            raise KeyError(f"unknown instrument {instrument_id}") from None

    def by_symbol(self, venue: str, symbol: str) -> models.Instrument | None:
        return self._by_key.get((venue, symbol))

    def by_isin(self, venue: str, isin: str) -> models.Instrument | None:
        for instrument in self._by_id.values():
            if instrument.venue == venue and instrument.isin == isin:
                return instrument
        return None

    def profile(self, instrument_id: str) -> SyntheticProfile | None:
        return self._profiles.get(instrument_id)

    def all(self) -> Sequence[models.Instrument]:
        return [self._by_key[key] for key in sorted(self._by_key)]

    def search(
        self,
        *,
        q: str | None = None,
        asset_class: models.AssetClass | None = None,
        venue: str | None = None,
        underlying_instrument_id: str | None = None,
        status: str | None = None,
        sources: frozenset[models.DataSource] | None = None,
        cursor: str | None = None,
        limit: int = 50,
        extra: Sequence[models.Instrument] = (),
    ) -> tuple[list[models.Instrument], str | None]:
        """One page ordered by venue then symbol, and the cursor of the next page.

        ``q`` matches the start of the symbol, an exact ISIN, or any part of the name,
        ignoring case. ``sources`` limits the result to what the caller may see. ``extra``
        are the caller's own registered instruments, searched together with the master.
        An expired future or option is left out unless ``status`` asks for ``DELISTED``.
        """
        after = _decode_cursor(cursor) if cursor else None
        needle = (q or "").strip().casefold()
        page: list[models.Instrument] = []
        for item in sorted([*self._by_id.values(), *extra], key=_sort_key):
            if after is not None and _sort_key(item) <= after:
                continue
            if sources is not None and item.data_source not in sources:
                continue
            if venue is not None and item.venue.casefold() != venue.casefold():
                continue
            if asset_class is not None and item.asset_class is not asset_class:
                continue
            if (
                underlying_instrument_id is not None
                and item.underlying_instrument_id != underlying_instrument_id
            ):
                continue
            if status is not None and item.status.value != status:
                continue
            if (
                status is None
                and item.underlying_instrument_id is not None
                and item.status.value == "DELISTED"
            ):
                continue  # years of expired contracts are listed only when asked for
            if needle and not (
                item.symbol.casefold().startswith(needle)
                or (item.isin or "").casefold() == needle
                or needle in (item.name or "").casefold()
            ):
                continue
            if len(page) == limit:
                return page, _encode_cursor(_sort_key(page[-1]))
            page.append(item)
        return page, None


def load_seed() -> InstrumentMaster:
    """The reviewed beta universe shipped with the service."""
    raw = json.loads(
        resources.files("aadhi_data").joinpath("seed/instruments.json").read_text("utf-8")
    )
    instruments = []
    profiles = {}
    for entry in raw["instruments"]:
        synthetic = entry.pop("synthetic", None)
        instrument = models.Instrument.model_validate(entry)
        instruments.append(instrument)
        if synthetic is not None:
            profiles[instrument.instrument_id] = SyntheticProfile.from_seed(synthetic)
    return InstrumentMaster(instruments, profiles)
