"""What a token can read: shares on NSE, shares on BSE, and their futures.

    python -m aadhi_adapter_upstox.check < file-with-the-token

It reads two public lists of instruments and asks for quotes once. The report holds counts and
ages and no prices, because Upstox allows its data for the owner's own use only and a report is
easily passed on. It never prints the token.

It exits 0 when the token was accepted, also when some of the four kinds gave nothing: outside
trading hours bids and asks can be empty. It exits 3 when the token was refused, 1 when Upstox
could not be read and 2 when what it was given is not a read-only token: that is told by its end,
which must be readable and more than a week away.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from aadhi_adapter_upstox.reader import Listed, Quoted, Refused, Unavailable, UpstoxReader, ends_at

__all__ = ["main", "report"]

# Large companies whose shares trade on both exchanges and have futures, by ISIN: Reliance
# Industries, HDFC Bank, Infosys, ICICI Bank and Tata Consultancy Services.
COMPANIES = ("INE002A01018", "INE040A01034", "INE009A01021", "INE090A01021", "INE467B01029")
# Upstox's ordinary token can place orders and ends the next morning. The read-only one lasts a year.
LEAST_LEFT = timedelta(days=7)
_KINDS = {
    "NSE_EQ": "NSE shares", "BSE_EQ": "BSE shares", "NSE_FO": "NSE futures", "BSE_FO": "BSE futures",
}  # fmt: skip


_TOO_SHORT = (
    "not used: it ends within a week, like the ordinary token that can place orders. "
    "Make one on Upstox's Developer Apps page, tab Analytics"
)


def _wanted(listed: Sequence[Listed], today: date) -> list[Listed]:
    """The shares of the companies on both exchanges, and of each the future that ends next."""
    shares = [i for i in listed if i.segment.endswith("_EQ") and i.isin in COMPANIES]
    keys = {i.key for i in shares}
    futures: dict[tuple[str, str], Listed] = {}
    for one in listed:
        if one.expiry is None or one.expiry < today or one.underlying_key not in keys:
            continue
        place = (one.segment, one.underlying_key or "")
        known = futures.get(place)
        if known is None or known.expiry is None or one.expiry < known.expiry:
            futures[place] = one
    return [*shares, *futures.values()]


async def report(reader: UpstoxReader, *, clock: Callable[[], datetime]) -> dict[str, Any]:
    listed = [*await reader.listed("NSE"), *await reader.listed("BSE")]
    wanted = _wanted(listed, clock().date())
    if not wanted:
        raise Unavailable("none of the companies is on the lists")
    quotes = await reader.quotes([i.key for i in wanted])
    now = clock()

    def line(segment: str) -> dict[str, Any]:
        asked = [i for i in wanted if i.segment == segment]
        found: list[Quoted] = [quotes[i.key] for i in asked if i.key in quotes]
        ages = [int((now - q.as_of).total_seconds()) for q in found if q.as_of is not None]
        return {
            "asked_for": len(asked),
            "answered": len(found),
            "with_bid_and_ask": sum(q.bid is not None and q.ask is not None for q in found),
            "oldest_seconds": max(ages, default=None),
        }

    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "token": "accepted",
        **{name: line(segment) for segment, name in _KINDS.items()},
    }


async def _run(token: str, ends: datetime) -> dict[str, Any]:
    reader = UpstoxReader(token)
    try:
        found = await report(reader, clock=lambda: datetime.now(UTC))
        return {**found, "token_ends_on": ends.date().isoformat()}
    finally:
        await reader.aclose()


def main() -> int:
    token = sys.stdin.read(5000).strip()
    ends = ends_at(token)
    try:
        if ends is None:
            result, code = {"token": "not used: it does not say when it ends"}, 2
        elif ends < datetime.now(UTC) + LEAST_LEFT:
            result, code = {"token": _TOO_SHORT, "token_ends_on": ends.date().isoformat()}, 2
        else:
            result, code = asyncio.run(_run(token, ends)), 0
    except ValueError:
        result, code = {"token": "this does not look like a token"}, 2
    except Refused:
        result, code = {"token": "refused: it is wrong, was revoked or has ended"}, 3
    except Unavailable as error:
        result, code = {"token": "not checked", "reason": str(error)}, 1
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
