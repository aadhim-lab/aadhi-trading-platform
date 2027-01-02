"""The track record: what each bot really brought since it was first started, after costs, next
to holding what it trades and to keeping the money in cash (V3-08.09, ADR 0097).

- **Every bot that was ever started is in it,** the stopped and the losing ones too.
- **As if sold now.** What a bot holds counts at the bid, less the costs of selling it. Holding
  is counted the same way, with the costs of buying it at the bot's start.
- **Measured, not recalled.** Once a day a row is kept for each bot. The database refuses to
  change a day that is over.
- **The pass mark is fixed here, before any result is seen,** and carries a version. Changing a
  number means a new version. Passing it is the past of a simulation, never a forecast.
- **Nothing is guessed.** What cannot be worked out is left out and never passes.

It reads and keeps its own notes. It has no way to start, stop or change a bot.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from statistics import NormalDist
from typing import Any, Final

from aadhi_adapter_paper.venue import estimate_contract_fees, estimate_fees
from aadhi_contracts import models
from aadhi_research.strategy.indicators import CONTEXT
from aadhi_sdk.auth import Principal
from aadhi_sdk.calendars import TradingCalendar, get_calendar
from aadhi_sdk.db import Connection
from aadhi_sdk.money import Rounding, currency_exponent, divide
from psycopg.types.json import Jsonb

from aadhi_oms import pricing
from aadhi_oms.bots.book import Book
from aadhi_oms.bots.core import STARTED, Bots, exposed, spec_of
from aadhi_oms.bots.ports import PricePort
from aadhi_oms.orders.core import OVERSEERS
from aadhi_oms.orders.ports import Unavailable

__all__ = ["EVERY", "FIRST_LOOK_SECONDS", "MIN_DAYS", "MIN_TRADES", "PASS_MARK", "VIEW_SCOPE", "judge", "mark", "measure", "record", "worst_fall_pct"]  # fmt: skip

log = logging.getLogger("aadhi.oms.bots.track")
Row = dict[str, Any]
V = models.BotTrackVerdict

PASS_MARK: Final = "bot-pass-mark@1"  # noqa: S105 - a version, not a password
MIN_DAYS: Final = 30
MIN_TRADES: Final = 100
CHANCE: Final = 0.05
"""How likely it may be, at one look, that one bot out of all that are compared passes by luck
alone. It is looked at every day, so over many days luck gets more chances than this."""

VIEW_SCOPE: Final = "marketdata:exchange-internal"
"""The permission of ADR 0044. The operator gives it to one workspace with one person in it."""

EVERY: Final = timedelta(minutes=15)
FIRST_LOOK_SECONDS: Final = 30.0
_LOOKS: Final = (("1m", timedelta(minutes=1), timedelta(hours=2)), ("15m", timedelta(minutes=15), timedelta(days=1)), ("1h", timedelta(hours=1), timedelta(days=7)))  # fmt: skip
"""Where the last close before a moment is looked for: candle, its length, how far back. A
market can be closed for some days."""
OLD_AFTER: Final = timedelta(hours=2)
_REAL: Final = frozenset({"EXCHANGE_PUBLIC_INTERNAL", "LICENSED"})
_ZERO = Decimal(0)

SHARES_CHANGED: Final = (
    "The shares it holds were split or a bonus was issued after it bought them, so its own record "
    "no longer fits the price."
)
NO_START_PRICE: Final = "There is no price for the moment it was started, so holding cannot be compared."  # fmt: skip
NOT_MEASURED: Final = "It has not been measured yet. That happens every 15 minutes while its prices can be read."  # fmt: skip
STATEMENT: Final = (
    "All trading is simulated. This is what happened, not what will happen: a bot that passes can "
    "still lose from tomorrow on. Cash is counted without interest and holdings without dividends."
)


# -- the arithmetic ------------------------------------------------------------------------


def _round(amount: Decimal, currency: str) -> Decimal:
    return divide(amount, 1, currency_exponent(currency), Rounding.HALF_EVEN)


def _pct(part: Decimal, whole: Decimal) -> Decimal:
    return divide(part * 100, whole, 2, Rounding.HALF_EVEN)


def worth(book: Book, prices: dict[str, Decimal], currency: str) -> Decimal:
    """The bot's cash and what its holdings would bring if they were sold at these prices."""
    total = book.cash
    for instrument_id, holding in book.holdings.items():
        value = holding.quantity * prices[instrument_id]
        terms = book.contracts.get(instrument_id)
        fees = (
            estimate_contract_fees(terms["asset_class"], "SELL", value, currency)
            if terms is not None
            else estimate_fees(value, currency)
        )
        total += value - fees.total
    return _round(total, currency)


def held_worth(
    capital: Decimal, start: dict[str, Decimal], now: dict[str, Decimal], currency: str
) -> Decimal:
    """The capital in equal parts, bought at the start and sold now. Parts of a unit count."""
    part = CONTEXT.divide(capital, Decimal(len(start)))
    total = _ZERO
    for instrument_id, price in start.items():
        invested = part - estimate_fees(part, currency).total
        value = CONTEXT.divide(invested * now[instrument_id], price)
        total += value - estimate_fees(value, currency).total
    return _round(total, currency)


def worst_fall_pct(capital: Decimal, values: list[Decimal]) -> Decimal:
    high, worst = capital, _ZERO
    for value in values:
        high = max(high, value)
        worst = max(worst, CONTEXT.divide((high - value) * 100, high))
    return divide(worst, 1, 2, Rounding.HALF_EVEN)


def _beyond_luck(values: list[Decimal], compared: int) -> bool:
    """Whether the daily changes are above zero by more than chance explains, with more asked
    for the more bots are compared (Bonferroni). It takes the days as independent and their
    average as normal, which is close enough to sort out luck and is no proof."""
    changes = [b - a for a, b in pairwise(values)]
    if len(changes) < 2:
        return False
    n = Decimal(len(changes))
    mean = CONTEXT.divide(sum(changes, _ZERO), n)
    spread = CONTEXT.divide(sum(((c - mean) ** 2 for c in changes), _ZERO), n - 1)
    if spread == 0:
        return False
    asked = Decimal(f"{NormalDist().inv_cdf(1 - CHANCE / max(compared, 1)):.4f}")
    return CONTEXT.divide(mean, CONTEXT.sqrt(CONTEXT.divide(spread, n))) >= asked


def judge(
    *, capital: Decimal, values: list[Decimal], leads: list[Decimal], holding: Decimal | None, known: bool,
    trades: int, compared: int, real_prices: bool, problem: str | None = None,
) -> tuple[models.BotTrackVerdict, str]:  # fmt: skip
    """What the pass mark says of a bot. ``values`` is its worth on each measured day, oldest
    first; ``leads`` is how far that was ahead of holding on each day both are known; ``known`` is whether its newest measurement gave one."""
    if not known:
        return V.NOT_KNOWN, problem or NOT_MEASURED
    missing = []
    if len(values) < MIN_DAYS:
        missing.append(f"{len(values)} of {MIN_DAYS} days")
    if trades < MIN_TRADES:
        missing.append(f"{trades} of {MIN_TRADES} trades")
    if missing:
        return V.TOO_EARLY, f"So far {' and '.join(missing)}. Too few to tell skill from luck."
    if values[-1] <= capital:
        return V.NO_GAIN, "After costs it did no better than cash."
    if holding is None:
        return V.NOT_KNOWN, problem or NO_START_PRICE
    if values[-1] <= holding:
        return V.BEHIND_HOLDING, "It gained, but simply holding the same things would have brought at least as much."  # fmt: skip
    if len(leads) < MIN_DAYS:
        return V.TOO_EARLY, f"It could be compared with holding on {len(leads)} of {MIN_DAYS} days so far."  # fmt: skip
    # Against cash and against holding, each by itself: a market that rises lifts every bot.
    if not (_beyond_luck(values, compared) and _beyond_luck(leads, compared)):
        return V.COULD_BE_LUCK, "It gained more than holding, but not steadily enough to rule out luck or a market that simply rose."  # fmt: skip
    if not real_prices:
        return V.GENERATED_PRICES, "It reached every number, but on prices made by the simulated exchange. That says nothing about a real market."  # fmt: skip
    return V.EARNED_SO_FAR, "After costs it beat both cash and holding by more than luck usually explains. That is the past, not a promise."  # fmt: skip


# -- measuring -----------------------------------------------------------------------------


def _open_time(calendar: TradingCalendar, start: datetime, end: datetime) -> timedelta:
    """For how long the market was open between two moments."""
    return sum(
        (min(s.close, end) - max(s.open, start) for s in calendar.sessions_between(start, end)),
        timedelta(0),
    )


async def _close_before(
    prices: PricePort, tenant: str, instrument: models.Instrument, at: datetime
) -> Decimal | None:
    """The last close before ``at`` in today's shares. None when there is none, or when the
    market went on for more than two hours after it: then it is an old price, not the last."""
    for name, length, back in _LOOKS:
        candles, _ = await prices.adjusted_candles(tenant, instrument.instrument_id, name, at - back, at)  # fmt: skip
        closed = [c for c in candles if c.start + length <= at and c.close > 0]
        if closed:
            newest = max(closed, key=lambda c: c.start)
            missed = _open_time(_calendar(instrument), newest.start + length, at)
            if missed <= OLD_AFTER:
                return newest.close
    return None


def _calendar(instrument: models.Instrument) -> TradingCalendar:
    return get_calendar(instrument.calendar or "24x7")


async def _prices_at(
    prices: PricePort, tenant: str, instruments: list[models.Instrument], at: datetime | None,
    now: datetime,
) -> dict[str, Decimal]:  # fmt: skip
    """What one unit of each brings at ``at``, or now: the bid of a good quote, and the last
    close only while the market is closed. Raises ``Unavailable`` if one is not known."""
    ids = [i.instrument_id for i in instruments]
    quotes = await prices.quotes(tenant, ids) if at is None and ids else {}
    found: dict[str, Decimal] = {}
    for instrument in instruments:
        quote = quotes.get(instrument.instrument_id)
        if quote is not None and quote.disputed:
            raise Unavailable("a price is disputed")
        if quote is not None and not quote.stale and quote.bid is not None and quote.bid > 0:
            found[instrument.instrument_id] = quote.bid
            continue
        if at is None and _calendar(instrument).is_open(now):
            raise Unavailable("the market is open and there is no current price")
        close = await _close_before(prices, tenant, instrument, at or now)
        if close is None:
            raise Unavailable("no price")
        found[instrument.instrument_id] = close
    return found


async def _span(conn: Connection, row: Row, book: Book) -> tuple[datetime | None, datetime | None]:
    """When the bot was first started and, if it is stopped and has nothing left, when it did
    its last thing."""
    told = await (
        await conn.execute(
            "SELECT min(ran_at) FILTER (WHERE outcome = 'CONTROL' AND summary = %s) AS started, "
            # A sale that rested can fill while it is being cancelled, after the stop.
            "greatest(max(ran_at), (SELECT max(f.executed_at) FROM fills f JOIN orders o USING (order_id) "
            "WHERE o.account_id = %s AND o.intent ->> 'bot_id' = %s)) AS last "
            "FROM bot_runs WHERE bot_id = %s",
            [STARTED, row["account_id"], row["bot_id"], row["bot_id"]],
        )
    ).fetchone()
    assert told is not None
    over = row["state"] == "STOPPED" and not book.holdings and not book.working
    return told["started"], told["last"] if over else None


async def mark(bots: Bots, tenant: str, bot_id: str) -> bool:
    """Measure one bot and keep the result under its day. False when there was nothing to
    measure. Raises ``Unavailable`` when a price could not be read; the next look tries again."""
    prices, now = bots.prices, bots.clock()
    if prices is None:
        return False
    async with bots.oms.db.tenant(tenant) as conn:
        row = await (await conn.execute("SELECT * FROM bots WHERE bot_id = %s", [bot_id])).fetchone()  # fmt: skip
        if row is None:
            return False
        book = Book.from_json(row["book"])
        started, ended = await _span(conn, row, book)
        last = await (
            await conn.execute("SELECT * FROM bot_marks WHERE bot_id = %s ORDER BY day DESC LIMIT 1", [bot_id])
        ).fetchone()  # fmt: skip
    if started is None:
        return False
    if ended is not None and last is not None and last["marked_at"] >= ended:
        if last["value"] is not None and Decimal(last["value"]) == worth(book, {}, row["currency"]):
            return False
        # It was measured after its last trade but before that trade was in its book.
        ended = None

    spec, ids, currency = spec_of(row), list(row["instrument_ids"]), row["currency"]
    bases, real = {}, True
    listed: dict[str, models.Instrument] = {}
    for instrument_id in {*ids, *book.holdings}:
        instrument = await prices.instrument(tenant, instrument_id)
        if instrument is None:
            raise Unavailable("an instrument of the bot is not listed")
        listed[instrument_id] = instrument
    for instrument_id in ids:
        _, bases[instrument_id] = await prices.adjusted_candles(tenant, instrument_id, "1d", now - timedelta(days=1), now)  # fmt: skip
        source = listed[instrument_id].data_source
        real = real and source is not None and source.value in _REAL

    value, problem = None, None
    if any(exposed(book, spec, i) and book.basis.get(i, bases[i]) != bases[i] for i in ids):
        problem = SHARES_CHANGED
    else:
        value = worth(book, await _prices_at(prices, tenant, [listed[i] for i in sorted(book.holdings)], ended, now), currency)  # fmt: skip

    # The price at the start is read once and kept. Only a split or bonus issue restates it.
    kept = dict(last["start_prices"]) if last is not None else {}
    start: dict[str, Decimal] = {}
    for instrument_id in ids:
        known = kept.get(instrument_id)
        if known is None or known["basis"] != bases[instrument_id]:
            price = await _close_before(prices, tenant, listed[instrument_id], started)
            if price is None:
                problem = problem or NO_START_PRICE
                continue
            kept[instrument_id] = {"price": format(price, "f"), "basis": bases[instrument_id]}
        start[instrument_id] = Decimal(kept[instrument_id]["price"])
    holding = None
    if len(start) == len(ids):
        holding = held_worth(Decimal(row["capital"]), start, await _prices_at(prices, tenant, [listed[i] for i in ids], ended, now), currency)  # fmt: skip

    at = ended or now
    async with bots.oms.db.tenant(tenant) as conn:
        # A day that was measured is not replaced by one that could not be.
        await conn.execute(
            """
            INSERT INTO bot_marks (tenant_id, bot_id, day, marked_at, value, holding_value,
                                   problem, real_prices, start_prices)
            VALUES (%s, %s, (%s::timestamptz AT TIME ZONE 'UTC')::date, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (bot_id, day) DO UPDATE
               SET marked_at = excluded.marked_at, value = excluded.value,
                   holding_value = excluded.holding_value, problem = excluded.problem,
                   real_prices = excluded.real_prices, start_prices = excluded.start_prices
             WHERE excluded.marked_at > bot_marks.marked_at
            """,
            [tenant, bot_id, at, at, value, holding, problem, real, Jsonb(kept)],
        )
    return True


async def measure(bots: Bots) -> int:
    """Measure every bot that was ever started. One that fails does not stop the others."""
    if bots.oms.database is None or bots.prices is None:
        return 0
    async with bots.oms.db.no_tenant() as conn:
        # The scheduler's own permission: which bots there are, and nothing else.
        await conn.execute("SELECT set_config('app.oms_worker', 'on', true)")
        found = await (await conn.execute("SELECT tenant_id, bot_id FROM bots ORDER BY bot_id")).fetchall()  # fmt: skip
    done = 0
    for one in found:
        try:
            done += await mark(bots, one["tenant_id"], one["bot_id"])
        except Unavailable as exc:
            log.info("bot %s is not measured now: %s", one["bot_id"], exc)
        except Exception:
            log.exception("bot %s could not be measured", one["bot_id"])
    return done


# -- reading -------------------------------------------------------------------------------


def _pass_mark(compared: int) -> models.BotPassMark:
    return models.BotPassMark(
        version=PASS_MARK, min_days=MIN_DAYS, min_trades=MIN_TRADES, bots_compared=compared,
        text=(
            f"A bot passes after {MIN_DAYS} measured days and {MIN_TRADES} trades, if it then has "
            "more than cash and more than holding, after costs, each by more than luck usually explains, "
            "on real prices. The more bots you try, the more is asked of each."
        ),
    )  # fmt: skip


def _track(row: Row, marks: list[Row], trades: int, started: datetime, ended: datetime | None, compared: int) -> models.BotTrack:  # fmt: skip
    capital, currency = Decimal(row["capital"]), row["currency"]
    newest = marks[-1] if marks else None
    value = Decimal(newest["value"]) if newest and newest["value"] is not None else None
    holding = Decimal(newest["holding_value"]) if newest and newest["holding_value"] is not None else None  # fmt: skip
    values = [Decimal(m["value"]) for m in marks if m["value"] is not None]
    leads = [
        Decimal(m["value"]) - Decimal(m["holding_value"])
        for m in marks if m["value"] is not None and m["holding_value"] is not None
    ]  # fmt: skip
    verdict, reason = judge(
        capital=capital, values=values, leads=leads, holding=holding, known=value is not None, trades=trades,
        compared=compared, real_prices=bool(newest and newest["real_prices"]),
        problem=newest["problem"] if newest else None,
    )  # fmt: skip

    def money(amount: Decimal | None) -> dict[str, Any] | None:
        return None if amount is None else {"amount": amount, "currency": currency}

    def less(one: Decimal | None, other: Decimal | None) -> Decimal | None:
        return None if one is None or other is None else one - other

    result, held = less(value, capital), less(holding, capital)
    return models.BotTrack.model_validate({
        "bot_id": row["bot_id"], "name": row["name"], "account_id": row["account_id"],
        "kind": row["kind"], "state": row["state"], "started_at": started, "ended_at": ended,
        "as_of": newest["marked_at"] if newest else None,
        "capital": money(capital),
        "result": money(result), "result_pct": None if result is None else _pct(result, capital),
        "holding_result": money(held), "holding_result_pct": None if held is None else _pct(held, capital),
        "against_holding": money(less(value, holding)),
        "worst_fall_pct": worst_fall_pct(capital, values) if values else None,
        "fees_paid": money(Book.from_json(row["book"]).fees), "trades": trades,
        "days_measured": len(values), "real_prices": newest["real_prices"] if newest else None,
        "verdict": verdict, "reason": reason,
        "sharing_notice": pricing.notice(row["price_sources"]), "simulated": True,
    })  # fmt: skip


async def record(bots: Bots, principal: Principal, account_id: str | None) -> models.BotTrackRecord:
    """The track record of the bots this person may see. It reads what was measured and asks no
    other service, so it also answers while prices are away."""
    if VIEW_SCOPE not in principal.scopes:
        return models.BotTrackRecord(available=False, items=[], never_started=0, pass_mark=_pass_mark(0), statement=STATEMENT, simulated=True)  # fmt: skip
    async with bots.oms.db.tenant(principal.tenant_id) as conn:
        rows = await (await conn.execute("SELECT * FROM bots ORDER BY bot_id")).fetchall()
        spans = {r["bot_id"]: await _span(conn, r, Book.from_json(r["book"])) for r in rows}
        every = await (
            await conn.execute("SELECT * FROM bot_marks ORDER BY bot_id, day")
        ).fetchall()
        filled = await (
            await conn.execute(
                "SELECT intent ->> 'bot_id' AS bot_id, count(*) AS n FROM orders "
                "WHERE filled_quantity > 0 AND intent ->> 'bot_id' IS NOT NULL GROUP BY 1"
            )
        ).fetchall()
    marks: dict[str, list[Row]] = {}
    for one in every:
        marks.setdefault(one["bot_id"], []).append(one)
    trades = {f["bot_id"]: int(f["n"]) for f in filled}
    compared = sum(started is not None for started, _ in spans.values())
    sees_all = principal.has_any_role(OVERSEERS)
    items, never = [], 0
    sources: list[dict[str, Any]] = []
    for row in rows:
        if account_id is not None and row["account_id"] != account_id:
            continue
        if not sees_all and not principal.can_access_account(row["account_id"]):
            continue
        started, ended = spans[row["bot_id"]]
        if started is None:
            never += 1
            continue
        items.append(_track(row, marks.get(row["bot_id"], []), trades.get(row["bot_id"], 0), started, ended, compared))  # fmt: skip
        sources.extend(row["price_sources"])
    items.sort(key=lambda t: (t.result_pct is None, -(t.result_pct or _ZERO), t.bot_id))
    return models.BotTrackRecord(
        available=True, items=items, never_started=never, pass_mark=_pass_mark(compared),
        statement=STATEMENT, sharing_notice=pricing.notice(pricing.merged(sources)), simulated=True,
    )  # fmt: skip
