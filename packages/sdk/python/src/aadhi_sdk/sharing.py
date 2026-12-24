"""Which figures may not be passed on, and the line that says so.

Some market data providers allow their prices to be used inside the workspace that receives
them and forbid showing those prices, or anything worked out from them, to anyone else
(decision record 0015). The market data service marks such an instrument with data source
``EXCHANGE_PUBLIC_INTERNAL``; its venue names the provider.

A service that records a figure for such an instrument keeps the provider's code with the
record (``restricted_source``), and every report or export that contains such a figure
carries ``notice``. The notice is a label: it does not make a figure shareable, and its
absence says only that no recorded figure came from a restricted provider.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

__all__ = [
    "NOT_FOR_SHARING",
    "OPEN",
    "OPEN_DATA_SOURCES",
    "PROVIDER_NAMES",
    "RESTRICTED_DATA_SOURCES",
    "is_restricted",
    "notice",
    "record_notice",
    "record_providers",
    "restricted_source",
    "sources",
]

RESTRICTED_DATA_SOURCES: Final = frozenset({"EXCHANGE_PUBLIC_INTERNAL"})

PROVIDER_NAMES: Final = {"COINDCX": "CoinDCX"}
"""How a provider is written in the notice. A code not listed here is written as it is."""


def _line(names: list[str]) -> str:
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"Contains figures derived from {listed} prices. Not for sharing."


def restricted_source(data_source: str | None, venue: str | None) -> str | None:
    """The provider's code when the instrument's prices may not be passed on, else None."""
    if data_source in RESTRICTED_DATA_SOURCES and venue:
        return venue
    return None


def sources(found: Iterable[str | None]) -> list[str]:
    """The distinct provider codes among ``found``, in a fixed order."""
    return sorted({code for code in found if code})


def notice(found: Iterable[str | None]) -> str | None:
    """The line a report or export must carry, or None when nothing in it is restricted."""
    names = [PROVIDER_NAMES.get(code, code) for code in sources(found)]
    return _line(names) if names else None


# -- signed records ----------------------------------------------------------------------
#
# A signed record (a decision's Passport events, a replay of them, VORO's evidence) is not
# a table with one instrument per row: its figures sit in payloads written by several
# services. Such a record carries the market data service's own ``price_source`` (provider,
# venue, data_source, sharing) as ``price_source`` or ``price_sources``, and these functions
# read every payload for it. They fail closed: a source is open only when it says so, or is
# generated prices or a user's own imported history. Anything else, and anything not
# recognised, is not for sharing.

OPEN: Final = "OPEN"
NOT_FOR_SHARING: Final = "NOT_FOR_SHARING"
# Generated prices and a user's own imported history. Every other kind of source is restricted.
OPEN_DATA_SOURCES: Final = frozenset({"SYNTHETIC", "USER_HISTORY"})
_SOURCE_KEYS: Final = ("price_source", "price_sources")
# A provider's name is printed on exports, so only a plain name is ever printed.
_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&-]{0,39}")
_UNNAMED: Final = "exchange"


def is_restricted(source: Mapping[str, Any]) -> bool:
    """True unless this price source is known to be open."""
    sharing = source.get("sharing")
    if sharing is not None:
        return bool(sharing != OPEN)
    return source.get("data_source") not in OPEN_DATA_SOURCES


def _walk(value: Any, found: list[str | None]) -> None:
    if isinstance(value, Mapping):
        for key, inner in value.items():
            if key in _SOURCE_KEYS:
                entries = inner if isinstance(inner, list) else [inner]
                for entry in entries:
                    if isinstance(entry, Mapping):
                        if is_restricted(entry):
                            name = entry.get("provider")
                            named = isinstance(name, str) and _NAME.fullmatch(name) is not None
                            found.append(name if named else None)
                    elif isinstance(entry, str):
                        # A bare provider code, as reports and cost analyses keep it. An
                        # empty one names nothing.
                        if entry:
                            name = PROVIDER_NAMES.get(entry, entry)
                            found.append(name if _NAME.fullmatch(name) else None)
                    elif entry is not None:
                        # Not a price source we can read: treat it as restricted.
                        found.append(None)
                continue
            if key == "data_source" and inner is not None and inner not in OPEN_DATA_SOURCES:
                found.append(None)
            _walk(inner, found)
    elif isinstance(value, list | tuple):
        for inner in value:
            _walk(inner, found)


def record_providers(payloads: Iterable[Any]) -> list[str] | None:
    """Names of the providers whose restricted prices these payloads were worked out from.

    None when nothing is restricted. An empty list when something is restricted but no
    provider is named."""
    found: list[str | None] = []
    for payload in payloads:
        _walk(payload, found)
    if not found:
        return None
    return sorted({name for name in found if name is not None})


def record_notice(payloads: Iterable[Any]) -> str | None:
    """The line an export of these payloads must carry, or None when it needs none."""
    names = record_providers(payloads)
    if names is None:
        return None
    return _line(names or [_UNNAMED])
