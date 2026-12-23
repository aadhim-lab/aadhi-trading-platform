"""Headlines about an instrument, as links to the publishers (Version 3.0 section 1.1).

What is shown, and why it may be:

- Only a headline, the publisher's domain, a link, and when the article was first seen.
  No article text and no images are copied or loaded.
- The source is the GDELT Project's article search, whose terms allow any use and
  redistribution provided the GDELT Project is cited with a link. The citation travels
  with every answer (``source.attribution``). No exchange or broker site is read, and no
  page is scraped.
- Simulated instruments are fictional, so they have no news. Nothing is invented for them.

Everything that comes back is third-party text. It is cleaned of control and formatting
characters, cut to a fixed length and passed on as plain text. Nothing here interprets a
headline, and no price, order or risk decision reads one.

The source is off unless switched on. When it is slow, down or asks us to wait, the last
answer is served for a few hours with its age; after that the answer is "unavailable".
News never makes another request fail.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from aadhi_contracts import models
from aadhi_sdk.auth import Principal

from aadhi_data.clock import Clock, system_clock
from aadhi_data.market import MarketService

__all__ = ["GDELT", "GdeltNews", "NewsService", "NewsSource", "NewsUnavailable", "query_for"]

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT = models.NewsSource(
    name="GDELT",
    url="https://www.gdeltproject.org/",
    attribution="Headlines found by the GDELT Project (https://www.gdeltproject.org/). "
    "Each headline belongs to its publisher.",
)
MAX_TITLE = 300
MAX_URL = 2000
_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")
_WORDS = re.compile(r"[A-Za-z0-9&][A-Za-z0-9&.'-]*")
_SUFFIXES = {"ltd", "ltd.", "limited", "inc", "inc.", "corp", "corp.", "plc", "co", "co."}
_COINS = {"BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "XRP": "xrp ripple"}


class NewsUnavailable(Exception):
    """The source gave no usable answer. Carries no response content."""


class NewsSource(Protocol):
    @property
    def describes(self) -> models.NewsSource: ...

    async def search(self, query: str, limit: int) -> list[models.NewsItem]: ...


def query_for(instrument: models.Instrument) -> str | None:
    """The search for one instrument, or None when it cannot or must not be searched."""
    if instrument.data_source is models.DataSource.SYNTHETIC:
        return None  # fictional: there is no news about it
    if instrument.asset_class is models.AssetClass.CRYPTO_SPOT:
        coin = _COINS.get(instrument.base_currency or "")
        return f"({' OR '.join(coin.split())})" if coin and " " in coin else coin
    if instrument.asset_class not in {models.AssetClass.EQUITY, models.AssetClass.ETF}:
        return None
    if instrument.provisional or not instrument.name:
        return None  # only a ticker is known, and a bare ticker matches unrelated words
    words = [w for w in _WORDS.findall(instrument.name) if w.lower() not in _SUFFIXES]
    if not words or sum(len(w) for w in words) < 4:
        return None
    return f'"{" ".join(words)}" sourcecountry:india'


def _clean(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    kept = "".join(
        " " if unicodedata.category(c) in {"Zs", "Zl", "Zp", "Cc"} else c
        for c in unicodedata.normalize("NFC", text)
        if unicodedata.category(c) not in {"Cf", "Cs", "Co", "Cn"}
    )
    return " ".join(kept.split())[:MAX_TITLE].strip()


def _link(value: Any) -> tuple[str, str] | None:
    """A plain web link and its host, or None. No credentials, no odd schemes."""
    if not isinstance(value, str) or not 10 <= len(value) <= MAX_URL or value != value.strip():
        return None
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in value):
        return None
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or parts.username or parts.password:
        return None
    if port not in {None, 80, 443} or not _HOST.match(host):
        return None
    return value, host.removeprefix("www.")


def _seen(value: Any, now: datetime) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    if moment > now + timedelta(hours=1) or moment < now - timedelta(days=120):
        return None
    return moment


def _short(value: Any) -> str | None:
    text = _clean(value)
    return text[:40] if text else None


@dataclass(frozen=True, slots=True)
class GdeltSettings:
    timeout_seconds: float = 6.0
    spacing: timedelta = timedelta(seconds=6)  # the source asks for one request every 5 s
    timespan: str = "7d"
    max_response_bytes: int = 2 * 1024 * 1024
    backoff_first: timedelta = timedelta(seconds=30)
    backoff_longest: timedelta = timedelta(minutes=15)


class GdeltNews:
    """Article search of the GDELT Project. One anonymous GET, with no key and no cookies."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Clock = system_clock,
        settings: GdeltSettings | None = None,
    ) -> None:
        self._settings = settings or GdeltSettings()
        self._clock = clock
        self._client = client or httpx.AsyncClient(
            timeout=self._settings.timeout_seconds,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "market-data-client"},
        )
        self._owns_client = client is None
        self._lock = asyncio.Lock()
        self._next_call: datetime | None = None
        self._failures = 0

    @property
    def describes(self) -> models.NewsSource:
        return GDELT

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _wait(self, failed: bool) -> None:
        settings = self._settings
        if failed:
            self._failures += 1
            pause = min(
                settings.backoff_first * (2 ** min(self._failures - 1, 10)),
                settings.backoff_longest,
            )
        else:
            self._failures = 0
            pause = settings.spacing
        self._next_call = self._clock() + max(pause, settings.spacing)

    async def search(self, query: str, limit: int) -> list[models.NewsItem]:
        async with self._lock:
            now = self._clock()
            if self._next_call is not None and now < self._next_call:
                raise NewsUnavailable("waiting before asking the source again")
            try:
                response = await self._client.get(
                    GDELT_URL,
                    params={
                        "query": query,
                        "mode": "artlist",
                        "format": "json",
                        "sort": "datedesc",
                        "timespan": self._settings.timespan,
                        "maxrecords": str(max(1, min(limit, 50))),
                    },
                    timeout=self._settings.timeout_seconds,
                )
            except httpx.HTTPError as error:
                self._wait(failed=True)
                raise NewsUnavailable(type(error).__name__) from None
            body = response.content
            if response.status_code != 200 or len(body) > self._settings.max_response_bytes:
                self._wait(failed=True)
                raise NewsUnavailable(f"status {response.status_code}")
            try:
                # An empty result comes back as an empty object. A notice to slow down comes
                # back as plain text, which is not JSON.
                payload = json.loads(body) if body.strip() else {}
                articles = payload.get("articles", []) if isinstance(payload, dict) else None
            except (ValueError, RecursionError):
                articles = None
            if not isinstance(articles, list):
                self._wait(failed=True)
                raise NewsUnavailable("the answer is not an article list")
            self._wait(failed=False)
        return _items(articles, now, limit)


def _items(articles: Sequence[Any], now: datetime, limit: int) -> list[models.NewsItem]:
    found: list[models.NewsItem] = []
    seen: set[str] = set()
    for row in articles:
        if not isinstance(row, dict):
            continue
        title, link, moment = _clean(row.get("title")), _link(row.get("url")), None
        if link is not None:
            moment = _seen(row.get("seendate"), now)
        if not title or link is None or moment is None:
            continue
        url, host = link
        if url in seen or title.casefold() in seen:
            continue
        seen.update({url, title.casefold()})
        found.append(
            models.NewsItem(
                title=title,
                url=url,
                publisher=host,
                language=_short(row.get("language")),
                country=_short(row.get("sourcecountry")),
                seen_at=moment,
            )
        )
    found.sort(key=lambda item: item.seen_at, reverse=True)
    return found[:limit]


Cached = tuple[datetime, list[models.NewsItem]]


class NewsService:
    def __init__(
        self,
        market: MarketService,
        source: NewsSource | None,
        *,
        clock: Clock = system_clock,
        fresh_for: timedelta = timedelta(minutes=15),
        usable_for: timedelta = timedelta(hours=6),
        max_cached: int = 500,
    ) -> None:
        self._market = market
        self._source = source
        self._clock = clock
        self._fresh_for = fresh_for
        self._usable_for = usable_for
        self._max_cached = max_cached
        self._cache: OrderedDict[str, Cached] = OrderedDict()

    def _none(self, reason: str) -> models.NewsList:
        return models.NewsList(available=False, reason=reason, items=[])

    async def list(
        self, principal: Principal, *, instrument_id: str, limit: int
    ) -> models.NewsList:
        instrument = await self._market.visible_instrument(principal, instrument_id)
        query = query_for(instrument)
        if query is None:
            return self._none("NO_NEWS_FOR_INSTRUMENT")
        if self._source is None:
            return self._none("OFF")
        now = self._clock()
        cached = self._cache.get(query)
        if cached is None or now - cached[0] >= self._fresh_for:
            try:
                # Always ask for a full page, so one answer serves every page size.
                cached = (now, await self._source.search(query, 50))
            except NewsUnavailable:
                if cached is None or now - cached[0] >= self._usable_for:
                    self._cache.pop(query, None)
                    return self._none("SOURCE_UNAVAILABLE")
            else:
                self._cache[query] = cached
                self._cache.move_to_end(query)
                while len(self._cache) > self._max_cached:
                    self._cache.popitem(last=False)
        return models.NewsList(
            available=True,
            reason=None,
            as_of=cached[0],
            source=self._source.describes,
            items=cached[1][:limit],
        )
