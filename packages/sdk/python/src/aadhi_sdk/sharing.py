"""Whether a record holds figures that a price provider's terms forbid sharing.

Some providers let us use their prices but not show them, or anything worked out from them,
to third parties. The market data service is the authority: it serves a ``price_source``
(provider, venue, data_source, sharing) with every price, and a record carries it along as
``price_source`` or ``price_sources``. This module is the one rule that reads a record's
payloads and words the line every export of such a record must carry, so the Passport,
replay and evidence all say the same thing.

It fails closed. A source is open only when it says so, or is one of the kinds known to be
ours to share (generated prices and a user's own imported history). Anything else, and
anything not recognised, is not for sharing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

__all__ = ["NOT_FOR_SHARING", "OPEN", "OPEN_DATA_SOURCES", "is_restricted", "notice", "providers"]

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


def providers(payloads: Iterable[Any]) -> list[str] | None:
    """Names of the providers whose restricted prices these payloads were worked out from.

    None when nothing is restricted. An empty list when something is restricted but no
    provider is named."""
    found: list[str | None] = []
    for payload in payloads:
        _walk(payload, found)
    if not found:
        return None
    return sorted({name for name in found if name is not None})


def notice(payloads: Iterable[Any]) -> str | None:
    """The line an export of these payloads must carry, or None when it needs none."""
    names = providers(payloads)
    if names is None:
        return None
    if not names:
        who = _UNNAMED
    elif len(names) == 1:
        who = names[0]
    else:
        who = ", ".join(names[:-1]) + " and " + names[-1]
    return f"Contains figures derived from {who} prices. Not for sharing."
