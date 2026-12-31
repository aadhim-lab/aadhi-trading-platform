"""A watch on real price gaps between crypto markets (ADR 0095). Nothing is traded.

About once a minute the best bid and ask of every market are read together, and every way to
buy a coin and sell it again is worked out after costs: in rupees or through USDT, on one
exchange or between several. Only an exchange whose terms allow this use is watched; today that
is CoinDCX alone.

The best of many ways looks good by chance alone. So a way is only *picked* by
what it showed. Whether it is any good is judged on later days, by the look after each time it
showed enough again: that is the price somebody acting on it would have met.

``look`` is a pure function of the memory and the prices. The memory is one small document.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from typing import Any, Final, Protocol

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Database
from psycopg.types.json import Jsonb

from aadhi_data.clock import Clock, system_clock
from aadhi_data.entitlements import visible_sources

__all__ = [
    "EVERY",
    "Book",
    "GapWatch",
    "MemoryWatchStore",
    "PostgresWatchStore",
    "implausible",
    "look",
    "seen",
]

log = logging.getLogger("aadhi.data.gap_watch")

Book = Mapping[str, tuple[Decimal, Decimal]]
"""Best bid and ask by market."""

EVERY: Final = timedelta(seconds=60)
_SOONEST: Final = timedelta(seconds=50)
"""Several processes may watch. A look this soon after the last one is not made."""
_IN_A_ROW: Final = timedelta(minutes=3)
_APART: Final = timedelta(seconds=5)
"""All exchanges have to answer within this, or the prices are not of one moment."""
_INDIA: Final = timezone(timedelta(hours=5, minutes=30))

FEE: Final = Decimal("0.0059")
"""0.5% and 18% GST on it for each order: the published fee of CoinDCX for rupee markets, lowest
tier, checked on 5 December 2026."""
TAX: Final = Decimal("0.01")
"""Deducted at source on every sale of a coin, USDT included."""
MOVES: Final = Decimal("0.0005")
"""An allowance for each order, because the price moves before it arrives."""
MARGIN: Final = Decimal("0.1")
CROWD: Final = Decimal("0.05")
"""Percentage points more for each doubling of the ways compared, as for the bot (ADR 0094)."""
IMPLAUSIBLE: Final = Decimal(10)
"""A wider gap is taken for two different coins of one name, or a price nobody trades at."""

KEEP_DAYS: Final = 30
KEEP_PICKS: Final = 50
JUDGE_DAYS: Final = 3
JUDGE_TRIES: Final = 10
GIVE_UP_DAYS: Final = 14
"""A way seen again now and then, but fewer than ten times by now, is let go."""
_TRY_AGAIN: Final = timedelta(hours=1)
_PCT: Final = Decimal("0.0001")

STATEMENT: Final = (
    "Nothing was traded. The ticker does not say how much is on offer at a price, and "
    "often it is only a few rupees. The 30% tax on gains is not counted. This is not a forecast."
)


@dataclass(frozen=True, slots=True)
class Seen:
    way: str
    gap: Decimal
    net: Decimal

    def document(self) -> dict[str, str]:
        return {"way": self.way, "gap": str(self.gap), "net": str(self.net)}


def _legs(coin: str, book: Book) -> Iterator[tuple[str, Decimal, Decimal, int]]:
    """For each currency the coin trades in on one exchange: what one costs and brings in
    rupees, and how many orders that takes."""
    if f"{coin}INR" in book:
        bid, ask = book[f"{coin}INR"]
        yield "INR", ask, bid, 1
    if coin != "USDT" and f"{coin}USDT" in book and "USDTINR" in book:
        bid, ask = book[f"{coin}USDT"]
        rupee_bid, rupee_ask = book["USDTINR"]
        yield "USDT", ask * rupee_ask, bid * rupee_bid, 2


def seen(books: Mapping[str, Book]) -> list[Seen]:
    """Every way round, the one that leaves the most first. A gap too wide to be true is in it
    too: ``implausible`` says so."""
    coins = {
        market.removesuffix(quote)
        for book in books.values()
        for market in book
        for quote in ("INR", "USDT")
        if market.endswith(quote)
    } - {""}
    found = []
    with localcontext() as context:
        context.prec = 40
        for coin in coins:
            legs = [(venue, *leg) for venue, book in books.items() for leg in _legs(coin, book)]
            for buy_venue, buy_in, cost, _, first in legs:
                for sell_venue, sell_in, _, brings, second in legs:
                    if (buy_venue, buy_in) == (sell_venue, sell_in):
                        continue
                    orders = first + second
                    # Paying with USDT sells the USDT, so each leg through it is taxed once more.
                    taxed = orders - 1
                    kept = (1 - FEE - MOVES) ** orders * (1 - TAX) ** taxed
                    gap = brings / cost
                    found.append(
                        Seen(
                            f"{coin}:{buy_venue}:{buy_in}:{sell_venue}:{sell_in}",
                            ((gap - 1) * 100).quantize(_PCT),
                            ((gap * kept - 1) * 100).quantize(_PCT),
                        )
                    )
    return sorted(found, key=lambda s: (-s.net, s.way))


def implausible(one: Seen) -> bool:
    return one.gap > IMPLAUSIBLE


def asked(ways: int) -> Decimal:
    return MARGIN + (CROWD * ((ways - 1).bit_length() - 1) if ways > 2 else 0)


def _day(moment: datetime) -> date:
    return moment.astimezone(_INDIA).date()


def look(state: Mapping[str, Any], found: list[Seen], now: datetime) -> dict[str, Any]:
    """The memory after one more look. ``found`` is sorted, best first."""
    odd = {s.way for s in found if implausible(s)}
    found = [s for s in found if s.way not in odd]
    today, bar = _day(now).isoformat(), asked(len(found))
    by_way = {s.way: s for s in found}
    last = state.get("last")
    in_a_row = last is not None and now - datetime.fromisoformat(last) <= _IN_A_ROW
    before: set[str] = set(state.get("enough", [])) if in_a_row else set()
    enough = [s.way for s in found if s.net >= bar]

    days = [dict(d) for d in state.get("days", [])]
    if not days or days[0]["date"] != today:
        days.insert(0, {"date": today, "looks": 0, "ways": 0, "left": 0, "best": None})
    day = days[0]
    day["looks"] += 1
    day["ways"] = max(day["ways"], len(found))
    day["left"] += bool(found and found[0].net > 0)
    if found and (day["best"] is None or found[0].net > Decimal(day["best"]["net"])):
        day["best"] = found[0].document()

    picks = [_judge(p, by_way, set(enough), odd, now, in_a_row) for p in state.get("picks", [])]
    gone = dict(state.get("gone", {}))
    known, full = {p["way"] for p in picks}, False
    for way in enough:
        if way in before and way not in known:
            if len(picks) >= KEEP_PICKS:
                # The oldest that is finished makes room. It is counted, so that not only the
                # good ones stay in view.
                done = next((p for p in reversed(picks) if _verdict(p) in _FINISHED), None)
                if done is None:
                    full = True
                    break
                picks.remove(done)
                gone[_verdict(done)] = gone.get(_verdict(done), 0) + 1
            picks.insert(0, {
                "way": way, "at": now.isoformat(), "net": str(by_way[way].net), "days": 0,
                "last_day": today, "tries": 0, "sum": "0", "worst": None, "trying": False,
                "tried_at": None,
            })  # fmt: skip
    return {
        "started": state.get("started", now.isoformat()),
        "last": now.isoformat(),
        "looks": state.get("looks", 0) + 1,
        "asked": str(bar),
        "enough": enough,
        "now": [s.document() for s in found[:10]],
        "days": days[:KEEP_DAYS],
        "picks": picks,
        "gone": gone,
        "full": full,
    }


def _judge(
    pick: Mapping[str, Any], by_way: Mapping[str, Seen], enough: set[str], odd: set[str],
    now: datetime, in_a_row: bool,
) -> dict[str, Any]:  # fmt: skip
    """What this look says about a way picked earlier. The day it was picked never counts."""
    new, today = dict(pick), _day(now)
    if today <= _day(datetime.fromisoformat(pick["at"])):
        return new
    if pick["last_day"] != today.isoformat():
        new["days"], new["last_day"] = pick["days"] + 1, today.isoformat()
    way = pick["way"]
    if pick["trying"]:
        new["trying"] = False
        # A look that came too late says nothing about the next price, so it is not counted.
        # Nor does a price too wide to be true. A way that can no longer be worked out does:
        # nobody could have sold.
        if in_a_row and way not in odd:
            net = by_way[way].net if way in by_way else Decimal(-100)
            new["tries"] = pick["tries"] + 1
            new["sum"] = str(Decimal(pick["sum"]) + net)
            new["worst"] = str(min(net, Decimal(pick["worst"] or net)))
    tried = pick["tried_at"]
    if way in enough and (tried is None or now - datetime.fromisoformat(tried) >= _TRY_AGAIN):
        new["trying"], new["tried_at"] = True, now.isoformat()
    return new


def _verdict(pick: Mapping[str, Any]) -> str:
    if pick["days"] < JUDGE_DAYS:
        return "TOO_EARLY"
    if pick["tries"] == 0:
        return "NOT_SEEN_AGAIN"
    if pick["tries"] < JUDGE_TRIES:
        return "TOO_EARLY" if pick["days"] < GIVE_UP_DAYS else "SEEN_TOO_RARELY"
    return "HELD_UP_SO_FAR" if Decimal(pick["sum"]) > 0 else "DID_NOT_HOLD_UP"


_FINISHED: Final = frozenset({"NOT_SEEN_AGAIN", "DID_NOT_HOLD_UP", "SEEN_TOO_RARELY"})


class WatchStore(Protocol):
    async def read(self) -> dict[str, Any]: ...

    def change(self) -> AbstractAsyncContextManager[dict[str, Any]]:
        """The memory, held for one writer. What is put into it is kept on exit."""
        ...


class MemoryWatchStore:
    def __init__(self) -> None:
        self._state = "{}"
        self._lock = asyncio.Lock()

    async def read(self) -> dict[str, Any]:
        return dict(json.loads(self._state))

    @asynccontextmanager
    async def change(self) -> Any:
        async with self._lock:
            state = await self.read()
            yield state
            self._state = json.dumps(state)


class PostgresWatchStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def read(self) -> dict[str, Any]:
        async with self._db.no_tenant() as conn:
            row = await (await conn.execute("SELECT state FROM price_gap_watch")).fetchone()
        return dict(row["state"]) if row is not None else {}

    @asynccontextmanager
    async def change(self) -> Any:
        async with self._db.no_tenant() as conn:
            row = await (
                await conn.execute("SELECT state FROM price_gap_watch FOR UPDATE")
            ).fetchone()
            state: dict[str, Any] = dict(row["state"]) if row is not None else {}
            yield state
            await conn.execute(
                "UPDATE price_gap_watch SET state = %s, updated_at = now()", [Jsonb(state)]
            )


class PriceBook(Protocol):
    async def best_prices(self) -> dict[str, tuple[Decimal, Decimal]]: ...


class GapWatch:
    def __init__(
        self, books: Mapping[str, PriceBook], store: WatchStore, *, clock: Clock = system_clock
    ) -> None:
        self._books = dict(books)
        self._store = store
        self._clock = clock

    @property
    def on(self) -> bool:
        return bool(self._books)

    async def run_once(self) -> bool:
        """One look. False when it was not made or an exchange gave no usable answer."""
        if not self._books:
            return False
        asked_at = self._clock()
        answers = await asyncio.gather(
            *(b.best_prices() for b in self._books.values()), return_exceptions=True
        )
        now = self._clock()
        read = [a for a in answers if not isinstance(a, BaseException)]
        if len(read) < len(answers) or now - asked_at > _APART or not all(read):
            log.info("no look at price gaps: an exchange gave no usable answer in time")
            return False
        found = await asyncio.to_thread(seen, dict(zip(self._books, read, strict=True)))
        async with self._store.change() as state:
            last = state.get("last")
            if last is not None and now - datetime.fromisoformat(last) < _SOONEST:
                return False
            after = look(state, found, now)
            state.clear()
            state.update(after)
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:  # the next look may work, and nothing else waits for this one
                log.exception("a look at price gaps failed")
            await asyncio.sleep(EVERY.total_seconds())

    async def show(self, principal: Principal) -> models.PriceGapWatch:
        allowed = models.DataSource.EXCHANGE_PUBLIC_INTERNAL in visible_sources(principal)
        state = await self._store.read() if allowed and self.on else {}
        return models.PriceGapWatch.model_validate({
            "available": allowed and self.on,
            "watch_only": True,
            "started_at": state.get("started"),
            "as_of": state.get("last"),
            "looks": state.get("looks", 0),
            "asked_pct": state.get("asked", str(MARGIN)),
            "best_now": [_shown(s) for s in state.get("now", [])],
            "days": [
                {
                    "date": d["date"], "looks": d["looks"], "ways": d["ways"],
                    "looks_with_something_left": d["left"],
                    "best": _shown(d["best"]) if d["best"] else None,
                }
                for d in state.get("days", [])
            ],
            "picks": [
                {
                    "way": _way(p["way"]), "picked_at": p["at"], "picked_net_pct": p["net"],
                    "days_since": p["days"], "tries": p["tries"],
                    "average_net_pct": str((Decimal(p["sum"]) / p["tries"]).quantize(_PCT)) if p["tries"] else None,
                    "worst_net_pct": p["worst"], "verdict": _verdict(p),
                }
                for p in state.get("picks", [])
            ],
            "removed_picks": sum(state.get("gone", {}).values()),
            "picks_full": state.get("full", False),
            "statement": STATEMENT,
            "sharing_notice": sharing.notice(self._books) if allowed and self.on else None,
        })  # fmt: skip


def _way(name: str) -> dict[str, str]:
    keys = ("coin", "buy_venue", "buy_currency", "sell_venue", "sell_currency")
    return dict(zip(keys, name.split(":"), strict=True))


def _shown(one: Mapping[str, str]) -> dict[str, Any]:
    costs = Decimal(one["gap"]) - Decimal(one["net"])
    return {"way": _way(one["way"]), "gap_pct": one["gap"], "costs_pct": str(costs), "net_pct": one["net"]}  # fmt: skip
