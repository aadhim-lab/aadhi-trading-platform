"""Reads quotes and the public lists of instruments from Upstox (decision record 0096).

Two kinds of request, both ``GET``: the list of what an exchange trades, which is public, and
full quotes with the five best bids and asks, which need the owner's Analytics Token. That token
can only read, by Upstox's own rule. There is no order, account or holding call here. The token
is sent to one address, never logged and never part of an error.
"""

from __future__ import annotations

import base64
import codecs
import json
import re
import zlib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from aadhi_contracts import models
from aadhi_sdk.adapters import CapabilityManifest

__all__ = ["MOST_KEYS", "Listed", "Quoted", "Refused", "Unavailable", "UpstoxReader", "ends_at"]

QUOTES_URL = "https://api.upstox.com/v2/market-quote/quotes"
LISTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/"
EXCHANGES = ("NSE", "BSE")
MOST_KEYS = 500
_MOST_BYTES = 32 * 1024 * 1024
_MOST_UNPACKED = 128 * 1024 * 1024
_PIECE = 256 * 1024
_LONGEST_ROW = 2 * _PIECE
_BLANK = re.compile(r"[ \t\r\n]*")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{20,4096}")
_INDIA = timezone(timedelta(hours=5, minutes=30))


class Unavailable(Exception):
    """No usable answer. Carries no response content."""


class Refused(Unavailable):
    """The token is wrong, was revoked or has ended."""


@dataclass(frozen=True, slots=True)
class Listed:
    key: str
    segment: str
    """``NSE_EQ``, ``BSE_EQ``, ``NSE_FO`` or ``BSE_FO``."""
    kind: str
    isin: str | None
    underlying_key: str | None
    expiry: date | None


@dataclass(frozen=True, slots=True)
class Quoted:
    key: str
    bid: Decimal | None
    bid_size: Decimal | None
    ask: Decimal | None
    ask_size: Decimal | None
    as_of: datetime | None


def _positive(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


def _refuse(_: str) -> Any:
    raise ValueError("not a number")


def _parse(body: bytes) -> Any:
    try:
        return json.loads(body, parse_float=Decimal, parse_constant=_refuse)
    except (ValueError, RecursionError):
        raise Unavailable("the answer is not JSON") from None


def _best(side: Any) -> tuple[Decimal | None, Decimal | None]:
    """The first level with a price and a size. An empty side is all zeros."""
    first = side[0] if isinstance(side, list) and side and isinstance(side[0], dict) else {}
    price, size = _positive(first.get("price")), _positive(first.get("quantity"))
    return (price, size) if price is not None and size is not None else (None, None)


def _time(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment.astimezone(UTC) if moment.tzinfo is not None else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _expiry(value: Any) -> date | None:
    """The list gives milliseconds."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 10**13:
        return None
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)).astimezone(_INDIA).date()  # fmt: skip


def ends_at(token: str) -> datetime | None:
    """When the token says it ends, or nothing if it does not say. Not proof of anything: the
    signature is Upstox's to check. It tells the read-only token, which lasts a year, from the
    ordinary one, which can place orders and ends the next morning."""
    try:
        _, claims, _ = token.split(".")
        ends = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["exp"]
        return datetime.fromtimestamp(ends, UTC) if type(ends) is int else None
    except (ValueError, KeyError, TypeError, OverflowError, OSError, RecursionError):
        return None


class UpstoxReader:
    def __init__(self, token: str, *, client: httpx.AsyncClient | None = None) -> None:
        if not _TOKEN.fullmatch(token):
            raise ValueError("this is not an Upstox token")
        self._token = token
        self._client = client or httpx.AsyncClient(
            timeout=20.0, follow_redirects=False, headers={"User-Agent": "market-data-client"}
        )
        self._owns_client = client is None

    @property
    def manifest(self) -> CapabilityManifest:
        return CapabilityManifest(
            adapter="upstox",
            version="1",
            venue="NSE",
            kind="MARKET_DATA",
            asset_classes=frozenset({models.AssetClass.EQUITY, models.AssetClass.FUTURE}),
            countries=frozenset({"IN"}),
            supports_streaming=False,
            data_source=models.DataSource.EXCHANGE_PUBLIC_INTERNAL,
            simulated=False,
            notes="Quotes with the owner's own read-only token, for the owner only. No orders.",
            extra={"more_venues": "BSE"},
        )

    def __repr__(self) -> str:
        return "UpstoxReader()"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, url: str, *, most: int = _MOST_BYTES, **more: Any) -> bytes:
        try:
            response = await self._client.get(url, **more)
        except httpx.HTTPError as error:
            raise Unavailable(type(error).__name__) from None
        if response.status_code != 200:
            # 403 can also mean that this server's address is blocked, so only 401 is the token.
            sent_token = response.status_code == 401 and "authorization" in response.request.headers
            raise (Refused if sent_token else Unavailable)(f"status {response.status_code}")
        if len(response.content) > most:
            raise Unavailable("the answer is too large")
        return response.content

    async def listed(self, exchange: str) -> list[Listed]:
        """What the exchange trades today: shares and futures. The token is not sent."""
        if exchange not in EXCHANGES:
            raise ValueError("only NSE and BSE are read")
        body = await self._get(f"{LISTS_URL}{exchange}.json.gz", most=_MOST_UNPACKED)
        found = []
        for row in _rows(_unpacked(body)):
            if not isinstance(row, dict):
                continue
            key, segment = _text(row.get("instrument_key")), _text(row.get("segment"))
            kind = _text(row.get("instrument_type"))
            if key is None or kind is None or segment is None:
                continue
            if segment == f"{exchange}_EQ" or (segment == f"{exchange}_FO" and kind == "FUT"):
                found.append(Listed(key, segment, kind, _text(row.get("isin")), _text(row.get("underlying_key")), _expiry(row.get("expiry"))))  # fmt: skip
        return found

    async def quotes(self, keys: Sequence[str]) -> dict[str, Quoted]:
        """Best bid and ask by instrument key. One without a quote is left out."""
        if not 0 < len(keys) <= MOST_KEYS:
            raise ValueError(f"ask for 1 to {MOST_KEYS} instruments")
        body = await self._get(
            QUOTES_URL,
            params={"instrument_key": ",".join(keys)},
            headers={"Accept": "application/json", "Authorization": f"Bearer {self._token}"},
        )
        payload = _parse(body)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise Unavailable("the quotes are not a table")
        return {q.key: q for q in _quotes(data.values()) if q.key in set(keys)}


def _unpacked(body: bytes) -> Iterator[bytes]:
    """The file in small pieces. A server that also declares the file's gzip as a content
    encoding has it unpacked before it gets here."""
    if not body.startswith(b"\x1f\x8b"):
        yield from (body[at : at + _PIECE] for at in range(0, len(body), _PIECE))
        return
    unpack, packed, size = zlib.decompressobj(wbits=31), body, 0
    while not unpack.eof:
        try:
            piece = unpack.decompress(packed, _PIECE)
        except zlib.error:
            raise Unavailable("the list is not a gzip file") from None
        packed, size = unpack.unconsumed_tail, size + len(piece)
        if size > _MOST_UNPACKED:
            raise Unavailable("the list is too large")
        if not piece and not unpack.eof:
            raise Unavailable("the list is cut off")
        yield piece


def _rows(pieces: Iterable[bytes]) -> Iterator[Any]:
    """The entries of one JSON list, one at a time. A whole exchange as Python objects takes
    several hundred megabytes, more than the data container has."""
    decode = codecs.getincrementaldecoder("utf-8")().decode
    entry = json.JSONDecoder(parse_float=Decimal, parse_constant=_refuse)
    text, state = "", "start"
    for piece in pieces:
        try:
            text += decode(piece)
        except UnicodeDecodeError:
            raise Unavailable("the list is not text") from None
        at = 0
        while (at := _BLANK.match(text, at).end()) < len(text):  # type: ignore[union-attr]
            mark = text[at]
            if state == "start" and mark == "[":
                state, at = "first", at + 1
            elif state in {"first", "after"} and mark == "]":
                state, at = "end", at + 1
            elif state == "after" and mark == ",":
                state, at = "next", at + 1
            elif state in {"first", "next"}:
                try:
                    row, end = entry.raw_decode(text, at)
                except (ValueError, RecursionError):
                    row, end = None, len(text)
                if end == len(text):  # cut by the end of this piece, or not JSON at all
                    if end - at > _LONGEST_ROW:
                        raise Unavailable("the list is not JSON")
                    break
                yield row
                state, at = "after", end
            else:
                raise Unavailable("the answer is not a list of instruments")
        text = text[at:]
    if state != "end":
        raise Unavailable("the answer is not a list of instruments")


def _quotes(rows: Iterable[Any]) -> Iterable[Quoted]:
    for row in rows:
        key = _text(row.get("instrument_token")) if isinstance(row, dict) else None
        if key is None:
            continue
        depth = row.get("depth") if isinstance(row.get("depth"), dict) else {}
        bid, bid_size = _best(depth.get("buy"))
        ask, ask_size = _best(depth.get("sell"))
        yield Quoted(key, bid, bid_size, ask, ask_size, _time(row.get("timestamp")))
