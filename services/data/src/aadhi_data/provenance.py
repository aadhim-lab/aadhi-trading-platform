"""Whose prices an answer holds, and the line that must stay with them (V3-14.05).

Every instrument, quote, chart and settlement price this service gives out says who the
price comes from and whether it may be shown to third parties. This service is the
authority: the order manager, VORO and the Passport copy ``price_source`` into their
records. Which kinds of source are open is decided by the one rule in ``aadhi_sdk.sharing``;
anything not known to be open is not for sharing.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Final, TypedDict

from aadhi_contracts import models
from aadhi_sdk import sharing

__all__ = ["Marks", "marked", "marks", "price_source", "sharing_notice"]

# Generated prices and a person's own records come from no provider: this is what is printed.
_OPEN_NAMES: Final = {
    models.DataSource.SYNTHETIC: "Simulated market",
    models.DataSource.USER_HISTORY: "Own records",
}


class Marks(TypedDict):
    """The two fields every answer with prices carries."""

    price_source: models.PriceSource
    sharing_notice: str | None


@lru_cache(maxsize=256)
def _marks(data_source: models.DataSource, venue: str) -> tuple[models.PriceSource, str | None]:
    wire = {
        "provider": _OPEN_NAMES.get(data_source) or sharing.PROVIDER_NAMES.get(venue, venue),
        "venue": venue,
        "data_source": data_source.value,
    }
    wire["sharing"] = sharing.NOT_FOR_SHARING if sharing.is_restricted(wire) else sharing.OPEN
    return models.PriceSource.model_validate(wire), sharing.record_notice([{"price_source": wire}])


def marks(instrument: models.Instrument) -> Marks:
    source, notice = _marks(instrument.data_source, instrument.venue)
    return {"price_source": source, "sharing_notice": notice}


def price_source(instrument: models.Instrument) -> models.PriceSource:
    return marks(instrument)["price_source"]


def sharing_notice(instrument: models.Instrument) -> str | None:
    """The line for this instrument's prices, or None when they may be shared."""
    return marks(instrument)["sharing_notice"]


def marked(instrument: models.Instrument) -> models.Instrument:
    return instrument.model_copy(update=marks(instrument))
