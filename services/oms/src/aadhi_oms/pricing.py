"""Where the price behind an order came from, for the order's record.

Some providers let the platform use their prices but forbid showing them, or anything
worked out from them, to third parties. The market data service says whose price an
instrument has (``price_source``). The order manager copies that into the first event of
every record it starts, so each export of the record can be marked.

- The source comes from the market data service only, never from the caller's request.
- Only sources that are not open to share are recorded. A record on generated prices or on
  a person's own imported history keeps exactly the form it had before.
- It fails closed: a source that does not say it is open, or a kind of price this module
  does not know, is recorded as not for sharing. Which is which is decided by the one rule
  in ``aadhi_sdk.sharing``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk import canonical, sharing

__all__ = ["UNKNOWN", "mark", "merged", "notice", "restricted_sources", "seal"]

# Printed names, until the market data service names the provider itself.
_PROVIDERS: Final = {"COINDCX": "CoinDCX"}
_UNNAMED: Final = "exchange"
# When the market data service cannot say whose price it is, the record says so and is
# treated as not for sharing: marking too much is safe, marking too little is not.
UNKNOWN: Final[dict[str, Any]] = {
    "provider": _UNNAMED,
    "venue": "UNKNOWN",
    "data_source": "UNKNOWN",
    "sharing": sharing.NOT_FOR_SHARING,
}


def _wire(source: Any) -> dict[str, Any]:
    return dict(source.to_wire() if hasattr(source, "to_wire") else source)


def _kind(thing: Any) -> str | None:
    kind = getattr(thing, "data_source", None)
    return None if kind is None else str(getattr(kind, "value", kind))


def restricted_sources(
    instrument: models.Instrument, quote: models.Quote | None = None
) -> list[dict[str, Any]]:
    """The price sources of an instrument that may not be shared, as the data service states
    them. Empty when its prices are open."""
    named = [
        _wire(source)
        for source in (getattr(instrument, "price_source", None), getattr(quote, "price_source", None))
        if source is not None
    ]  # fmt: skip
    found = [source for source in named if sharing.is_restricted(source)]
    if not named:
        # The data service does not name the source yet: the kind of price decides.
        kinds = [k for k in (_kind(instrument), _kind(quote)) if k is not None]
        closed = [k for k in kinds if k not in sharing.OPEN_DATA_SOURCES]
        if closed or not kinds:
            found = [
                {
                    "provider": _PROVIDERS.get(instrument.venue, _UNNAMED),
                    "venue": instrument.venue,
                    "data_source": closed[0] if closed else "UNKNOWN",
                    "sharing": sharing.NOT_FOR_SHARING,
                }
            ]
    unique: list[dict[str, Any]] = []
    for source in found:
        if source not in unique:
            unique.append(source)
    return unique


def mark(candidate: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Put the restricted sources and the line every copy must carry on a candidate. With
    none, the candidate is returned as it is: no key is added."""
    if not sources:
        return candidate
    return candidate | {
        "price_sources": sources,
        "sharing_notice": sharing.record_notice([{"price_sources": sources}]),
    }


_FIELDS: Final = ("price_sources", "sharing_notice")


def seal(candidate: models.OpportunityCandidate) -> dict[str, Any]:
    """The candidate as it is recorded, with its hash. A candidate that names no restricted
    source carries neither field at all, not even empty, so that a record on open prices has
    exactly the form and the hash it had before these fields existed."""
    wire: dict[str, Any] = candidate.to_wire()
    if not wire.get("price_sources"):
        for name in _FIELDS:
            wire.pop(name, None)
    wire["candidate_hash"] = canonical.hash_excluding(wire, "candidate_hash")
    return wire


def merged(*groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every distinct source of the groups, in a fixed order. Nothing is ever dropped."""
    seen = {canonical.sha256_hex(source): dict(source) for group in groups for source in group}
    return [seen[key] for key in sorted(seen)]


def notice(sources: Iterable[dict[str, Any]] | None) -> str | None:
    """The line that must stay with figures worked out from these sources, or None."""
    found = list(sources or [])
    return sharing.record_notice([{"price_sources": found}]) if found else None
