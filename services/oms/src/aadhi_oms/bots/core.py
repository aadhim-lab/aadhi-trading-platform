"""The bot runtime: a strategy version run on the server, bar by bar, in simulation.

Rules this module keeps:

- A bot has no way to the venue of its own. Every order it wants is created and processed
  by the order manager (``Oms.create`` and ``Oms.process``), so it passes the independent
  risk service, the mandate check and the signed record like an order placed by hand.
- A rule bot has no forecast and no confidence, and none is invented for it. Its candidate
  is admitted to the Passport under ``bot-rules@1`` with no model claims.
- A bot decides once on each closed candle. The plan is stored before anything is ordered;
  a pass that was cut off is finished from the stored plan with the same order IDs.
- A bot sizes on its own book only: it cannot spend more than it was given or sell what it
  did not buy.
- If risk, the research service, the prices or the record cannot answer, the bot decides
  nothing. A halt, a suspended strategy or a refused mandate stops it until a person
  resumes it. Stale prices are never acted on.
- A bot for futures or options reads the underlying and holds one contract at a time. The next
  one is bought only after the sale of the last one is filled or its end is booked.
- A bot of a guided start's autopilot buys only while the autopilot names its strategy and no
  other bot of the plan holds anything. The autopilot can only take buying away from a bot a
  person started; it starts, resumes and approves nothing. Selling is never taken away.
- A price gap bot decides on quotes and not on candles, at every look. Its orders trade at
  once or not at all, and its sale waits for what its purchase filled (ADR 0094).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_adapter_paper.venue import VENUE
from aadhi_contracts import models
from aadhi_contracts.base import format_decimal
from aadhi_research.backtest.contracts import candle_ends
from aadhi_research.strategy import indicators
from aadhi_research.strategy.builtin import build_strategy
from aadhi_research.strategy.contracts import ContractStrategy
from aadhi_research.strategy.goal import outside
from aadhi_research.strategy.sdk import (
    Bar,
    Context,
    Decision,
    Fill,
    InstrumentRules,
    OrderRequest,
    Strategy,
    View,
)
from aadhi_research.strategy.spec import (
    SUPPORTED_KINDS,
    Goal,
    RulesParams,
    SpecError,
    StrategySpec,
    parse_spec,
    with_parameters,
)
from aadhi_sdk import canonical
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, quantize_to_step
from psycopg.types.json import Jsonb

from aadhi_oms import pricing
from aadhi_oms.bots import BOT_RULES, contracts, gaps, schedule
from aadhi_oms.bots.book import Book, Working, base_tag, piece_tag
from aadhi_oms.bots.ports import PricePort, SignalPort, StrategyPort
from aadhi_oms.orders.core import FINAL, OVERSEERS, Oms, Origin
from aadhi_oms.orders.ports import Refused, Unavailable
from aadhi_oms.orders.worker import deliver
from aadhi_oms.rebalance.ports import Mandates

__all__ = ["STARTED", "Bots", "bot_model", "exposed", "spec_of"]

log = logging.getLogger("aadhi.oms.bots")
Row = dict[str, Any]

MAX_INSTRUMENTS: Final = 20
MAX_BOTS_PER_ACCOUNT: Final = 50
MAX_FAILURES: Final = 3
MAX_REJECTIONS: Final = 5
LEASE: Final = timedelta(seconds=60)
RECENT: Final = 20
SECONDS: Final = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
MAX_PIECES: Final = 20
"""How many orders one sale may be sent in when it is larger than the largest order the
account's limits allow. Well inside the orders an account may have open for an instrument."""
BUY_BUFFER: Final = Decimal("1.005")
"""A market buy is sized as if it filled half a percent above the last close, so that the
price moving before the fill does not take the bot past its cash."""
# Refusals that will not go away on the next candle. The bot stops and a person looks.
_STOPPING: Final = frozenset({"INELIGIBLE", "EXPIRED", "HALTED", "LIVE_TRADING_DISABLED"})
FILLED_UP: Final = (
    "The bot's permission has no room for a further purchase, so nothing was bought. Its capital "
    "counts a purchase at the worst price the account's limits allow."
)
FITTED: Final = (
    "A purchase was made smaller to stay inside the capital of the bot's permission, which "
    "counts it at the worst price the account's limits allow."
)
IN_PIECES: Final = (
    "A sale was larger than the largest order the account's limits allow, so it was sent in "
    "several orders."
)
TOO_MANY_PIECES: Final = (
    "The largest order the account's limits allow is so small that {left} units did not fit in "
    f"{MAX_PIECES} orders. "
)
LEFT_WAITING: Final = "They have no order now. They get one once the limit is raised."
LEFT_TO_SELL: Final = "They are looked at again on the next candle."
OWN_ORDER_IN_THE_WAY: Final = (
    "A purchase was left out: the account has a sale waiting at that price, and an account "
    "does not trade with itself."
)
STARTED: Final = "Started by a person."
"""Noted each time a bot is started. Its track record begins at the first (``bots/track.py``)."""
PERMISSION_ENDED: Final = (
    "The permission of this bot has ended, so it buys nothing more. "
    "It still sells what it holds by its own rules."
)
_ZERO = Decimal(0)


def _money(amount: Decimal, currency: str) -> dict[str, Any]:
    return {"amount": amount, "currency": currency}


def bot_model(row: Row, runs: list[Row] | None = None) -> models.Bot:
    book, currency = Book.from_json(row["book"]), row["currency"]
    data: dict[str, Any] = {
        "bot_id": row["bot_id"],
        "name": row["name"],
        "account_id": row["account_id"],
        "kind": row["kind"],
        "strategy_version_id": row["strategy_version_id"],
        "mandate_id": row["mandate_id"],
        "instrument_ids": row["instrument_ids"],
        "schedule": row["schedule"],
        "parameters": row["parameters"],
        "state": row["state"],
        "state_reason": row["state_reason"],
        "guided_start_id": row["guided_start_id"],
        "stand_by_reason": row["stand_by_reason"] if row["state"] == "RUNNING" else None,
        "last_heartbeat_at": row["last_heartbeat_at"],
        "last_decision_at": row["last_decision_at"],
        "open_orders": len(book.working),
        "realized_pnl": _money(book.realised, currency),
        "capital": _money(Decimal(row["capital"]), currency),
        "cash": _money(book.cash, currency),
        "fees_paid": _money(book.fees, currency),
        "holdings": [
            {"instrument_id": i, "quantity": h.quantity, "average_cost": _money(h.average_cost, currency), "simulated": True}
            for i, h in sorted(book.holdings.items())
        ],
        "next_run_at": row["next_run_at"] if row["state"] == "RUNNING" else None,
        "created_at": row["created_at"],
        "mode": "PAPER",
        "simulated": True,
    }  # fmt: skip
    if runs is not None:
        data["recent_activity"] = [
            {"at": r["ran_at"], "bar_at": r["bar_at"], "outcome": r["outcome"], "summary": r["summary"],
             "order_ids": r["order_ids"], "alert": r["alert"], "simulated": True}
            for r in runs
        ]  # fmt: skip
    if row["kind"] == models.StrategyKind.ARBITRAGE.value:
        data["price_gaps"] = gaps.report(book.strategy_state, currency)
    data["sharing_notice"] = pricing.notice(row["price_sources"])
    return models.Bot.model_validate(data)


def _rules(instrument: models.Instrument) -> InstrumentRules:
    return InstrumentRules(
        instrument_id=instrument.instrument_id,
        tick_size=instrument.tick_size,
        lot_size=instrument.lot_size,
        min_quantity=instrument.min_quantity if instrument.min_quantity is not None else instrument.lot_size,
        min_notional=instrument.min_notional.amount if instrument.min_notional is not None else None,
        asset_class=instrument.asset_class,
        currency=instrument.quote_currency,
    )  # fmt: skip


def _request(row: Row, planned: dict[str, Any]) -> models.OrderRequest:
    terms = (
        "instrument_id", "side", "type", "quantity", "limit_price", "stop_price",
        "time_in_force", "client_order_id", "decision_id",
    )  # fmt: skip
    return models.OrderRequest.model_validate(
        {"account_id": row["account_id"], **{name: planned[name] for name in terms}}
    )


def _met_by(book: Book, cancels: list[str], kind: str, price: Decimal | None) -> list[str]:
    """The purchases among ``cancels`` a sale would trade against if it reached the market before
    they have left it. An account does not trade with itself, so the sale waits for them. A stop
    is not in the market until it is triggered."""
    if kind == "STOP":
        return []
    return [
        i for i in cancels
        if (order := book.working[i]).side == "BUY" and order.order_type == "LIMIT"
        and (kind == "MARKET" or price is None or order.price is None or order.price >= price)
    ]  # fmt: skip


def _closed_bars(candles: list[models.Candle], interval: timedelta, now: datetime) -> list[Bar]:
    """Closed candles as bars, oldest first. A candle still forming is left out, and a
    candle whose prices contradict each other stops the pass."""
    out: list[Bar] = []
    for candle in sorted(candles, key=lambda c: c.start):
        start = candle.start.astimezone(UTC)
        if start + interval > now or (out and start == out[-1].start):
            continue
        if candle.low <= 0 or candle.high < max(candle.open, candle.close) or candle.low > min(candle.open, candle.close) or candle.volume < 0:  # fmt: skip
            raise Unavailable("a candle whose prices contradict each other")
        out.append(Bar(start, candle.open, candle.high, candle.low, candle.close, candle.volume))
    return out


SHARES_CHANGED: Final = (
    "A split or bonus issue changed the number of shares of an instrument this bot holds or "
    "has orders in. Its own record is in the old shares, so it stopped and its resting orders "
    "were cancelled. Stop this bot and set up a new one; the holding stays in the account."
)
NOT_TODAYS_SHARES: Final = (
    "The price history of an instrument ends far from the price it trades at now, as it does "
    "when a split or bonus issue shows in one of them and not in the other. An order sized on "
    "it could be several times too large or too small, so the bot decided nothing and stopped."
)
# The smallest common share change is three for two. A candle's close and the quote that
# follows it are never this far apart in ordinary trading.
_APART: Final = Decimal("1.4")


def _far_apart(close: Decimal, quote: models.Quote) -> bool:
    if quote.bid is not None and quote.ask is not None:
        traded = (quote.bid + quote.ask) / 2
    elif quote.last is not None:
        traded = quote.last
    else:
        return False
    if traded <= 0 or close <= 0:
        return True
    return traded / close > _APART or close / traded > _APART


NOT_APPROVED: Final = (
    "This strategy version has not been approved, so no bot runs it. Approve the version "
    "under Strategies first; in an organisation a second person does that."
)


def _not_approved(detail: models.StrategyVersionDetail) -> str | None:
    """Why the version may not be run for want of an approval, or None.

    The approval must be for exactly the specification the version holds now.
    """
    review = detail.version.review
    if review is None or review.status.value != "APPROVED" or review.spec_hash != detail.version.spec_hash:  # fmt: skip
        return NOT_APPROVED
    return None


STANDING_BY: Final = "The bot may not buy now, so what its rules wanted to buy was left out."


_ENDED: Final = "(" + ", ".join(f"'{state}'" for state in sorted(FINAL)) + ")"


def _working(order_id: str, planned: dict[str, Any]) -> Working:
    price = planned["limit_price"] or planned["stop_price"]
    return Working(
        order_id=order_id, tag=planned["tag"], instrument_id=planned["instrument_id"],
        side=planned["side"], order_type=planned["type"],
        price=Decimal(price) if planned["type"] != "MARKET" else None,
        quantity=Decimal(planned["quantity"]), reserve=Decimal(planned["reserve"]),
        reason=planned["reason"],
    )  # fmt: skip


def _take_on(book: Book, order_id: str, planned: dict[str, Any]) -> None:
    """Put an order that was sent into the book, with the terms of the contract it is in."""
    book.working[order_id] = _working(order_id, planned)
    if planned.get("contract"):
        book.contracts[planned["instrument_id"]] = planned["contract"]


def _is_rest_of(other: dict[str, Any], planned: dict[str, Any]) -> bool:
    """Whether an order is a later piece of the same sale."""
    return bool(
        other.get("piece", 1) > planned.get("piece", 1)
        and other["instrument_id"] == planned["instrument_id"]
        and base_tag(other["tag"]) == base_tag(planned["tag"])
    )


def _only_sells(plan: dict[str, Any]) -> dict[str, Any]:
    """The plan without the buys that were not sent. Cancels, sells and what is already in
    the book stay exactly as they were."""
    orders = [o for o in plan.get("orders", []) if o["side"] != "BUY" or o.get("booked")]
    if len(orders) == len(plan.get("orders", [])):
        return plan
    return {**plan, "orders": orders, "notes": [*plan.get("notes", []), STANDING_BY]}


# Telling research is never allowed to hold anything up, and a strategy version without a
# tested forecast is not asked about again for a while.
SIGNAL_TIMEOUT: Final = 3.0
ASK_AGAIN_AFTER: Final = timedelta(hours=1)

# How far back candles are looked for: a market open six hours on five days a week has
# about one candle where a market open all day has six, and a closure of several days
# (a holiday week) must not leave a bot without history.
_SPARSEST = 8
_CLOSED_DAYS = timedelta(days=7)


def exposed(book: Book, spec: StrategySpec, instrument_id: str) -> bool:
    """Whether a change of the instrument's shares touches what the bot has. Contracts on it
    are worked out from its price, so for them anything held or ordered does."""
    if spec.contracts is not None:
        return bool(book.holdings or book.working)
    return book.exposed(instrument_id)


def _too_old(bar_at: datetime, interval: timedelta, now: datetime) -> bool:
    """Whether a candle closed too long ago to act on, or to finish a plan made on it."""
    limit = timedelta(days=4) if interval >= timedelta(days=1) else interval * 4
    return now - (bar_at + interval) > limit


def _no_new_candle_yet(row: Row, interval: timedelta, now: datetime) -> bool:
    """Whether no candle after the last decided one can have closed. Candles of an instrument
    do not overlap, so the next one closes two intervals after the last one started. A trading
    day can start an hour earlier when clocks change. The candles of several instruments need
    not start together, so for them the history is read. Every calendar here has one opening
    time. A session at another hour, such as Diwali evening trading, would bring two daily
    candles closer together, and this rule would then hold a decision back."""
    last = row["last_bar_at"]
    if last is None or len(row["instrument_ids"]) != 1:
        return False
    earlier = timedelta(hours=1) if interval >= timedelta(days=1) else timedelta(0)
    return bool(now < last + 2 * interval - earlier)


def spec_of(row: Row) -> StrategySpec:
    spec = parse_spec(row["spec"])
    return with_parameters(spec, dict(row["parameters"].get("tunable") or {}))


def _leave(
    book: Book, decision: Decision, closes: dict[str, Decimal]
) -> tuple[list[OrderRequest], list[str]]:
    """What the strategy decided, with every exit it ever asked for carried through. Once the
    rules say to sell all of an instrument, that is the only order the bot wants in it, and
    its resting orders there are cancelled, on each candle until nothing is held.

    A stop and a take-profit both speak for everything held. Only the stop rests in the
    market, so that the two can never both sell; the target is compared with each close."""
    stopped = {o.instrument_id for o in decision.orders if o.side == "SELL" and o.order_type == "STOP"}  # fmt: skip
    targets = [
        o for o in decision.orders
        if o.sell_all and o.order_type == "LIMIT" and o.side == "SELL" and o.instrument_id in stopped
    ]  # fmt: skip
    for request in decision.orders:
        close = closes.get(request.instrument_id)
        reached = request in targets and close is not None and close >= (request.price or close)
        if reached or (request.side == "SELL" and request.sell_all and request.order_type == "MARKET"):  # fmt: skip
            book.leaving[request.instrument_id] = request.reason
    book.leaving = {i: why for i, why in book.leaving.items() if i in book.holdings}
    orders = [o for o in decision.orders if o.instrument_id not in book.leaving and o not in targets]  # fmt: skip
    cancel = [
        *decision.cancel,
        *(o.tag for o in targets),
        *(w.tag for w in book.working.values() if w.tag and w.instrument_id in book.leaving),
    ]
    exits = [
        OrderRequest(i, "SELL", sell_all=True, reason=why) for i, why in book.leaving.items()
    ]  # sells first: what they bring in is there for the next candle
    return [*exits, *orders], cancel


@dataclass(frozen=True, slots=True)
class _Contracts:
    """The futures or options a bot can choose from on one candle."""

    listed: dict[str, models.Instrument]
    closes: Callable[[datetime], datetime]
    """When a candle of the underlying ends, by its start."""


class Bots:
    """Bot records, their controls and the pass that runs them."""

    def __init__(
        self, oms: Oms, *, strategies: StrategyPort | None, prices: PricePort | None,
        signals: SignalPort | None = None, mandates: Mandates | None = None,
    ) -> None:  # fmt: skip
        self.oms, self.strategies, self.prices, self.signals = oms, strategies, prices, signals
        self.mandates = mandates
        # When each mandate ends. Its terms never change once it is proposed.
        self._mandate_ends: dict[tuple[str, str], datetime] = {}
        self._telling: set[asyncio.Task[None]] = set()
        # Strategy versions research has no tested forecast for, and when to ask again.
        self._untested: dict[tuple[str, str], datetime] = {}

    @property
    def clock(self) -> Any:
        return self.oms.clock

    # -- storage -------------------------------------------------------------------------

    @staticmethod
    async def _row(conn: Connection, bot_id: str, *, lock: bool = False) -> Row | None:
        if lock:
            return await (await conn.execute("SELECT * FROM bots WHERE bot_id = %s FOR UPDATE", [bot_id])).fetchone()  # fmt: skip
        return await (await conn.execute("SELECT * FROM bots WHERE bot_id = %s", [bot_id])).fetchone()  # fmt: skip

    @staticmethod
    async def _update(conn: Connection, row: Row, **columns: Any) -> Row:
        names = list(columns)
        assert names and all(name.isidentifier() for name in names)
        assignments = ", ".join(f"{name} = %s" for name in names)
        updated = await (
            await conn.execute(
                f"UPDATE bots SET {assignments} WHERE bot_id = %s RETURNING *",  # noqa: S608
                [*(columns[name] for name in names), row["bot_id"]],
            )
        ).fetchone()
        assert updated is not None
        return updated

    async def _note(
        self, conn: Connection, row: Row, outcome: str, summary: str, *,
        bar_at: datetime | None = None, plan: dict[str, Any] | None = None,
        order_ids: list[str] | None = None, alert: bool = False,
    ) -> int:  # fmt: skip
        made = await (
            await conn.execute(
                "INSERT INTO bot_runs (tenant_id, bot_id, ran_at, bar_at, outcome, summary, plan, order_ids, alert) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING run_id",
                [row["tenant_id"], row["bot_id"], self.clock(), bar_at, outcome, summary[:500],
                 Jsonb(plan) if plan is not None else None, Jsonb(order_ids or []), alert],
            )
        ).fetchone()  # fmt: skip
        assert made is not None
        return int(made["run_id"])

    async def _publish(self, conn: Connection, row: Row) -> None:
        envelope = new_event(
            "bot.state/v1", bot_model(row), producer="oms", correlation_id=row["bot_id"],
            sequence=row["state_sequence"], tenant_id=row["tenant_id"], event_time=self.clock(),
        )  # fmt: skip
        await conn.execute(
            "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s)",
            [envelope.event_id, row["tenant_id"], envelope.event_type, Jsonb(envelope.to_wire())],
        )

    async def _change_state(
        self, conn: Connection, row: Row, state: str, reason: str | None, *,
        outcome: str = "CONTROL", alert: bool = False, **columns: Any,
    ) -> Row:  # fmt: skip
        """Move a locked bot to ``state``, record why and tell the subscribers."""
        now = self.clock()
        row = await self._update(
            conn, row, state=state, state_reason=reason, state_sequence=row["state_sequence"] + 1,
            updated_at=now, **columns,
        )  # fmt: skip
        if state != "RUNNING":
            # A contract in the book goes on to its end without the bot. The person is told.
            told = contracts.with_still_held(reason, state, Book.from_json(row["book"]))
            if told != reason:
                reason = told
                row = await self._update(conn, row, state_reason=reason)
            # A plan that was stored and not finished ends here. It is never sent later. What
            # it had sent already belongs to the bot.
            row = await self._book_sent(conn, row)
            await conn.execute(
                "UPDATE bot_runs SET outcome = 'NO_ACTION', alert = true, "
                "summary = 'The plan for this candle was dropped unfinished because the bot stopped running.' "
                "WHERE bot_id = %s AND outcome = 'PLANNED'",
                [row["bot_id"]],
            )
        await self._note(conn, row, outcome, reason or f"The bot is {state.lower()}.", alert=alert)
        await self._publish(conn, row)
        return row

    # -- access --------------------------------------------------------------------------

    def _may_read(self, principal: Principal, account_id: str) -> bool:
        return self.oms.may_read(principal, account_id)

    # -- create --------------------------------------------------------------------------

    async def create(self, principal: Principal, body: models.BotCreate, key: str) -> tuple[models.Bot, bool]:  # fmt: skip
        """Check and store a bot, STOPPED. The flag is False when the key was seen before."""
        self.oms.may_trade(principal, body.account_id)
        tenant = principal.tenant_id
        try:
            request_hash = canonical.sha256_hex({"op": "createBot", "body": body.to_wire()})
        except TypeError:
            raise ApiError.validation("Send numbers that have a decimal point as strings.") from None  # fmt: skip
        async with self.oms.db.tenant(tenant) as conn:
            existing = await (
                await conn.execute("SELECT * FROM bots WHERE idempotency_key = %s", [key])
            ).fetchone()
        if existing is not None:
            if existing["request_hash"] != request_hash:
                raise ApiError.idempotency_conflict()
            return bot_model(existing), False

        if self.strategies is None or self.prices is None:
            raise ApiError.dependency_unavailable("The strategy registry or the market data service")  # fmt: skip
        instrument_ids = list(body.instrument_ids)
        if len(set(instrument_ids)) != len(instrument_ids) or len(instrument_ids) > MAX_INSTRUMENTS:
            raise ApiError.validation(f"Give 1 to {MAX_INSTRUMENTS} different instruments.")
        wire_schedule = body.schedule.to_wire()
        try:
            schedule.check(wire_schedule)
        except schedule.ScheduleError as error:
            raise ApiError.validation(str(error)) from None
        parameters = dict(body.parameters or {})
        unknown = set(parameters) - {"capital", "tunable"}
        if unknown:
            raise ApiError.validation(f"Unknown parameter: {sorted(unknown)[0]}. A bot takes capital and tunable.")  # fmt: skip
        try:
            capital = models.Money.model_validate(parameters.get("capital"))
        except ValueError:
            raise ApiError.validation("parameters.capital must be an amount with a currency, the amount as a string.") from None  # fmt: skip
        if capital.amount <= 0:
            raise ApiError.validation("The bot's capital must be above zero.")

        try:
            detail = await self.strategies.version(tenant, body.strategy_version_id)
        except Unavailable as exc:
            raise ApiError.dependency_unavailable("The strategy registry") from exc
        if detail is None:
            raise ApiError.not_found("Strategy version")
        if detail.status.value in ("SUSPENDED", "RETIRED"):
            raise ApiError.conflict("This strategy is suspended, so no bot can be made from it.")
        version = detail.version
        if canonical.sha256_hex(version.spec) != version.spec_hash:
            raise ApiError.conflict("The strategy version failed its integrity check.")
        tunable = parameters.get("tunable") or {}
        try:
            spec = parse_spec(version.spec)
            if not isinstance(tunable, dict) or any(
                path not in spec.tunable or value not in spec.tunable[path]
                for path, value in tunable.items()
            ):
                raise ApiError.validation("parameters.tunable may only choose values the strategy version lists as tunable.")  # fmt: skip
            spec = with_parameters(spec, tunable)
            if spec.kind not in SUPPORTED_KINDS:
                raise ValueError(f"{spec.kind.value} strategies are not available in this release")
            build_strategy(spec, instrument_ids)
        except SpecError as error:
            raise ApiError.validation(f"The strategy version cannot be run: {error}") from None
        except ValueError as error:
            raise ApiError.validation(f"{str(error)[:1].upper()}{str(error)[1:]}.") from None
        if spec.contracts is not None:
            await self._check_contracts(tenant, body, spec, capital)

        listed: list[models.Instrument] = []
        for instrument_id in instrument_ids:
            try:
                instrument = await self.prices.instrument(tenant, instrument_id)
            except Unavailable as exc:
                raise ApiError.dependency_unavailable("The market data service") from exc
            if instrument is None:
                raise ApiError.not_found("Instrument")
            if (
                reason := outside(spec.goal, instrument.asset_class, instrument.symbol)
            ) is not None:
                raise ApiError.validation(reason)
            if instrument.quote_currency != capital.currency:
                raise ApiError.validation(f"{instrument.symbol} is priced in {instrument.quote_currency}, not {capital.currency}.")  # fmt: skip
            listed.append(instrument)
        if spec.kind is models.StrategyKind.ARBITRAGE:
            alone = gaps.unpaired(listed)
            if alone is not None:
                raise ApiError.validation(gaps.NO_PARTNER.format(symbol=alone.symbol, venue=alone.venue))  # fmt: skip
        if spec.goal is not None:
            await self._check_goal(tenant, body, spec.goal, capital)

        if body.guided_start_id is not None:
            await self._check_guided(principal, body, body.guided_start_id)

        now = self.clock()
        stored = {"capital": capital.to_wire(), "tunable": tunable}
        async with self.oms.db.tenant(tenant) as conn:
            count = await (
                await conn.execute(
                    # The bots of one guided start take turns: only one of them may buy. They
                    # count as one, and a plan that has bots already may finish its set.
                    "SELECT count(DISTINCT coalesce(guided_start_id, bot_id)) AS n FROM bots "
                    "WHERE account_id = %s AND (guided_start_id IS NULL OR guided_start_id <> %s)",
                    [body.account_id, body.guided_start_id or ""],
                )
            ).fetchone()  # fmt: skip
            if count is not None and count["n"] >= MAX_BOTS_PER_ACCOUNT:
                raise ApiError.conflict(f"An account can have {MAX_BOTS_PER_ACCOUNT} bots.")
            if body.guided_start_id is not None:
                await self._check_siblings(conn, body, body.guided_start_id)
            row = await (
                await conn.execute(
                    """
                    INSERT INTO bots (tenant_id, bot_id, account_id, name, kind, strategy_id,
                                      strategy_version_id, spec, spec_hash, mandate_id, instrument_ids,
                                      schedule, parameters, currency, capital, state, book,
                                      idempotency_key, request_hash, created_by, created_at, updated_at,
                                      guided_start_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'STOPPED', %s,
                            %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING *
                    """,
                    [
                        tenant, new_id("bot"), body.account_id, body.name, detail.kind.value,
                        detail.strategy_id, version.strategy_version_id, Jsonb(version.spec),
                        version.spec_hash, body.mandate_id, Jsonb(instrument_ids), Jsonb(wire_schedule),
                        Jsonb(stored), capital.currency, capital.amount,
                        Jsonb(Book(cash=capital.amount).to_json()), key, request_hash,
                        principal.subject, now, now, body.guided_start_id,
                    ],
                )
            ).fetchone()  # fmt: skip
            if row is None:  # the same key arrived twice at once
                raise ApiError.conflict("This request is already being handled. Try again.")
            less = contracts.MAY_HOLD_LESS if spec.contracts is not None else ""
            await self._note(conn, row, "CONTROL", f"The bot was created. It does nothing until it is started.{less}")  # fmt: skip
            await self._publish(conn, row)
        return bot_model(row), True

    async def _check_contracts(self, tenant: str, body: models.BotCreate, spec: StrategySpec, capital: models.Money) -> None:  # fmt: skip
        """A bot for futures or options needs an instrument that has them and, for options, a
        permission that allows the loss of everything one purchase may cost."""
        if not contracts.BOTS_MAY_TRADE_CONTRACTS:
            raise ApiError.validation(contracts.NOT_YET)
        assert self.prices is not None and isinstance(spec.params, RulesParams)
        if len(body.instrument_ids) != 1:
            raise ApiError.validation("A strategy in futures or options takes exactly one instrument.")  # fmt: skip
        kind = contracts.asset_class_of(spec)
        if self.mandates is None:
            raise ApiError.dependency_unavailable("The risk service")
        try:
            listed = await self.prices.contracts(tenant, body.instrument_ids[0], kind)
        except Unavailable as exc:
            raise ApiError.dependency_unavailable("The market data service") from exc
        if not listed:
            raise ApiError.validation("There are no simulated futures or options on this instrument.")  # fmt: skip
        if kind == "FUTURE":
            return
        try:
            mandate = await self.mandates.mandate(tenant, body.account_id, body.mandate_id)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The risk service") from exc
        if mandate is None:
            raise ApiError.not_found("Mandate")
        spent = capital.amount * spec.params.allocation_pct / 100
        most = mandate.terms.max_loss
        if most.currency != capital.currency or spent > most.amount:
            raise ApiError.validation(f"An option can lose all that is paid for it. This bot may pay {format_decimal(spent)} {capital.currency} for one, and the permission allows a loss of {format_decimal(most.amount)} {most.currency}. Give the bot less capital, or a permission with a larger loss.")  # fmt: skip

    async def _check_goal(self, tenant: str, body: models.BotCreate, goal: Goal, capital: models.Money) -> None:  # fmt: skip
        """A bot stays inside what the author of the strategy set out to risk with it, which
        was approved with the rules. More needs a new version, and so a new approval."""
        most = goal.capital
        if capital.currency != most.currency:
            raise ApiError.validation(f"This strategy is written for money in {most.currency}, not {capital.currency}.")  # fmt: skip
        if capital.amount > most.amount:
            raise ApiError.validation(f"This strategy is written for at most {format_decimal(most.amount)} {most.currency}. Give the bot no more than that, or save a new version of the strategy.")  # fmt: skip
        if self.mandates is None:
            raise ApiError.dependency_unavailable("The risk service")
        try:
            mandate = await self.mandates.mandate(tenant, body.account_id, body.mandate_id)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The risk service") from exc
        if mandate is None:
            raise ApiError.not_found("Mandate")
        allowed, limit = mandate.terms.max_loss, goal.max_loss
        if allowed.currency != limit.currency or allowed.amount > limit.amount:
            raise ApiError.validation(f"This strategy may lose at most {format_decimal(limit.amount)} {limit.currency}, and the permission allows {format_decimal(allowed.amount)} {allowed.currency}. Give a permission with a smaller largest loss, or save a new version of the strategy.")  # fmt: skip

    async def _check_guided(self, principal: Principal, body: models.BotCreate, plan_id: str) -> None:  # fmt: skip
        """A bot joins only an autopilot that is on, its own maker's, with a strategy of it."""
        assert self.strategies is not None
        try:
            selection = await self.strategies.selection(principal.tenant_id, plan_id)
        except Unavailable as exc:
            raise ApiError.dependency_unavailable("The autopilot") from exc
        if selection is None or selection.created_by != principal.subject:
            raise ApiError.not_found("Autopilot")
        if selection.status.value != "ON":
            raise ApiError.conflict("The autopilot of this guided start is off.")
        if body.strategy_version_id not in selection.strategy_version_ids:
            raise ApiError.validation("This strategy version is not one of the guided start.")
        # The plan's test covered a set of instruments together. A bot that trades fewer, more
        # or others runs something that was never tested, whatever sent the request.
        tested = next((t for t in selection.tested or [] if t.strategy_version_id == body.strategy_version_id), None)  # fmt: skip
        if tested is not None and set(body.instrument_ids) != set(tested.instrument_ids):
            raise ApiError.validation("A bot of a guided start trades exactly the instruments its strategy was tested on. Start it from the guided start again.")  # fmt: skip

    @staticmethod
    async def _check_siblings(conn: Connection, body: models.BotCreate, plan_id: str) -> None:
        """All bots of a plan share one account and one mandate, so that the mandate's
        capital and loss limits bind them together and not each for itself."""
        rows = await (
            await conn.execute(
                "SELECT account_id, mandate_id, strategy_version_id FROM bots WHERE guided_start_id = %s",
                [plan_id],
            )
        ).fetchall()  # fmt: skip
        if any((r["account_id"], r["mandate_id"]) != (body.account_id, body.mandate_id) for r in rows):  # fmt: skip
            raise ApiError.conflict("The bots of one guided start share one account and one permission.")  # fmt: skip
        if any(r["strategy_version_id"] == body.strategy_version_id for r in rows):
            raise ApiError.conflict("This guided start already has a bot for this strategy.")

    # -- read ----------------------------------------------------------------------------

    async def get(self, principal: Principal, bot_id: str) -> models.Bot:
        async with self.oms.db.tenant(principal.tenant_id) as conn:
            row = await self._row(conn, bot_id)
            if row is None or not self._may_read(principal, row["account_id"]):
                raise ApiError.not_found("Bot")
            runs = await (
                await conn.execute(
                    # A plan still being carried out is shown once it has an outcome.
                    "SELECT * FROM bot_runs WHERE bot_id = %s AND outcome <> 'PLANNED' "
                    "ORDER BY run_id DESC LIMIT %s",
                    [bot_id, RECENT],
                )
            ).fetchall()
        return bot_model(row, list(runs))

    async def listing(
        self, principal: Principal, account_id: str | None, after: str | None, limit: int
    ) -> tuple[list[models.Bot], str | None]:
        if account_id is not None and not self._may_read(principal, account_id):
            return [], None
        query = "SELECT * FROM bots WHERE true"
        values: list[Any] = []
        if account_id is not None:
            query += " AND account_id = %s"
            values.append(account_id)
        elif not principal.has_any_role(OVERSEERS):
            query += " AND account_id = ANY(%s)"
            values.append(sorted(principal.account_ids))
        if after is not None:
            query += " AND bot_id < %s"
            values.append(after)
        async with self.oms.db.tenant(principal.tenant_id) as conn:
            rows = await (await conn.execute(query + " ORDER BY bot_id DESC LIMIT %s", [*values, limit + 1])).fetchall()  # fmt: skip
        following = rows[limit - 1]["bot_id"] if len(rows) > limit else None
        return [bot_model(row) for row in rows[:limit]], following

    # -- control -------------------------------------------------------------------------

    async def _halt_reason(self, row: Row) -> str | None:
        """Why risk forbids this bot to act now, or None. Raises ``Unavailable`` if risk
        cannot say."""
        if self.oms.risk is None:
            raise Unavailable("risk")
        try:
            halts = await self.oms.risk.active_halts(row["tenant_id"])
        except Refused as refused:
            raise Unavailable(f"halts: {refused.status}") from refused
        for halt in halts:
            scope = halt.scope.value
            covered = (
                scope in ("PLATFORM", "TENANT")
                or (scope == "ACCOUNT" and halt.scope_id == row["account_id"])
                or (scope == "STRATEGY" and halt.scope_id == row["strategy_version_id"])
                or (scope == "BOT" and halt.scope_id == row["bot_id"])
            )
            if covered:
                return f"Trading is halted for this {scope.lower()} by the risk service."
        return None

    async def control(self, principal: Principal, bot_id: str, action: str) -> models.Bot:
        tenant = principal.tenant_id
        async with self.oms.db.tenant(tenant) as conn:
            row = await self._row(conn, bot_id)
        if row is None or not self._may_read(principal, row["account_id"]):
            raise ApiError.not_found("Bot")
        self.oms.may_trade(principal, row["account_id"])
        if action in ("start", "resume"):
            # Checked before the bot is switched on, so that a halted bot is never shown as running.
            try:
                halted = await self._halt_reason(row)
            except Unavailable as exc:
                raise ApiError.dependency_unavailable("The risk service") from exc
            if halted is not None:
                raise ApiError.conflict(f"{halted} The bot stays as it is.")
            # Only an approved version of a strategy that is not suspended is switched on.
            try:
                stopped = await self._strategy_stopped(row)
            except Unavailable as exc:
                raise ApiError.dependency_unavailable("The strategy registry") from exc
            if stopped is not None:
                raise ApiError.conflict(f"{stopped} The bot stays as it is.")
        now = self.clock()
        async with self.oms.db.tenant(tenant) as conn:
            row = await self._row(conn, bot_id, lock=True)
            assert row is not None
            state = row["state"]
            if action == "start":
                if state in ("STOPPED", "ERROR"):
                    row = await self._change_state(conn, row, "RUNNING", STARTED, next_run_at=schedule.first_run(row["schedule"], now), failures=0)  # fmt: skip
                elif state != "RUNNING":
                    raise ApiError.conflict(f"A {state.lower()} bot is resumed or stopped, not started.")  # fmt: skip
            elif action == "pause":
                if state == "RUNNING":
                    row = await self._change_state(conn, row, "PAUSED", "Paused by a person. Resting orders stay in the market.")  # fmt: skip
                elif state != "PAUSED":
                    raise ApiError.conflict(f"A {state.lower()} bot cannot be paused.")
            elif action == "resume":
                if state in ("PAUSED", "HALTED"):
                    book = Book.from_json(row["book"])
                    book.rejections = 0
                    book.withdrawn = False
                    row = await self._change_state(
                        conn, row, "RUNNING", "Resumed by a person.", failures=0,
                        next_run_at=schedule.first_run(row["schedule"], now),
                        book=Jsonb(book.to_json()),
                    )  # fmt: skip
                elif state != "RUNNING":
                    raise ApiError.conflict(f"A {state.lower()} bot is started, not resumed.")
            elif action == "stop":
                if state != "STOPPED":
                    row = await self._change_state(
                        conn, row, "STOPPED",
                        "Stopped by a person. Resting orders are cancelled; what the bot holds is kept.",
                        next_run_at=now,
                    )  # fmt: skip
            else:
                raise ApiError.validation("Unknown action.")
        if action in ("pause", "stop"):
            await self._cancel_unprocessed(row)
        if action == "stop":
            await self.cancel_resting(tenant, bot_id)
        return await self.get(principal, bot_id)

    async def cancel_resting(self, tenant_id: str, bot_id: str) -> None:
        """Ask the order manager to cancel every order of the bot that has not ended."""
        async with self.oms.db.tenant(tenant_id) as conn:
            row = await self._row(conn, bot_id)
        assert row is not None
        for order_id in Book.from_json(row["book"]).working:
            try:
                await self.oms.cancel(tenant_id, order_id)
            except Exception:  # the pass asks again
                log.exception("bot %s: could not cancel order %s", bot_id, order_id)
        await self.settle(tenant_id, bot_id)

    # -- fills ---------------------------------------------------------------------------

    async def _sync(self, row: Row, book: Book) -> list[Fill]:
        """Book every fill not yet booked and drop orders that have ended."""
        fills: list[Fill] = []
        for order_id, working in list(book.working.items()):
            order = await self.oms.get(row["tenant_id"], order_id)
            if order is None:
                continue
            for fill in (order.fills or [])[working.fills_seen :]:
                realised = book.apply_fill(
                    working, fill.quantity, fill.price.amount, fill.fees.total
                )
                fills.append(
                    Fill(
                        at=fill.executed_at, instrument_id=working.instrument_id, side=working.side,  # type: ignore[arg-type]
                        quantity=fill.quantity, price=fill.price.amount, reference_price=fill.price.amount,
                        costs=fill.fees.total, order_type=working.order_type, reason=working.reason,  # type: ignore[arg-type]
                        tag=base_tag(working.tag), partial=working.filled < working.quantity, realised=realised,
                    )
                )  # fmt: skip
            if order.state.value in FINAL:
                del book.working[order_id]
        return fills

    def _strategy(self, row: Row, book: Book, fills: list[Fill]) -> Strategy:
        spec = spec_of(row)
        strategy: Strategy
        if spec.contracts is not None:
            strategy = contracts.strategy_of(spec, row["instrument_ids"][0], [])
        else:
            strategy = build_strategy(spec, list(row["instrument_ids"]))
        strategy.restore(book.strategy_state)
        for fill in fills:
            strategy.on_fill(fill)
        book.strategy_state = strategy.snapshot()
        return strategy

    async def settle(self, tenant_id: str, bot_id: str) -> None:
        """Book new fills of a bot outside a decision, for example after a stop."""
        async with self.oms.db.tenant(tenant_id) as conn:
            row = await self._row(conn, bot_id)
        if row is None:
            return
        book = Book.from_json(row["book"])
        fills = await self._sync(row, book)
        now = self.clock()
        try:
            ending = await self._end_contracts(row, book, fills, now)
        except Unavailable as exc:
            log.warning("bot %s: the end of a contract is not booked yet: %s", bot_id, exc)
        else:
            if ending is None:
                return  # another pass was faster
            row = ending[0]
        if fills:
            self._strategy(row, book, fills)
        async with self.oms.db.tenant(tenant_id) as conn:
            locked = await self._row(conn, bot_id, lock=True)
            assert locked is not None
            if locked["book"] != row["book"]:
                return  # another pass was faster; it booked the same fills
            await self._update(
                conn, locked, book=Jsonb(book.to_json()), updated_at=now,
                next_run_at=now + schedule.POLL, state_reason=self._reason_now(locked, book),
            )  # fmt: skip

    @staticmethod
    def _reason_now(row: Row, book: Book) -> str | None:
        """What a bot says about its state, without a contract it no longer has."""
        said: str | None = row["state_reason"]
        if row["state"] == "RUNNING":
            return said
        return contracts.with_still_held(said, row["state"], book)

    async def _sold_by_hand(self, row: Row, contract_id: str) -> Decimal:
        """How many more units of a contract the account sold than it bought in orders that no
        bot placed."""
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            answer = await (
                await conn.execute(
                    """
                    SELECT coalesce(sum(CASE WHEN intent ->> 'side' = 'SELL' THEN filled_quantity
                                             ELSE -filled_quantity END), 0) AS units
                      FROM orders
                     WHERE account_id = %s AND intent ->> 'instrument_id' = %s
                       AND intent ->> 'mandate_id' IS NULL
                    """,
                    [row["account_id"], contract_id],
                )
            ).fetchone()
        assert answer is not None
        return max(Decimal(answer["units"]), Decimal(0))

    async def _end_contracts(
        self, row: Row, book: Book, fills: list[Fill], now: datetime
    ) -> tuple[Row, bool] | None:
        """Book every held future or option that has ended, once, and keep the book at once.

        Returns the bot's row and whether a contract is still waiting for its result, or None
        when another pass changed the book meanwhile. ``fills`` are told to the strategy
        first and are then empty."""
        book.forget_contracts()
        over = contracts.ended(book, now)
        if not over:
            return row, False
        assert self.prices is not None
        # An order in it that is not known to have ended, UNKNOWN too, may still have sold it.
        free = [i for i in over if not any(w.instrument_id == i for w in book.working.values())]
        finals = await self.prices.final_settlements(row["tenant_id"], free)
        settled, notes = [], []
        for contract_id in free:
            final = finals.get(contract_id)
            if final is None or final.settled_at > now or final.price < 0 or not final.simulated or final.currency != row["currency"]:  # fmt: skip
                continue
            fill, said = contracts.book_end(book, final, await self._sold_by_hand(row, contract_id))
            settled.append(fill)
            notes.append(said)
        waits = len(settled) < len(over)
        if not settled:
            return row, waits
        self._strategy(row, book, [*fills, *settled])
        fills.clear()
        book.forget_contracts()
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["book"] != row["book"]:
                return None
            row = await self._update(
                conn, locked, book=Jsonb(book.to_json()), updated_at=now,
                state_sequence=locked["state_sequence"] + 1,
                state_reason=self._reason_now(locked, book),
            )  # fmt: skip
            await self._note(conn, row, "CONTROL", " ".join(notes))
            await self._publish(conn, row)
        return row, waits

    # -- the pass ------------------------------------------------------------------------

    async def tick(self, tenant_id: str, bot_id: str) -> str:
        """One pass for one bot. Returns what happened, for logs and tests."""
        now = self.clock()
        async with self.oms.db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT * FROM bots WHERE bot_id = %s FOR UPDATE SKIP LOCKED", [bot_id]
                )
            ).fetchone()
            if row is None or (row["next_run_at"] is not None and row["next_run_at"] > now):
                return "NOT_DUE"
            if row["state"] != "RUNNING":
                await self._update(conn, row, next_run_at=now + LEASE)
            else:
                row = await self._update(conn, row, next_run_at=now + LEASE, last_heartbeat_at=now)
            row = await self._book_sent(conn, row)
        if row["state"] != "RUNNING":
            waiting = Book.from_json(row["book"])
            if waiting.working and (row["state"] == "STOPPED" or (row["state"] == "HALTED" and waiting.withdrawn)):  # fmt: skip
                # Its orders were to leave the market and some are still there: ask again.
                await self.cancel_resting(tenant_id, bot_id)
            else:
                await self.settle(tenant_id, bot_id)
            return "SETTLED"
        try:
            return await self._pass(row, now)
        except Unavailable as exc:
            # Something the bot needs did not answer. It decides nothing and looks again.
            log.warning("bot %s: no decision: %s", bot_id, exc)
            return await self._after_trouble(row, f"A service the bot needs did not answer ({exc}). Nothing was decided.", count=False)  # fmt: skip
        except Exception as exc:
            log.exception("bot %s: the pass failed", bot_id)
            return await self._after_trouble(row, f"The pass stopped on an internal error ({type(exc).__name__}), which was logged.", count=True)  # fmt: skip

    async def _book_sent(self, conn: Connection, row: Row) -> Row:
        """Put the orders of an unfinished plan that did reach risk or the venue into the
        book, and mark them in the plan. A pass that was cut off after sending an order had
        not saved it yet; whatever becomes of the rest of the plan, the bot has to know what
        it bought. Book and mark are saved together, so an order is booked once."""
        pending = await (
            await conn.execute(
                "SELECT run_id, plan FROM bot_runs WHERE bot_id = %s AND outcome = 'PLANNED' ORDER BY run_id LIMIT 1",
                [row["bot_id"]],
            )
        ).fetchone()  # fmt: skip
        if pending is None:
            return row
        plan, book = pending["plan"], Book.from_json(row["book"])
        found = False
        for planned in plan.get("orders", []):
            if planned.get("booked"):
                continue
            order = await (
                await conn.execute(
                    "SELECT order_id FROM orders WHERE account_id = %s AND client_order_id = %s "
                    "AND state NOT IN ('CREATED', 'RISK_REJECTED', 'REJECTED')",
                    [row["account_id"], planned["client_order_id"]],
                )
            ).fetchone()
            if order is None:
                continue
            planned["booked"] = order["order_id"]
            _take_on(book, order["order_id"], planned)
            found = True
        if not found:
            return row
        await conn.execute(
            "UPDATE bot_runs SET plan = %s WHERE run_id = %s", [Jsonb(plan), pending["run_id"]]
        )
        return await self._update(conn, row, book=Jsonb(book.to_json()))

    async def _after_trouble(self, row: Row, summary: str, *, count: bool) -> str:
        now = self.clock()
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["state"] != "RUNNING":
                return "SKIPPED"
            failures = locked["failures"] + 1 if count else locked["failures"]
            if failures >= MAX_FAILURES:
                await self._change_state(
                    conn, locked, "ERROR", f"Stopped after {failures} failed passes. {summary}",
                    outcome="FAILED", alert=True, failures=failures,
                )  # fmt: skip
                stopped = True
            else:
                stopped = False
        if stopped:
            await self._cancel_unprocessed(row)
            return "ERROR"
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["state"] != "RUNNING":
                return "SKIPPED"
            await self._update(conn, locked, failures=failures, next_run_at=schedule.next_run(locked["schedule"], now))  # fmt: skip
            if count or locked["state_reason"] != summary:
                # Told once, not on every look while the trouble lasts.
                await self._update(conn, locked, state_reason=summary)
                await self._note(
                    conn, locked, "FAILED" if count else "SKIPPED", summary, alert=count
                )
        return "FAILED" if count else "SKIPPED"

    async def _stop_running(self, row: Row, book: Book, state: str, reason: str) -> str:
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["state"] == "RUNNING":
                await self._change_state(
                    conn, locked, state, reason, outcome="HALTED", alert=True,
                    book=Jsonb(book.to_json()), next_run_at=self.clock() + schedule.POLL,
                )  # fmt: skip
        await self._cancel_unprocessed(row)
        return state

    async def _halt_and_withdraw(self, row: Row, book: Book, reason: str) -> str:
        """Halt the bot and take its resting orders out of the market. The book remembers
        that this was asked, so a cancel that fails is asked for again on every later visit."""
        book.withdrawn = True
        await self._stop_running(row, book, "HALTED", reason)
        await self.cancel_resting(row["tenant_id"], row["bot_id"])
        return "HALTED"

    async def _recent_candles(
        self, tenant: str, instrument_id: str, name: str, interval: timedelta, lookback: int, now: datetime
    ) -> tuple[list[models.Candle], str]:  # fmt: skip
        """The newest ``lookback`` candles, read backwards from now, restated in today's
        shares for splits and bonus issues, with the hash of the actions applied.

        A market open all day fills the first window. A market with nights, weekends and
        holidays needs older windows, each twice as long, until there are enough candles or
        the furthest point worth reading is reached. The cost follows the number of candles
        wanted, never the candle size.
        """
        assert self.prices is not None
        furthest = now - interval * lookback * _SPARSEST - _CLOSED_DAYS
        found: dict[datetime, models.Candle] = {}
        end, window = now, interval * (lookback + 2)
        basis: str | None = None
        while True:
            start = max(end - window, furthest)
            candles, said = await self.prices.adjusted_candles(tenant, instrument_id, name, start, end)  # fmt: skip
            if basis is not None and said != basis:
                raise Unavailable("candles: the corporate actions changed while reading")
            basis = said
            for candle in candles:
                found[candle.start] = candle
            if len(found) >= lookback or start <= furthest:
                return [found[at] for at in sorted(found)], basis
            end, window = start, window * 2

    async def _basis_moved(
        self, row: Row, book: Book, name: str, interval: timedelta, now: datetime
    ) -> list[str]:
        """The instruments whose corporate actions on record are no longer the ones the
        bot last decided on. One small read each; none for a bot that never decided."""
        assert self.prices is not None
        moved = []
        for instrument_id, known in book.basis.items():
            _, said = await self.prices.adjusted_candles(row["tenant_id"], instrument_id, name, now - interval, now)  # fmt: skip
            if said != known:
                moved.append(instrument_id)
        return moved

    async def _pass(self, row: Row, now: datetime) -> str:
        tenant, bot_id = row["tenant_id"], row["bot_id"]
        book = Book.from_json(row["book"])
        fills = await self._sync(row, book)
        ending = await self._end_contracts(row, book, fills, now)
        if ending is None:
            return "SKIPPED"
        row, waits_for_an_end = ending

        # Before anything is sent, also from a stored plan: is the bot still allowed to act?
        halted = await self._halt_reason(row)
        if halted is not None:
            return await self._stop_running(row, book, "HALTED", halted)
        assert self.prices is not None and self.strategies is not None
        spec = spec_of(row)
        interval = timedelta(seconds=SECONDS[spec.interval.value])

        # A version nobody approved, or a suspended strategy, stops the bot on any pass, also
        # one that would only idle because the market is closed or no candle is new. When
        # research cannot be asked here, the paths that send anything ask again and fail
        # closed there; idling sends nothing.
        try:
            stopped = await self._strategy_stopped(row)
        except Unavailable:
            stopped = None
        if stopped is not None:
            # Orders resting at the venue could still fill for a version nobody approved or
            # a strategy that was just switched off.
            return await self._halt_and_withdraw(row, book, stopped)

        # Asked on every pass, also one that finishes a stored plan. It only ever takes buying
        # away; what the bot holds is still sold by its own rules.
        stand_by = await self._stand_by(row, now)
        row = await self._set_stand_by(row, book, stand_by)

        # A split or bonus issue since the bot last decided: what it holds, what it remembers
        # and any plan it stored are in the old shares. Checked before a stored plan is sent
        # and also when the market is closed.
        moved = await self._basis_moved(row, book, spec.interval.value, interval, now)
        if any(exposed(book, spec, instrument_id) for instrument_id in moved):
            return await self._halt_and_withdraw(row, book, SHARES_CHANGED)
        if waits_for_an_end:
            return await self._after_trouble(row, contracts.WAITS_FOR_THE_END, count=False)

        async with self.oms.db.tenant(tenant) as conn:
            pending = await (
                await conn.execute(
                    "SELECT * FROM bot_runs WHERE bot_id = %s AND outcome = 'PLANNED' ORDER BY run_id LIMIT 1",
                    [bot_id],
                )
            ).fetchone()  # fmt: skip
        if pending is not None:
            # A plan that was stored but not finished is finished exactly as stored, unless
            # it has grown old or the strategy was suspended meanwhile. Then it is dropped.
            if fills:
                self._strategy(row, book, fills)
            if moved:
                return await self._drop_plan(row, book, pending, "The plan for this candle was dropped: a split or bonus issue changed the shares it was sized in.")  # fmt: skip
            if any(
                not o.get("booked") and o.get("contract") and datetime.fromisoformat(o["contract"]["expiry"]) <= now
                for o in pending["plan"].get("orders", [])
            ):  # fmt: skip
                return await self._drop_plan(row, book, pending, "The plan for this candle was dropped: a contract in it has ended.")  # fmt: skip
            waits = gaps.LOOK if spec.kind is models.StrategyKind.ARBITRAGE else interval
            if _too_old(pending["bar_at"], waits, now):
                return await self._drop_plan(row, book, pending, "The plan for this candle was dropped: it was too old to send.")  # fmt: skip
            reason = await self._strategy_stopped(row)
            if reason is not None:
                return await self._stop_running(row, book, "HALTED", reason)
            plan = pending["plan"] if stand_by is None else _only_sells(pending["plan"])
            return await self._execute(row, book, pending["run_id"], plan, pending["bar_at"])

        if not schedule.is_open(row["schedule"], now):
            return await self._idle(row, book, fills, now)
        if spec.kind is models.StrategyKind.ARBITRAGE:
            return await self._look_for_gaps(row, book, spec, interval, moved, now, may_buy=stand_by is None)  # fmt: skip
        # A bot on daily candles looks thousands of times a day and decides once. Whether the
        # shares changed was asked above, so between two candles its history is not read.
        if _no_new_candle_yet(row, interval, now):
            return await self._idle(row, book, fills, now)

        instrument_ids: list[str] = list(row["instrument_ids"])
        strategy = self._strategy(row, book, fills)
        longest = max((s.period for s in strategy.indicators.values()), default=1)
        lookback = min(max(longest * 3 + 10, 60), 1000)
        bars: dict[str, list[Bar]] = {}
        basis: dict[str, str] = {}
        for instrument_id in instrument_ids:
            candles, basis[instrument_id] = await self._recent_candles(tenant, instrument_id, spec.interval.value, interval, lookback, now)  # fmt: skip
            series = _closed_bars(candles, interval, now)
            if series:
                bars[instrument_id] = series
        # A split or bonus issue since the bot last decided: what it holds and remembers is
        # in the old shares. Checked before anything else is done with the new history.
        for instrument_id in instrument_ids:
            if book.basis.get(instrument_id, basis[instrument_id]) != basis[instrument_id] and exposed(book, spec, instrument_id):  # fmt: skip
                return await self._halt_and_withdraw(row, book, SHARES_CHANGED)
        if not bars:
            return await self._idle(row, book, fills, now)
        latest = max(series[-1].start for series in bars.values())
        if row["last_bar_at"] is not None and latest <= row["last_bar_at"]:
            return await self._idle(row, book, fills, now)
        if _too_old(latest, interval, now):
            return await self._skip_bar(row, book, latest, "The newest candle is too old to act on. Nothing was decided.")  # fmt: skip
        reason = await self._strategy_stopped(row)
        if reason is not None:
            return await self._stop_running(row, book, "HALTED", reason)

        rules: dict[str, InstrumentRules] = {}
        sources: dict[str, list[dict[str, Any]]] = {}
        for instrument_id in instrument_ids:
            instrument = await self.prices.instrument(tenant, instrument_id)
            if instrument is None:
                raise Unavailable("an instrument of the bot is no longer listed")
            rules[instrument_id] = _rules(instrument)
            # Whose prices the bot decides on, for the record of every order it plans.
            sources[instrument_id] = pricing.restricted_sources(instrument)
        # The bot's own money is worked out from the same prices, so the bot keeps every
        # restricted source it has ever decided on.
        kept = pricing.merged(row["price_sources"], *sources.values())
        if kept != row["price_sources"]:
            async with self.oms.db.tenant(tenant) as conn:
                row = await self._update(conn, row, price_sources=Jsonb(kept))

        # Orders are sized and priced on the newest close, which the data service gives in
        # the shares that trade today. As a guard that does not rest on the same service's
        # arithmetic, it is held against the live quote: if the two are far apart, as after
        # a split one of them does not show, nothing is decided on them.
        for instrument_id, series in bars.items():
            quote = await self.prices.quote(tenant, instrument_id)
            if quote is not None and _far_apart(series[-1].close, quote):
                return await self._stop_running(row, book, "HALTED", NOT_TODAYS_SHARES)
        book.basis = basis

        views: dict[str, View] = {}
        closes: dict[str, Decimal] = {}
        for instrument_id, series in bars.items():
            closes[instrument_id] = series[-1].close
            if series[-1].start != latest:
                continue  # no candle at this time: the strategy does not see the instrument now
            columns = {name: [getattr(b, name) for b in series] for name in ("open", "high", "low", "close")}  # fmt: skip
            computed = {
                name: indicators.compute(
                    s.type, s.period, source=columns[s.source], high=columns["high"],
                    low=columns["low"], close=columns["close"], width=s.width,
                )
                for name, s in strategy.indicators.items()
            }  # fmt: skip
            views[instrument_id] = View(series, computed, len(series) - 1)
        market: _Contracts | None = None
        if spec.contracts is not None:
            market = await self._contracts_now(row, book, spec, interval, bars)
            strategy = contracts.strategy_of(spec, instrument_ids[0], list(market.listed.values()), market.closes)  # fmt: skip
            strategy.restore(book.strategy_state)
            for contract_id in book.holdings:
                close = await self._contract_close(tenant, contract_id, spec.interval.value, interval, latest)  # fmt: skip
                if close is not None:
                    closes[contract_id] = close
        book.mark(closes)
        context = Context(
            now=latest, step=book.step, views=views, cash=book.available_cash(),
            equity=book.equity(closes), positions=book.positions(),
            open_orders=book.open_orders(), rules=rules,
        )  # fmt: skip
        decision = strategy.on_bar(context)
        book.step += 1
        book.strategy_state = strategy.snapshot()
        orders, cancel = _leave(book, decision, closes)
        left_out: list[str] = []
        if market is not None:
            assert isinstance(strategy, ContractStrategy)
            if strategy.last_choice is not None and strategy.last_choice.contract is None:
                left_out.append(f"Nothing was bought: {strategy.last_choice.reason}.")
            orders, more = await self._priced(row, book, market, orders, closes, rules, sources, spec.interval.value, interval, latest)  # fmt: skip
            left_out += more
        plan = self._plan(row, book, orders, cancel, closes, rules, latest, sources)
        if market is not None:
            plan["notes"] = [*left_out, *plan["notes"]]
            for planned in plan["orders"]:
                planned["contract"] = contracts.terms_of(market.listed[planned["instrument_id"]])
        if stand_by is not None:
            plan = _only_sells(plan)

        return await self._carry_out(row, book, plan, latest, now)

    async def _carry_out(self, row: Row, book: Book, plan: dict[str, Any], at: datetime, now: datetime) -> str:  # fmt: skip
        """Store what was decided and then send it."""
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["state"] != "RUNNING" or locked["last_bar_at"] != row["last_bar_at"]:
                return "SKIPPED"  # paused or stopped meanwhile, or decided by another pass
            run_id = await self._note(conn, locked, "PLANNED", "Deciding.", bar_at=at, plan=plan)
            row = await self._update(
                conn, locked, book=Jsonb(book.to_json()), last_bar_at=at, last_decision_at=now,
                failures=0, updated_at=now,
            )  # fmt: skip
        return await self._execute(row, book, run_id, plan, at)

    async def _look_for_gaps(
        self, row: Row, book: Book, spec: StrategySpec, interval: timedelta, moved: list[str],
        now: datetime, *, may_buy: bool,
    ) -> str:  # fmt: skip
        """One look of a price gap bot: read every quote together, decide, order at once."""
        assert self.prices is not None
        tenant, instrument_ids = row["tenant_id"], list(row["instrument_ids"])
        if book.working:
            # An order that is not known to have ended may still fill: nothing is decided on
            # top of it, and it is not sent again.
            return await self._idle(row, book, [], now)
        listed = []
        for instrument_id in instrument_ids:
            instrument = await self.prices.instrument(tenant, instrument_id)
            if instrument is None:
                raise Unavailable("an instrument of the bot is no longer listed")
            listed.append(instrument)
            if instrument_id not in book.basis or instrument_id in moved:
                _, book.basis[instrument_id] = await self.prices.adjusted_candles(tenant, instrument_id, spec.interval.value, now - interval, now)  # fmt: skip
        sources = {i.instrument_id: pricing.restricted_sources(i) for i in listed}
        kept = pricing.merged(row["price_sources"], *sources.values())
        if kept != row["price_sources"]:
            async with self.oms.db.tenant(tenant) as conn:
                row = await self._update(conn, row, price_sources=Jsonb(kept))
        # A copy: the row keeps what was read, to tell whether another pass was faster.
        state = book.strategy_state = deepcopy(book.strategy_state)
        legs = await self._legs(row, gaps.wanted_legs(state))
        quotes = await self.prices.quotes(tenant, instrument_ids)
        decided = gaps.decide(state, book, spec, Decimal(row["capital"]), listed, quotes, legs, now, may_buy=may_buy)  # fmt: skip
        if decided.stopped is not None:
            return await self._stop_running(row, book, "HALTED", decided.stopped)
        if not decided.requests:
            if decided.notes:
                async with self.oms.db.tenant(tenant) as conn:
                    await self._note(conn, row, "NO_ACTION", " ".join(dict.fromkeys(decided.notes)), bar_at=now)  # fmt: skip
            return await self._idle(row, book, [], now)
        closes = {i: q.bid for i, q in quotes.items() if q.bid is not None}
        for instrument_id, holding in book.holdings.items():
            closes.setdefault(instrument_id, holding.average_cost)
        rules = {i.instrument_id: _rules(i) for i in listed}
        plan = self._plan(row, book, decided.requests, [], closes, rules, now, sources)
        plan["notes"] = [*decided.notes, *plan["notes"]]
        gaps.attach(state, plan, decided)
        return await self._carry_out(row, book, plan, now, now)

    async def _legs(self, row: Row, client_order_ids: list[str]) -> dict[str, gaps.Leg]:
        """What became of orders of the bot that have ended, by the ID they were planned with.
        A sale that went in pieces counts as one. One that was never sent is left out."""
        legs: dict[str, gaps.Leg] = {}
        for name in client_order_ids:
            async with self.oms.db.tenant(row["tenant_id"]) as conn:
                found = await (
                    await conn.execute(
                        "SELECT order_id FROM orders WHERE account_id = %s AND (client_order_id = %s OR client_order_id LIKE %s)",
                        [row["account_id"], name, f"{name}-%"],
                    )
                ).fetchall()  # fmt: skip
            for one in found:
                order = await self.oms.get(row["tenant_id"], one["order_id"])
                assert order is not None
                fills = order.fills or []
                units = sum((f.quantity for f in fills), _ZERO)
                value = sum((f.quantity * f.price.amount for f in fills), _ZERO)
                known = legs.get(name)
                if known is not None:
                    units, value = units + known.units, value + known.value
                legs[name] = gaps.Leg(
                    order.intent.instrument_id, order.intent.side.value, units, value
                )
        return legs

    async def _contracts_now(
        self, row: Row, book: Book, spec: StrategySpec, interval: timedelta,
        bars: dict[str, list[Bar]],
    ) -> _Contracts:  # fmt: skip
        """The contracts that can be chosen now, and any other the bot still has."""
        assert self.prices is not None
        tenant, underlying_id = row["tenant_id"], row["instrument_ids"][0]
        found = await self.prices.contracts(tenant, underlying_id, contracts.asset_class_of(spec))
        listed = {c.instrument_id: c for c in found}
        for contract_id in {*book.holdings, *(w.instrument_id for w in book.working.values())}:
            if contract_id not in listed:
                mine = await self.prices.instrument(tenant, contract_id)
                if mine is None:
                    raise Unavailable("a contract the bot holds is no longer listed")
                listed[contract_id] = mine
        underlying = await self.prices.instrument(tenant, underlying_id)
        if underlying is None:
            raise Unavailable("an instrument of the bot is no longer listed")
        ends = candle_ends(underlying.calendar, interval, bars[underlying_id][-1:])
        return _Contracts(listed, ends.__getitem__)

    async def _contract_close(self, tenant: str, contract_id: str, name: str, interval: timedelta, at: datetime) -> Decimal | None:  # fmt: skip
        """What the contract closed at in the candle the bot decides on, or None."""
        assert self.prices is not None
        found = await self.prices.candles(tenant, contract_id, name, at, at + interval)
        return next((c.close for c in found if c.start == at and c.close > 0), None)

    async def _priced(
        self, row: Row, book: Book, market: _Contracts, wanted: list[OrderRequest],
        closes: dict[str, Decimal], rules: dict[str, InstrumentRules],
        sources: dict[str, list[dict[str, Any]]], name: str, interval: timedelta, at: datetime,
    ) -> tuple[list[OrderRequest], list[str]]:  # fmt: skip
        """Add prices and rules of the contracts the orders are in. A purchase without a price
        that two sources agree on is left out, and so is every one while an earlier purchase
        is not known to have ended: it may have been filled."""
        assert self.prices is not None
        kept, notes = [], []
        for order in wanted:
            contract = market.listed[order.instrument_id]
            rules[order.instrument_id] = _rules(contract)
            sources[order.instrument_id] = pricing.restricted_sources(contract)
            if order.side == "SELL":
                # A sale does not wait for a price: it only needs one for the smallest size.
                closes.setdefault(order.instrument_id, book.holdings[order.instrument_id].average_cost)  # fmt: skip
                kept.append(order)
                continue
            if any(w.side == "BUY" for w in book.working.values()):
                notes.append("Nothing was bought: an earlier purchase is not known to have ended.")
                continue
            close = await self._contract_close(row["tenant_id"], order.instrument_id, name, interval, at)  # fmt: skip
            quote = await self.prices.quote(row["tenant_id"], order.instrument_id)
            if close is None or quote is None or quote.ask is None:
                notes.append(f"Nothing was bought: {contract.symbol} has no price now.")
                continue
            if _far_apart(close, quote):
                notes.append(f"Nothing was bought: the last candle of {contract.symbol} and its quote are far apart.")  # fmt: skip
                continue
            closes[order.instrument_id] = max(close, quote.ask)
            notes.append(f"Chosen: {order.reason}.")
            offered = quote.ask_size
            if offered and order.quote_amount is not None:
                # Few lots of a contract are on offer at a time, and risk refuses an order for
                # more than that. The size is the smaller of this and what the money buys.
                if order.quote_amount > offered * closes[order.instrument_id] * BUY_BUFFER:
                    notes.append(f"Only {offered:f} units were on offer, so no more are bought.")
                order = replace(order, quantity=offered)
            kept.append(order)
        return kept, notes

    async def _permission_ended(self, row: Row) -> bool:
        """Whether the bot's mandate has reached its end date. Risk decides that for every
        order; the bot asks so that it stops trying to buy and goes on selling."""
        key = (row["tenant_id"], row["mandate_id"])
        if key not in self._mandate_ends:
            if self.mandates is None:
                return False
            try:
                mandate = await self.mandates.mandate(row["tenant_id"], row["account_id"], row["mandate_id"])  # fmt: skip
            except Refused as refused:
                raise Unavailable(f"mandates: {refused.status}") from refused
            if mandate is None:
                return False  # risk refuses its orders and says why
            self._mandate_ends[key] = mandate.terms.expires_at
        return bool(self.clock() >= self._mandate_ends[key])

    async def _stand_by(self, row: Row, now: datetime) -> str | None:
        """Why a bot may not buy now, or None: its permission has ended or, for a bot of an
        autopilot, it is not the one that may. No answer means it may not."""
        if await self._permission_ended(row):
            return PERMISSION_ENDED
        plan_id = row["guided_start_id"]
        if plan_id is None:
            return None
        assert self.strategies is not None
        try:
            selection = await self.strategies.selection(row["tenant_id"], plan_id)
        except Unavailable:
            return "The autopilot could not be asked, so the bot decides nothing until it answers again."
        if selection is None:
            return "The autopilot of this bot can no longer be found, so the bot buys nothing."
        if selection.status.value != "ON":
            return "The autopilot is off, so the bot buys nothing more."
        if now >= selection.valid_until:
            return "The daily check of the strategies is overdue, so the bot buys nothing until it has been made again."  # fmt: skip
        if selection.strategy_version_id is None:
            return "No strategy passes its test now, so the bot buys nothing."
        if selection.strategy_version_id != row["strategy_version_id"]:
            return "The autopilot has named another strategy, so this bot buys nothing."
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            # Its book, and what a pass that is under way or was cut off has not booked yet:
            # an unfinished plan, an order that has not ended, a fill of a stored plan.
            others = await (
                await conn.execute(
                    f"""
                    SELECT b.name, b.book,
                      (b.state = 'RUNNING' AND EXISTS (
                         SELECT 1 FROM bot_runs r WHERE r.bot_id = b.bot_id AND r.outcome = 'PLANNED'))
                      OR EXISTS (
                         SELECT 1 FROM orders o WHERE o.account_id = b.account_id
                           AND o.intent ->> 'bot_id' = b.bot_id AND o.state NOT IN {_ENDED})
                      OR EXISTS (
                         SELECT 1 FROM bot_runs r
                         CROSS JOIN LATERAL jsonb_array_elements(r.plan -> 'orders') p
                         JOIN orders o ON o.account_id = b.account_id
                                      AND o.client_order_id = p ->> 'client_order_id'
                         WHERE r.bot_id = b.bot_id AND r.outcome = 'PLANNED'
                           AND p ->> 'booked' IS NULL AND o.filled_quantity > 0)
                      AS unsettled
                    FROM bots b WHERE b.guided_start_id = %s AND b.bot_id <> %s ORDER BY b.bot_id
                    """,  # noqa: S608
                    [plan_id, row["bot_id"]],
                )
            ).fetchall()
        for other in others:
            book = Book.from_json(other["book"])
            if (
                other["unsettled"]
                or book.working
                or any(h.quantity != 0 for h in book.holdings.values())
            ):
                return f"“{other['name']}” still holds what it bought or has an order under way. This bot may buy once that has ended."  # fmt: skip
        return None

    async def _set_stand_by(self, row: Row, book: Book, reason: str | None) -> Row:
        """Record why the bot may not buy, once for each change, and take its buy orders out
        of the market while that lasts."""
        if row["stand_by_reason"] != reason:
            async with self.oms.db.tenant(row["tenant_id"]) as conn:
                locked = await self._row(conn, row["bot_id"], lock=True)
                assert locked is not None
                await self._note(conn, locked, "CONTROL", reason or "The autopilot has named this bot's strategy: it may buy.", alert=reason == PERMISSION_ENDED)  # fmt: skip
                row = await self._update(
                    conn, locked, stand_by_reason=reason, state_sequence=locked["state_sequence"] + 1,
                    updated_at=self.clock(),
                )  # fmt: skip
                await self._publish(conn, row)
        if reason is not None:
            await self._cancel_unprocessed(row, side="BUY")
            for order_id, working in list(book.working.items()):
                if working.side == "BUY":
                    await self.oms.cancel(row["tenant_id"], order_id)
        return row

    async def _strategy_stopped(self, row: Row) -> str | None:
        """Why the bot's strategy version may no longer be run, or None."""
        assert self.strategies is not None
        detail = await self.strategies.version(row["tenant_id"], row["strategy_version_id"])
        if detail is None or detail.version.spec_hash != row["spec_hash"]:
            return "The strategy version of this bot can no longer be found unchanged."
        if detail.status.value in ("SUSPENDED", "RETIRED"):
            return "The strategy was suspended, so the bot stopped deciding."
        return _not_approved(detail)

    async def _cancel_unprocessed(self, row: Row, *, side: str | None = None) -> None:
        """Cancel orders of the bot that were created and never processed, or only those of
        one side. They have not reached risk or the venue, and after this they never will."""
        tenant = row["tenant_id"]
        async with self.oms.db.tenant(tenant) as conn:
            created = await (
                await conn.execute(
                    "SELECT order_id FROM orders WHERE account_id = %s AND intent ->> 'bot_id' = %s AND state = 'CREATED' "
                    "AND (%s::text IS NULL OR intent ->> 'side' = %s)",
                    [row["account_id"], row["bot_id"], side, side],
                )
            ).fetchall()  # fmt: skip
        for order in created:
            try:
                await self.oms.cancel(tenant, order["order_id"])
            except Exception:
                log.exception("bot %s: could not cancel order %s", row["bot_id"], order["order_id"])

    async def _drop_plan(self, row: Row, book: Book, pending: Row, summary: str) -> str:
        """End a stored plan without sending the rest of it. An order of the plan that was
        created but never processed is cancelled; it never reached risk or the venue."""
        tenant = row["tenant_id"]
        await self._cancel_unprocessed(row)
        async with self.oms.db.tenant(tenant) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            await conn.execute(
                "UPDATE bot_runs SET outcome = 'NO_ACTION', summary = %s, alert = true WHERE run_id = %s",
                [summary, pending["run_id"]],
            )
            await self._update(conn, locked, book=Jsonb(book.to_json()), next_run_at=self.clock())
        return "DROPPED"

    async def _idle(self, row: Row, book: Book, fills: list[Fill], now: datetime) -> str:
        """Nothing new to decide on: keep the book current and look again later."""
        if fills:
            self._strategy(row, book, fills)
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            changes: dict[str, Any] = {"next_run_at": schedule.next_run(locked["schedule"], now)}
            if locked["book"] == row["book"]:
                changes["book"] = Jsonb(book.to_json())
            if locked["state"] == "RUNNING" and locked["state_reason"] and locked["failures"] == 0:
                changes["state_reason"] = None
            await self._update(conn, locked, **changes)
        return "IDLE"

    async def _skip_bar(self, row: Row, book: Book, bar_at: datetime, summary: str) -> str:
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            await self._note(conn, locked, "SKIPPED", summary, bar_at=bar_at)
            await self._update(
                conn, locked, last_bar_at=bar_at, book=Jsonb(book.to_json()),
                next_run_at=schedule.next_run(locked["schedule"], self.clock()),
            )  # fmt: skip
        return "SKIPPED"

    # -- from what the strategy wants to orders ------------------------------------------

    def _plan(
        self, row: Row, book: Book, wanted: Any, cancel_tags: Any, closes: dict[str, Decimal],
        rules: dict[str, InstrumentRules], bar_at: datetime,
        sources: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """Size every order on the bot's own book and give each its IDs. Nothing is sent
        here. What cannot be ordered is noted with the reason."""
        cancels: list[str] = []
        notes: list[str] = []
        orders: list[dict[str, Any]] = []
        for tag in cancel_tags:
            cancels += [w.order_id for w in book.by_tag(base_tag(tag)) if w.order_id not in cancels]
        # Sells that leave the market first: what they speak for can be sold again. Not the
        # ones replaced below, whose replacement speaks for the same units.
        withdrawn = [i for i in cancels if book.working[i].side == "SELL"]
        cash = book.available_cash()
        stem = re.sub(r"[^A-Za-z0-9]", "", row["bot_id"])[-20:]
        request: OrderRequest
        for request in wanted:
            rule, close = rules[request.instrument_id], closes.get(request.instrument_id)
            if close is None:
                notes.append("An order was left out because its instrument has no price.")
                continue
            price = request.price
            if price is not None:
                # A buy limit is rounded down and a sell limit up; a stop the other way round,
                # so rounding never makes an order more eager than the strategy asked.
                up = (request.side == "SELL") == (request.order_type == "LIMIT")
                price = quantize_to_step(
                    price, rule.tick_size, Rounding.UP if up else Rounding.DOWN
                )
            resting = book.by_tag(request.tag) if request.tag else []
            replaces: list[str] = []
            piece = 1
            if request.side == "BUY":
                cash += sum((w.remaining * w.reserve for w in resting), _ZERO)
                reference = price if request.order_type == "LIMIT" and price is not None else close * BUY_BUFFER  # fmt: skip
                budget = cash if request.quote_amount is None else min(request.quote_amount, cash)
                quantity = request.quantity
                if quantity is None or quantity * reference > budget:
                    quantity = indicators.CONTEXT.divide(budget, reference)
                reserve = reference
            else:
                held = book.sellable(request.instrument_id, without_tag=request.tag or None, without=withdrawn)  # fmt: skip
                quantity = held if request.sell_all or request.quantity is None else min(request.quantity, held)  # fmt: skip
                reserve = _ZERO
            quantity = quantize_to_step(quantity, rule.lot_size, Rounding.DOWN)
            too_small = quantity < rule.min_quantity or (
                rule.min_notional is not None and quantity * (price or close) < rule.min_notional
            )
            if resting:
                covers = sum((w.remaining for w in resting), _ZERO)
                alike = all(
                    w.side == request.side and w.order_type == request.order_type and w.price == price
                    for w in resting
                )  # fmt: skip
                if alike and covers == quantity and not too_small:
                    if request.side == "BUY":
                        cash -= sum((w.remaining * w.reserve for w in resting), _ZERO)
                    continue  # what rests already is what the strategy wants
                if alike and request.side == "SELL" and len(resting) >= MAX_PIECES and covers < quantity:  # fmt: skip
                    # Even the most pieces do not cover all of it. They stay, because sending
                    # them again would cover no more, and the rest is tried as one more order:
                    # it goes once the account's limits let it.
                    piece, quantity = len(resting) + 1, quantity - covers
                    too_small = quantity < rule.min_quantity or (
                        rule.min_notional is not None and quantity * (price or close) < rule.min_notional
                    )  # fmt: skip
                    if too_small:
                        continue
                else:
                    replaces = [w.order_id for w in resting]
                    cancels += [i for i in replaces if i not in cancels]
            if quantity <= 0 or too_small:
                holding = book.holdings.get(request.instrument_id)
                if request.sell_all and holding is not None and held == holding.quantity:
                    book.leaving.pop(request.instrument_id, None)  # too little ever to be sold
                if request.side == "BUY" or request.sell_all or request.quantity:
                    notes.append(f"A {request.side.lower()} order was left out: its size is below the smallest order of the instrument.")  # fmt: skip
                continue
            if request.side == "BUY":
                cash -= quantity * reserve
            kind = request.order_type
            orders.append(
                {
                    "client_order_id": f"bot-{stem}-{int(bar_at.timestamp())}-{len(orders)}",
                    "decision_id": new_id("decision"),
                    "candidate_id": new_id("candidate"),
                    "decided_at": self.clock().isoformat(),
                    "instrument_id": request.instrument_id,
                    "side": request.side,
                    "type": kind,
                    "quantity": format(quantity, "f"),
                    "limit_price": format(price, "f") if kind == "LIMIT" and price is not None else None,
                    "stop_price": format(price, "f") if kind == "STOP" and price is not None else None,
                    "time_in_force": "IOC" if kind == "MARKET" else "GTC",
                    "tag": request.tag if piece == 1 else piece_tag(request.tag, piece),
                    "piece": piece,
                    "reason": request.reason,
                    "reserve": format(reserve, "f"),
                    # What it must keep to, should risk's figures change it before it goes.
                    "least": {
                        "tick_size": format(rule.tick_size, "f"),
                        "lot_size": format(rule.lot_size, "f"),
                        "quantity": format(rule.min_quantity, "f"),
                        "notional": format(rule.min_notional or _ZERO, "f"),
                        "price": format(price or close, "f"),
                    },
                    "replaces": replaces[0] if replaces else None,
                    "waits_for": [
                        i for i in dict.fromkeys([*withdrawn, *replaces, *_met_by(book, cancels, kind, price)])
                        if request.side == "SELL" and book.working[i].instrument_id == request.instrument_id
                    ],
                    # Stored with the plan, so a pass finished later records the same.
                    "price_sources": (sources or {}).get(request.instrument_id, []),
                    # What the bot held when it decided, whatever its resting stop order has
                    # reserved. Research is told it with a sale; it is not part of the order
                    # or of the candidate.
                    "held": format(book.holdings[request.instrument_id].quantity, "f")
                    if request.instrument_id in book.holdings
                    else "0",
                }
            )  # fmt: skip
        return {"cancel": cancels, "orders": orders, "notes": notes}

    def _candidate(self, row: Row, planned: dict[str, Any]) -> dict[str, Any]:
        """The first event of the order's record: what the rules asked for, and no claim a
        model or a forecast would make. Built from the stored plan alone, so a pass that is
        finished later records exactly the same candidate."""
        now = datetime.fromisoformat(planned["decided_at"])
        body: dict[str, Any] = {
            "candidate_id": planned["candidate_id"],
            "decision_id": planned["decision_id"],
            "tenant_id": row["tenant_id"],
            "account_scope": row["account_id"],
            "strategy_version": row["strategy_version_id"],
            "instrument_ids": [planned["instrument_id"]],
            "venue_ids": [VENUE],
            "side": planned["side"],
            "observation_time": now,
            "expiry_time": now + self.oms.intent_ttl,
            "quantity": planned["quantity"],
            "policy_version": BOT_RULES,
            "eligibility_status": "UNKNOWN",
            "decision_code": "RECEIVED",
            "decision_reason": "OK",
            "candidate_hash": "0" * 64,
            "trace_id": planned["client_order_id"],
            "mode": "PAPER",
            "simulated": True,
        }
        body = pricing.mark(body, planned.get("price_sources") or [])
        return pricing.seal(models.OpportunityCandidate.model_validate(body))

    async def _execute(self, row: Row, book: Book, run_id: int, plan: dict[str, Any], bar_at: datetime | None) -> str:  # fmt: skip
        tenant, bot_id = row["tenant_id"], row["bot_id"]
        notes: list[str] = list(plan.get("notes", []))
        # A pass that waited for a cancel left its refused orders here, to be listed at the end.
        refused_ids: list[str] = list(plan.get("refused", []))
        order_ids: list[str] = [*refused_ids]
        done: list[dict[str, Any]] = []
        waiting: list[dict[str, Any]] = []
        only_sells = False
        stopping: str | None = None
        placed = 0  # orders risk approved; refused ones are listed with the pass all the same
        for order_id in plan.get("cancel", []):
            if order_id in book.working:
                await self.oms.cancel(tenant, order_id)
        fills = await self._sync(row, book)
        # A sell goes once the orders it takes over from have left the market and risk knows it:
        # until then risk counts them as well and refuses what would be more than is held.
        before = {i for p in plan.get("orders", []) if not p.get("booked") for i in p.get("waits_for", [])}  # fmt: skip
        in_the_way = before & book.working.keys() | await self._untold(tenant, before)
        origin_source = "REBALANCE" if row["kind"] == "REBALANCING" else "BOT"
        queue = list(plan.get("orders", []))
        while queue:
            planned = queue.pop(0)
            if planned.get("booked"):  # sent by a pass that was cut off, and in the book since
                order_ids.append(planned["booked"])
                done.append(planned)
                placed += 1
                continue
            if only_sells and planned["side"] == "BUY":
                continue
            if in_the_way.intersection(planned.get("waits_for", [])):
                waiting.append(planned)
                continue
            if planned.get("waits_for"):
                # The orders it waited for are gone, but may have sold something first.
                left = min(Decimal(planned["quantity"]), book.sellable(planned["instrument_id"]))
                if left <= 0:
                    notes.append("A sell order was left out: a resting order had sold it first.")
                    continue
                # Decided anew, now that it may go: a record that is as old as the wait would
                # no longer be signed. Stored first, so a pass that is cut off after sending
                # repeats exactly this order.
                ready = {
                    **planned, "quantity": format(left, "f"), "waits_for": [],
                    "decided_at": self.clock().isoformat(),
                }  # fmt: skip
                plan = {**plan, "orders": [ready if o is planned else o for o in plan["orders"]]}
                await self._store_plan(tenant, run_id, plan)
                planned = ready
            if planned.get("after"):
                # The sale of a price gap: only for what its purchase filled, decided anew and
                # stored first for the same reasons as above.
                filled = (await self._legs(row, [planned["after"]])).get(planned["after"])
                bought = filled.units if filled is not None else _ZERO
                if bought <= 0:
                    notes.append("The purchase did not fill, so nothing was sold.")
                    continue
                units = min(Decimal(planned["quantity"]), bought, book.sellable(planned["instrument_id"]))  # fmt: skip
                ready = {
                    **planned, "quantity": format(units, "f"), "after": None,
                    "decided_at": self.clock().isoformat(),
                }  # fmt: skip
                plan = {**plan, "orders": [ready if o is planned else o for o in plan["orders"]]}
                await self._store_plan(tenant, run_id, plan)
                planned = ready
            if planned["side"] == "BUY" and planned.get("replaces") in book.working:
                notes.append(
                    "A replacement waits until the order it replaces is confirmed cancelled."
                )
                continue
            if "least" in planned:
                fitting, why, rest = await self._fitting(row, planned, origin_source)
                if why is not None:
                    notes.append(why)
                if fitting is None:
                    continue
                # Settled once and stored first: a pass that is cut off after this repeats exactly
                # this order. Asked again, risk could count the order's own reservation.
                # What a sale leaves over is stored with it and goes next.
                settled = {k: v for k, v in fitting.items() if k != "least"}
                more = [] if rest is None else [rest]
                plan = {**plan, "notes": notes, "orders": [n for o in plan["orders"] for n in ([settled, *more] if o is planned else [o])]}  # fmt: skip
                queue = [*more, *queue]
                await self._store_plan(tenant, run_id, plan)
                planned = settled
            if self.oms.passport is None:
                raise Unavailable("the Passport")
            try:
                await self.oms.passport.append(
                    tenant, decision_id=planned["decision_id"], event_type="CANDIDATE_ADMITTED",
                    event_time=datetime.fromisoformat(planned["decided_at"]), payload=self._candidate(row, planned),
                    key=f"{planned['client_order_id']}-candidate",
                )  # fmt: skip
            except Refused as refused:
                notes.append(f"An order was not placed: its record was refused ({refused.code or refused.status}).")  # fmt: skip
                stopping = (
                    stopping or "The Passport refused the bot's record, so no order was placed."
                )
                continue
            request = _request(row, planned)
            origin = Origin(origin_source, bot_id, row["strategy_version_id"], row["mandate_id"])
            created, _ = await self.oms.create(
                tenant, request, origin=origin, price_sources=planned.get("price_sources")
            )
            order = await self.oms.process(tenant, created["order_id"], manual=False)
            order_ids.append(order["order_id"])
            if order["state"] in ("RISK_REJECTED", "REJECTED"):
                reasons = [str(code) for code in order["reason_codes"] or []]
                refused_ids.append(order["order_id"])
                notes.append(f"A {planned['side'].lower()} order was refused ({', '.join(reasons) or 'no reason given'}).")  # fmt: skip
                if "EXPIRED" in reasons and await self._permission_ended(row):
                    # Ended since this pass began: from now on the bot only sells. A buy that
                    # came too late says nothing about the bot; a refused sell still counts.
                    book.rejections += planned["side"] == "SELL"
                    only_sells = True
                    notes.append(STANDING_BY)
                    continue
                book.rejections += 1
                # A sale in pieces is one sale and one refusal. What is left of it is asked for
                # again on the next candle.
                while queue and _is_rest_of(queue[0], planned):
                    queue.pop(0)
                if _STOPPING.intersection(reasons):
                    stopping = stopping or f"Risk refused the bot's order ({', '.join(reasons)}). Check its mandate and any halt."  # fmt: skip
                continue
            book.rejections = 0
            placed += 1
            _take_on(book, order["order_id"], planned)
            done.append({**planned, "booked": order["order_id"]})
        fills += await self._sync(row, book)
        if fills:
            self._strategy(row, book, fills)
        if stopping is None and book.rejections >= MAX_REJECTIONS:
            stopping = f"Risk refused {book.rejections} orders of the bot in a row."
        if waiting and stopping is None:
            rest = {**plan, "orders": [*done, *waiting], "notes": notes, "refused": refused_ids}
            if await self._wait(row, book, run_id, rest):
                return "WAITING"
        if waiting:
            notes.append("A sell order waited for the end of the order it takes over from.")

        if placed:
            summary = f"Placed {placed} order{'s' if placed != 1 else ''}."
        else:
            summary = "No order: the rules asked for nothing on this candle." if not notes else "No order was placed."  # fmt: skip
        summary = " ".join([summary, *dict.fromkeys(notes)])
        now = self.clock()
        async with self.oms.db.tenant(tenant) as conn:
            locked = await self._row(conn, bot_id, lock=True)
            assert locked is not None
            await conn.execute(
                "UPDATE bot_runs SET outcome = %s, summary = %s, order_ids = %s, alert = %s WHERE run_id = %s",
                ["ORDERED" if placed else "NO_ACTION", summary[:500], Jsonb(order_ids), bool(notes) and not placed, run_id],
            )  # fmt: skip
            locked = await self._update(
                conn, locked, book=Jsonb(book.to_json()), updated_at=now, state_reason=None,
                state_sequence=locked["state_sequence"] + 1,
                next_run_at=schedule.next_run(locked["schedule"], now),
            )  # fmt: skip
            await self._publish(conn, locked)
            if stopping is not None and locked["state"] == "RUNNING":
                await self._change_state(conn, locked, "HALTED", stopping, outcome="HALTED", alert=True)  # fmt: skip
                return "HALTED"
        # The bot's own work on this candle is finished and stored. Only now, and without
        # waiting, research is told what the rules decided.
        self._tell(row, plan, bar_at)
        return "ORDERED" if placed else "NO_ACTION"

    async def _fitting(
        self, row: Row, planned: dict[str, Any], source: str
    ) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
        """An order as risk's own figures let it go, what to say about it, and what is left of a
        sale that is too large for one order. A purchase gets
        the size the permission's capital still has room for; none is left when there is no room
        for the smallest one. A sale whose limit the market has long passed gets the lowest price
        risk takes: it still trades at once, and with the old one it would be refused on every
        candle until the price came back. A sale larger than the largest order goes in pieces:
        what is held can have been bought in several orders or have risen since, and it must
        be possible to sell it (ADR 0090).

        Risk is asked, because it alone knows everything it counts: what the account holds in
        the permission's instruments and in contracts on them, every open order, and the
        account's own price limit. The answer only makes a purchase smaller or a sale's limit
        higher. The order itself is decided by risk like any other. When risk does not answer,
        nothing is sent."""
        assert self.oms.risk is not None
        origin = Origin(source, row["bot_id"], row["strategy_version_id"], row["mandate_id"])

        async def ask(order: dict[str, Any]) -> tuple[models.RiskPreview, dict[str, models.RiskCheck]]:  # fmt: skip
            assert self.oms.risk is not None
            intent = self.oms._intent(row["tenant_id"], _request(row, order), source=source, replaces=None, origin=origin)  # fmt: skip
            try:
                preview = await self.oms.risk.preview(intent)
            except Refused as refused:
                raise Unavailable(f"risk preview: {refused.status}") from refused
            return preview, {check.check: check for check in preview.checks if not check.passed}

        preview, failed = await ask(planned)
        least = {name: Decimal(value) for name, value in planned["least"].items()}
        if planned["side"] == "SELL":
            far = failed.get("price_collar")
            if planned["type"] == "LIMIT" and far is not None and far.limit is not None:
                # The price may move a little between this answer and the order.
                price = quantize_to_step(Decimal(far.limit) * BUY_BUFFER, least["tick_size"], Rounding.UP)  # fmt: skip
                planned = {**planned, "limit_price": format(price, "f")}
                # Asked once more: at the higher price the order counts for more.
                preview, failed = await ask(planned)
            return self._in_pieces(planned, failed.get("max_order_notional"), least)
        if "self_trade" in failed:
            return None, OWN_ORDER_IN_THE_WAY, None
        over = failed.get("mandate_max_capital")
        whole = preview.estimated_notional
        if over is None or over.limit is None or over.observed is None or whole is None:
            return planned, None, None  # any other refusal is risk's own to make and to explain
        quantity = Decimal(planned["quantity"])
        left = whole.amount - (Decimal(over.observed) - Decimal(over.limit))
        # The price may move a little between this answer and the order.
        fits = indicators.CONTEXT.divide(quantity * max(left, _ZERO), whole.amount * BUY_BUFFER)
        fits = quantize_to_step(fits, least["lot_size"], Rounding.DOWN)
        if fits <= 0 or fits < least["quantity"] or fits * least["price"] < least["notional"]:
            return None, FILLED_UP, None
        return {**planned, "quantity": format(fits, "f")}, FITTED, None

    def _in_pieces(
        self, planned: dict[str, Any], over: models.RiskCheck | None, least: dict[str, Decimal]
    ) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
        """A sale, and what is left of it when it is larger than risk's largest order. The rest
        is an order of its own, with its own record, and is measured again before it goes."""
        number = int(planned.get("piece", 1))
        if over is None or over.limit is None or over.observed is None:
            return planned, None, None
        if number > MAX_PIECES:
            return None, None, None  # said when the others were sent, and tried on every candle
        quantity = Decimal(planned["quantity"])
        # The price may move a little between this answer and the order.
        fits = indicators.CONTEXT.divide(quantity * Decimal(over.limit), Decimal(over.observed) * BUY_BUFFER)  # fmt: skip
        fits = quantize_to_step(fits, least["lot_size"], Rounding.DOWN)

        def sellable(units: Decimal) -> bool:
            return units >= least["quantity"] and units * least["price"] >= least["notional"]

        if fits < quantity and not sellable(quantity - fits):
            # Too little would be left for an order of its own: leave that much more.
            short = max(least["quantity"], indicators.CONTEXT.divide(least["notional"], least["price"]))  # fmt: skip
            fits = quantity - quantize_to_step(short, least["lot_size"], Rounding.UP)
        if fits >= quantity or fits <= 0 or not sellable(fits):
            return planned, None, None  # risk refuses it, and says why
        piece = {"whole": planned["quantity"], **planned, "quantity": format(fits, "f")}
        if number >= MAX_PIECES:
            then = LEFT_TO_SELL if planned["type"] == "MARKET" else LEFT_WAITING
            return piece, TOO_MANY_PIECES.format(left=format(quantity - fits, "f")) + then, None
        first = planned["client_order_id"]
        if number > 1:
            first = first.rpartition("-")[0]
        rest = {
            **planned, "quantity": format(quantity - fits, "f"), "piece": number + 1,
            "client_order_id": f"{first}-{number + 1}", "replaces": None,
            "decision_id": new_id("decision"), "candidate_id": new_id("candidate"),
            "decided_at": self.clock().isoformat(), "tag": piece_tag(planned["tag"], number + 1),
        }  # fmt: skip
        return piece, IN_PIECES, rest

    async def _store_plan(self, tenant: str, run_id: int, plan: dict[str, Any]) -> None:
        async with self.oms.db.tenant(tenant) as conn:
            await conn.execute("UPDATE bot_runs SET plan = %s WHERE run_id = %s", [Jsonb(plan), run_id])  # fmt: skip

    async def _untold(self, tenant: str, order_ids: set[str]) -> set[str]:
        """Which of these orders have ended without risk having heard of it. What is waiting
        is delivered first, so this is usually none."""
        if not order_ids:
            return set()
        await deliver(self.oms, tenant)
        async with self.oms.db.tenant(tenant) as conn:
            rows = await (
                await conn.execute(
                    "SELECT DISTINCT order_id FROM follow_ups "
                    "WHERE order_id = ANY(%s) AND kind = 'RISK' AND done_at IS NULL",
                    [list(order_ids)],
                )
            ).fetchall()
        return {r["order_id"] for r in rows}

    async def _wait(self, row: Row, book: Book, run_id: int, plan: dict[str, Any]) -> bool:
        """Keep the rest of a plan whose sell may only go once a cancel is confirmed, and look
        again shortly. False when the bot was stopped meanwhile, which ends the plan."""
        async with self.oms.db.tenant(row["tenant_id"]) as conn:
            locked = await self._row(conn, row["bot_id"], lock=True)
            assert locked is not None
            if locked["state"] != "RUNNING":
                return False
            await conn.execute("UPDATE bot_runs SET plan = %s WHERE run_id = %s", [Jsonb(plan), run_id])  # fmt: skip
            now = self.clock()
            await self._update(conn, locked, book=Jsonb(book.to_json()), updated_at=now, next_run_at=now + schedule.POLL)  # fmt: skip
        return True

    # -- telling research ----------------------------------------------------------------

    def _tell(self, row: Row, plan: dict[str, Any], bar_at: datetime | None) -> None:
        """Start telling research what the rules decided on this candle, so that a person
        can see it under Opportunities when the strategy version has a tested forecast.

        Nothing comes back to the bot: the task is not awaited, its answer is not read and
        its failure is only logged. It never places, changes or cancels an order.
        """
        orders = plan.get("orders", [])
        if self.signals is None or self.prices is None or bar_at is None or not orders:
            return
        if row["kind"] == models.StrategyKind.ARBITRAGE.value:
            return  # it follows quotes, so no test on candles stands behind it
        if spec_of(row).contracts is not None:
            return  # its tested trades are not told apart from those in the instrument yet
        key = (row["tenant_id"], row["strategy_version_id"])
        now = self.clock()
        # Entries whose hour has passed are forgotten, so the list never outgrows the
        # versions asked about in the last hour.
        for passed in [k for k, until in self._untested.items() if until <= now]:
            del self._untested[passed]
        if key in self._untested:
            return
        task = asyncio.get_running_loop().create_task(self._send_signals(row, orders, bar_at))
        self._telling.add(task)
        task.add_done_callback(self._telling.discard)

    async def _send_signals(self, row: Row, orders: list[dict[str, Any]], bar_at: datetime) -> None:  # fmt: skip
        assert self.signals is not None and self.prices is not None
        tenant = row["tenant_id"]
        candle = timedelta(seconds=SECONDS[spec_of(row).interval.value])
        closed = bar_at + candle
        try:
            async with asyncio.timeout(SIGNAL_TIMEOUT):
                for planned in orders:
                    if planned.get("piece", 1) > 1:
                        continue  # one sale is told once, with its first piece and all its units
                    instrument = await self.prices.instrument(tenant, planned["instrument_id"])
                    if instrument is None:
                        continue
                    signal = {
                        "account_id": row["account_id"],
                        "strategy_version_id": row["strategy_version_id"],
                        "instrument_id": planned["instrument_id"],
                        "venue_id": VENUE,
                        "asset_class": instrument.asset_class.value,
                        "side": planned["side"],
                        "quantity": planned.get("whole", planned["quantity"]),
                        "currency": instrument.quote_currency,
                        "bar_time": closed.isoformat(),
                        "expiry_time": (closed + candle).isoformat(),
                        "mode": "PAPER",
                    }
                    if planned["side"] == "SELL":
                        # A plan stored before this was kept has none: nothing held is said,
                        # and research then declines the idea rather than guess.
                        signal["available_quantity"] = planned.get("held", "0")
                    known = await self.signals.submit(tenant, signal, f"{planned['client_order_id']}-signal")  # fmt: skip
                    if not known and planned["side"] == "BUY":
                        # Only a purchase says it: tested trades are purchases and their
                        # sales, so a sale has no forecast whatever the version's tests say.
                        self._untested[(tenant, row["strategy_version_id"])] = self.clock() + ASK_AGAIN_AFTER  # fmt: skip
                        return
        except (Unavailable, Refused, TimeoutError) as error:
            log.info("signal not delivered", extra={"fields": {"bot_id": row["bot_id"], "why": str(error)[:200]}})  # fmt: skip
        except Exception:
            log.exception("signal not delivered", extra={"fields": {"bot_id": row["bot_id"]}})

    async def told(self) -> None:
        """Wait for the signals that are on their way. For shutdown and for tests."""
        while self._telling:
            await asyncio.gather(*list(self._telling), return_exceptions=True)
