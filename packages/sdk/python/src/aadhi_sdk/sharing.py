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

from collections.abc import Iterable
from typing import Final

__all__ = ["PROVIDER_NAMES", "RESTRICTED_DATA_SOURCES", "notice", "restricted_source", "sources"]

RESTRICTED_DATA_SOURCES: Final = frozenset({"EXCHANGE_PUBLIC_INTERNAL"})

PROVIDER_NAMES: Final = {"COINDCX": "CoinDCX"}
"""How a provider is written in the notice. A code not listed here is written as it is."""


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
    if not names:
        return None
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"Contains figures derived from {listed} prices. Not for sharing."
