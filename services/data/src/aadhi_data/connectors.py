"""What each connector supports, and the check that holds every request to it
(Version 3.0 sections 2.1 and 14.2).

A connector's capability manifest is a promise. This module turns the manifests of the
feeds that are switched on into one table, publishes it (``listConnectors``) and enforces
it: a request for an asset class or candle interval a connector did not declare is refused
with ``UNSUPPORTED_OPERATION`` before the connector is called. Anything not declared is
not supported.

Three kinds of row:

- a venue with a price feed switched on: ``AVAILABLE`` when every signed-in user may see
  its prices, ``INTERNAL_TESTING`` when only our own testers may;
- NSE and BSE reference records, which have no price: ``REFERENCE_ONLY``;
- a venue whose instruments are in the master but whose feed is not switched on: ``OFF``.

No row is ever described as certified or live-approved, and none can place an order.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.adapters import CapabilityManifest
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError

from aadhi_data.entitlements import visible_sources
from aadhi_data.instruments import InstrumentMaster

__all__ = ["CapabilityTable"]

_OPEN_TO_ALL = frozenset({models.DataSource.SYNTHETIC})
_MARKET_DATA = "MARKET_DATA"


def _intervals(manifest: CapabilityManifest) -> list[models.CandleInterval]:
    """Intervals a manifest declares. An unknown name is ignored: it cannot be served."""
    declared = {part.strip() for part in manifest.extra.get("candle_intervals", "").split(",")}
    return [interval for interval in models.CandleInterval if interval.value in declared]


def _venues(manifest: CapabilityManifest) -> list[str]:
    """The venue a connector stands for, and any other it says it serves as well."""
    more = manifest.extra.get("more_venues", "").split(",")
    return [manifest.venue, *(venue for venue in more if venue)]


def _from_manifest(manifest: CapabilityManifest) -> models.Connector:
    if manifest.kind != _MARKET_DATA or manifest.data_source is None:
        raise ValueError(f"{manifest.adapter} is not a market data connector")
    if manifest.order_types or manifest.time_in_force:
        raise ValueError(f"{manifest.adapter} declares order handling, which a feed may not")
    open_to_all = manifest.data_source in _OPEN_TO_ALL
    return _row(
        adapter=manifest.adapter,
        version=manifest.version,
        venue=manifest.venue,
        kind="MARKET_DATA",
        status="AVAILABLE" if open_to_all else "INTERNAL_TESTING",
        data_source=manifest.data_source,
        asset_classes=sorted(manifest.asset_classes, key=lambda a: a.value),
        quotes=True,
        candle_intervals=_intervals(manifest),
        streaming=manifest.supports_streaming,
        simulated=manifest.simulated,
        notes=manifest.notes or None,
    )


def _row(**fields: Any) -> models.Connector:
    """Build a row. ``orders`` is fixed here: no market data connector can place an order."""
    return models.Connector.model_validate({**fields, "orders": False})


class CapabilityTable:
    """The eligibility table: one row per venue, built once when the service starts."""

    def __init__(
        self,
        master: InstrumentMaster,
        feeds: Mapping[models.DataSource, Any],
        *,
        cross_checked: Collection[models.DataSource] = (),
    ) -> None:
        rows: dict[str, models.Connector] = {}
        for source, feed in feeds.items():
            row = _from_manifest(feed.manifest)
            row = row.model_copy(update={"cross_checked": source in cross_checked})
            if row.data_source is not source:
                raise ValueError(f"{row.adapter} is registered under a source it does not declare")
            for venue in _venues(feed.manifest):
                if venue in rows:
                    raise ValueError(f"two connectors declare venue {venue}")
                rows[venue] = row.model_copy(update={"venue": venue})
        by_venue: dict[str, list[models.Instrument]] = {}
        for instrument in master.all():
            by_venue.setdefault(instrument.venue, []).append(instrument)
        for venue, instruments in by_venue.items():
            if venue in rows:
                continue
            source = instruments[0].data_source
            reference = source is models.DataSource.USER_HISTORY
            rows[venue] = _row(
                adapter="user-history" if reference else venue.lower(),
                version="1",
                venue=venue,
                kind="REFERENCE" if reference else "MARKET_DATA",
                status="REFERENCE_ONLY" if reference else "OFF",
                data_source=source,
                asset_classes=sorted({i.asset_class for i in instruments}, key=lambda a: a.value),
                quotes=False,
                candle_intervals=[],
                streaming=False,
                simulated=False,
                notes=(
                    "Instrument records for imported history. No prices."
                    if reference
                    else "Not switched on."
                ),
            )
        self._rows = dict(sorted(rows.items()))

    def visible(self, principal: Principal) -> models.ConnectorList:
        allowed = visible_sources(principal)
        return models.ConnectorList(
            items=[row for row in self._rows.values() if row.data_source in allowed]
        )

    def row(self, venue: str) -> models.Connector | None:
        return self._rows.get(venue)

    def serves_prices(self, instrument: models.Instrument) -> bool:
        """True when a switched-on connector stands behind this instrument's prices."""
        row = self._rows.get(instrument.venue)
        return row is not None and row.quotes and row.data_source is instrument.data_source

    def require(
        self, instrument: models.Instrument, interval: models.CandleInterval | None = None
    ) -> None:
        """Refuse what the instrument's connector did not declare. Call before the feed."""
        row = self._rows.get(instrument.venue)
        if row is None or not row.quotes or row.data_source is not instrument.data_source:
            return  # no price connector: the caller answers "no price", which is not an error
        if instrument.asset_class not in row.asset_classes:
            raise ApiError.unsupported(
                f"The {row.venue} connector does not support {instrument.asset_class.value}."
            )
        if interval is not None and interval not in row.candle_intervals:
            raise ApiError.unsupported(
                f"The {row.venue} connector does not serve {interval.value} candles."
            )
