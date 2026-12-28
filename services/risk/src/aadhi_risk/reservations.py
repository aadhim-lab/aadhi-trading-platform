"""Decisions and reservations: the order manager's only way to get an order past risk.

``reserveRisk`` checks one exact intent and, if every check passes, holds back its exposure
in the same transaction. Every decision for an account is taken under that account's row
lock, so two orders can never both be approved against the same remaining budget. The
decision, approved or rejected, is stored exactly as answered and published.

Life of a reservation:

    HELD  --confirm-->  WORKING  --fills / cancel / reject / expiry-->  CONSUMED / RELEASED / EXPIRED
      |                    |
      |                    +--unknown-->  LOCKED_UNKNOWN  --evidence-->  WORKING / CONSUMED / RELEASED
      +--not confirmed in time-->  EXPIRED

Only services call these endpoints, and only the order manager. The caller's tenant comes
from its token and must be the tenant of the intent.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.eligibility import has_real_prices
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Money, Rounding
from aadhi_sdk.tokens import require_service
from fastapi import APIRouter, Depends, Query, Request, Response
from psycopg.types.json import Jsonb

from aadhi_risk import budgets, contracts, engine, halts, mandates, permits, policies, shares
from aadhi_risk.context import (
    OVERSEERS,
    RISK_DAY_ZONE,
    Risk,
    RiskDep,
    Settings,
    decode_cursor,
    encode_cursor,
    queue_event,
    require_id,
)
from aadhi_risk.limits import COUNT_CEILINGS, effective
from aadhi_risk.ports import AccountValue, Unavailable
from aadhi_risk.triggers import Day, Streak, streak_of

router = APIRouter()
log = logging.getLogger("aadhi.risk.decisions")

OrderManager = Annotated[Principal, Depends(require_service("oms"))]
_ZERO = Decimal(0)
_LIVE = ("HELD", "WORKING", "LOCKED_UNKNOWN")
_TERMINAL = {"REJECTED": "RELEASED", "CANCELED": "RELEASED", "EXPIRED": "EXPIRED"}


def reservation_model(row: dict[str, Any]) -> models.RiskReservation:
    currency = row["currency"]
    return models.RiskReservation.model_validate(
        {
            "reservation_id": row["reservation_id"],
            "account_id": row["account_id"],
            "intent_hash": row["intent_hash"],
            "reserved_notional": {"amount": row["reserved_notional"], "currency": currency},
            "remaining_notional": {"amount": row["remaining_notional"], "currency": currency},
            "reserved_quantity": row["reserved_quantity"],
            "remaining_quantity": row["remaining_quantity"],
            # WORKING is the stored state of a confirmed reservation. On the wire it is HELD + confirmed.
            "status": "HELD" if row["status"] == "WORKING" else row["status"],
            "confirmed": row["status"] == "WORKING",
            "expires_at": row["expires_at"],
        }
    )


# Locking and loading -------------------------------------------------------------------


async def lock_account(
    conn: Connection, tenant_id: str, account_id: str, now: datetime | None = None
) -> dict[str, Any]:
    """Take the account's lock for the rest of the transaction and return its book. With
    ``now``, positions are first brought across any split or bonus issue whose ex-date has
    been reached, so whatever is decided under the lock counts today's shares."""
    await conn.execute(
        "INSERT INTO account_books (tenant_id, account_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        [tenant_id, account_id],
    )
    row = await (
        await conn.execute(
            "SELECT * FROM account_books WHERE account_id = %s FOR UPDATE", [account_id]
        )
    ).fetchone()
    if row is None:
        raise RuntimeError("account book is not visible; the transaction has the wrong tenant")
    if now is not None:
        await shares.restate(conn, account_id, now)
    return row


async def _expire_unconfirmed(conn: Connection, account_id: str, now: datetime) -> None:
    """An approval that was never confirmed holds nothing once its time has passed."""
    await conn.execute(
        """
        UPDATE reservations
        SET status = 'EXPIRED', remaining_quantity = 0, remaining_notional = 0, updated_at = %s
        WHERE account_id = %s AND status = 'HELD' AND expires_at <= %s
        """,
        [now, account_id, now],
    )


async def _locked_reservation(
    conn: Connection, tenant_id: str, reservation_id: str, now: datetime
) -> dict[str, Any]:
    """The reservation, under its account's lock, with stale approvals already expired."""
    found = await (
        await conn.execute(
            "SELECT account_id FROM reservations WHERE reservation_id = %s", [reservation_id]
        )
    ).fetchone()
    if found is None:
        raise ApiError.not_found("Reservation")
    await lock_account(conn, tenant_id, found["account_id"], now)
    row = await (
        await conn.execute(
            "SELECT * FROM reservations WHERE reservation_id = %s FOR UPDATE", [reservation_id]
        )
    ).fetchone()
    if row is None:
        raise ApiError.not_found("Reservation")
    return row


async def _set(conn: Connection, reservation_id: str, **changes: Any) -> dict[str, Any]:
    columns = ", ".join(f"{name} = %s" for name in changes)
    row = await (
        await conn.execute(
            f"UPDATE reservations SET {columns} WHERE reservation_id = %s RETURNING *",  # noqa: S608 - fixed column names
            [*changes.values(), reservation_id],
        )
    ).fetchone()
    if row is None:
        raise RuntimeError("the reservation was not updated")
    return row


def _instrument_facts(instrument: models.Instrument) -> engine.InstrumentFacts:
    return engine.InstrumentFacts(
        instrument_id=instrument.instrument_id,
        active=instrument.status.value == "ACTIVE",
        quote_currency=instrument.quote_currency,
        tick_size=instrument.tick_size,
        lot_size=instrument.lot_size,
        min_quantity=instrument.min_quantity if instrument.min_quantity is not None else instrument.lot_size,
        min_notional=instrument.min_notional.amount if instrument.min_notional else None,
        multiplier=instrument.contract_multiplier if instrument.contract_multiplier is not None else Decimal(1),
        asset_class=instrument.asset_class,
        prices=models.PriceKind.REAL if has_real_prices(instrument.data_source) else models.PriceKind.GENERATED,
        venue=instrument.venue,
        expiry=instrument.expiry,
        underlying_instrument_id=instrument.underlying_instrument_id,
        option_type=instrument.option_type.value if instrument.option_type else None,
        strike=instrument.strike,
    )  # fmt: skip


def _quote_facts(quote: models.Quote) -> engine.QuoteFacts:
    return engine.QuoteFacts(
        bid=quote.bid,
        ask=quote.ask,
        last=quote.last,
        as_of=quote.as_of,
        stale=quote.stale,
        disputed=bool(quote.disputed),
        bid_size=quote.bid_size,
        ask_size=quote.ask_size,
        volume=quote.volume,
    )


async def _exposures(
    conn: Connection, account_id: str, quotes: dict[str, models.Quote], now: datetime
) -> dict[str, engine.Exposure]:
    """What the account holds and what could still fill, per instrument. Positions are
    valued at a fresh quote where there is one, otherwise at the last price risk saw."""
    positions = await (
        await conn.execute(
            "SELECT instrument_id, quantity, multiplier, mark_price FROM positions "
            "WHERE account_id = %s AND quantity <> 0",
            [account_id],
        )
    ).fetchall()
    pending = await (
        await conn.execute(
            """
            SELECT instrument_id, side, sum(remaining_notional) AS notional
            FROM reservations WHERE account_id = %s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
            GROUP BY instrument_id, side
            """,
            [account_id],
        )
    ).fetchall()
    held: dict[str, Decimal] = {}
    for row in positions:
        quote = quotes.get(row["instrument_id"])
        mark = _quote_facts(quote).mark if quote is not None and not quote.stale else None
        if mark is not None and mark > 0:
            await conn.execute(
                "UPDATE positions SET mark_price = %s, updated_at = %s "
                "WHERE account_id = %s AND instrument_id = %s",
                [mark, now, account_id, row["instrument_id"]],
            )
        price = mark if mark is not None and mark > 0 else row["mark_price"]
        held[row["instrument_id"]] = row["quantity"] * price * row["multiplier"]
    buys = {r["instrument_id"]: r["notional"] for r in pending if r["side"] == "BUY"}
    sells = {r["instrument_id"]: r["notional"] for r in pending if r["side"] == "SELL"}
    return {
        key: engine.Exposure(
            position=held.get(key, _ZERO),
            pending_buys=buys.get(key, _ZERO),
            pending_sells=sells.get(key, _ZERO),
        )
        for key in {*held, *buys, *sells}
    }


_CONTRACTS = frozenset(kind.value for kind in engine.CONTRACTS)


async def contract_facts(
    conn: Connection,
    account_id: str,
    ordered: models.Instrument | None,
    value: AccountValue | None,
    quotes: Mapping[str, models.Quote],
) -> contracts.Facts | None:
    """What the account has in futures and options, and the cash that is free. None for an
    account without any that does not order one, which costs such a decision one query.

    The cash is worked out from the equity and what risk itself holds, not read from the
    ledger: a fill turns cash into a position without changing the equity, so the figure is
    right from the moment risk hears of the fill, before the ledger has booked it."""
    rows = await (
        await conn.execute(
            """
            SELECT instrument_id, asset_class, multiplier, currency, underlying_instrument_id,
                   expiry, option_type, strike, quantity AS held, 0 AS buys, 0 AS sells,
                   0 AS cost, NULL::numeric AS price
              FROM positions WHERE account_id = %(a)s AND quantity <> 0
            UNION ALL
            SELECT instrument_id, asset_class, multiplier, currency, underlying_instrument_id,
                   expiry, option_type, strike, 0,
                   CASE side WHEN 'BUY' THEN remaining_quantity ELSE 0 END,
                   CASE side WHEN 'SELL' THEN remaining_quantity ELSE 0 END,
                   CASE side WHEN 'BUY' THEN remaining_notional ELSE 0 END, unit_price
              FROM reservations
             WHERE account_id = %(a)s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
            """,
            {"a": account_id},
        )
    ).fetchall()
    ordering = ordered is not None and ordered.asset_class in engine.CONTRACTS
    if not ordering and all(row["asset_class"] not in _CONTRACTS for row in rows):
        return None
    lines: dict[str, contracts.Line] = {}
    # The ledger leaves out what it has no price for. A loss that is missing from the sum
    # would look like cash.
    cash = value.equity if value is not None and value.complete else None
    for row in rows:
        name, kind = row["instrument_id"], row["asset_class"]
        quote = quotes.get(name)
        mark = _quote_facts(quote).mark if quote is not None and not quote.stale and not quote.disputed else None  # fmt: skip
        if cash is not None and kind != "FUTURE":
            if kind is None or (row["held"] and (mark is None or mark <= 0)):
                cash = None  # what is held, or what it is worth now, is not known
            else:
                cash -= row["cost"]
                if row["held"] and mark is not None:
                    # The ledger marks at the last trade and risk at the middle. Of the two,
                    # the one that leaves less cash.
                    last = quote.last if quote is not None and quote.last else mark
                    worth = max(mark, last) if row["held"] > 0 else min(mark, last)
                    cash -= row["held"] * worth * row["multiplier"]
        if kind not in _CONTRACTS:
            continue
        line = lines.get(name) or contracts.Line(
            contracts.Contract(
                instrument_id=name, asset_class=kind, multiplier=row["multiplier"],
                currency=row["currency"], underlying_id=row["underlying_instrument_id"],
                expiry=row["expiry"], option_type=row["option_type"], strike=row["strike"],
            )
        )  # fmt: skip
        # A future rests on its price now, or on what an open purchase may pay if that is more.
        offered = row["price"] if row["buys"] else None
        prices = [p for p in (line.price, mark, offered) if p is not None]
        priced = mark is not None or not row["held"]
        lines[name] = replace(
            line,
            held=line.held + row["held"],
            pending_buys=line.pending_buys + row["buys"],
            pending_sells=line.pending_sells + row["sells"],
            price=max(prices) if prices and priced else None,
        )
    if value is not None and any(row["currency"] != value.currency for row in rows):
        cash = None  # conversion between currencies is not built
    return contracts.Facts(lines=tuple(lines.values()), free_cash=cash)


async def _groups(
    conn: Connection,
    intent: models.OrderIntent,
    exposures: Mapping[str, engine.Exposure],
    days: list[Day] | None,
    history: Mapping[str, list[Day] | None],
) -> budgets.Facts:
    """Where the account's instruments belong, which of them move with the order's, and
    what the order's own strategy holds. Called under the account's lock."""
    rows = await (
        await conn.execute(
            """
            SELECT instrument_id, venue, asset_class, currency FROM positions
             WHERE account_id = %(a)s AND quantity <> 0
            UNION ALL
            SELECT instrument_id, venue, asset_class, currency FROM reservations
             WHERE account_id = %(a)s AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
            """,
            {"a": intent.account_id},
        )
    ).fetchall()
    members: dict[str, budgets.Member] = {}
    for row in rows:
        known = members.get(row["instrument_id"], budgets.Member())
        members[row["instrument_id"]] = budgets.Member(
            venue=known.venue or row["venue"],
            asset_class=known.asset_class or row["asset_class"],
            currency=known.currency or row["currency"],
        )
    together = {
        other: budgets.moves_with(days, history.get(other))
        for other in exposures
        if other != intent.instrument_id
    }
    strategy: dict[str, engine.Exposure] | None = None
    closes = False
    if intent.strategy_version_id is not None:
        held = await (
            await conn.execute(
                """
                SELECT s.instrument_id, s.quantity AS own, p.quantity AS held
                  FROM strategy_positions s JOIN positions p USING (tenant_id, account_id, instrument_id)
                 WHERE s.account_id = %s AND s.strategy_version_id = %s AND s.quantity <> 0
                """,
                [intent.account_id, intent.strategy_version_id],
            )
        ).fetchall()
        pending = await (
            await conn.execute(
                """
                SELECT instrument_id, side, sum(remaining_notional) AS notional
                  FROM reservations
                 WHERE account_id = %s AND strategy_version_id = %s
                   AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
                 GROUP BY instrument_id, side
                """,
                [intent.account_id, intent.strategy_version_id],
            )
        ).fetchall()
        values: dict[str, Decimal] = {}
        for row in held:
            own, whole = row["own"], row["held"]
            if whole == 0 or (own > 0) != (whole > 0):
                continue  # the account no longer holds anything on that side
            # Never more than the account holds: orders by hand may have sold part of it.
            part = min(abs(own), abs(whole))
            account = exposures.get(row["instrument_id"], engine.Exposure()).position
            values[row["instrument_id"]] = account * part / abs(whole)
            if row["instrument_id"] == intent.instrument_id:
                mine = part.copy_sign(own)
                closes = engine.only_reduces(intent.side.value, intent.quantity, mine, _ZERO)
        buys = {r["instrument_id"]: r["notional"] for r in pending if r["side"] == "BUY"}
        sells = {r["instrument_id"]: r["notional"] for r in pending if r["side"] == "SELL"}
        strategy = {
            key: engine.Exposure(
                position=values.get(key, _ZERO),
                pending_buys=buys.get(key, _ZERO),
                pending_sells=sells.get(key, _ZERO),
            )
            for key in {*values, *buys, *sells}
        }
    return budgets.Facts(
        members=members, together=together, strategy=strategy, strategy_reduces=closes
    )


def account_marks(
    book: Mapping[str, Any], value: AccountValue, now: datetime
) -> tuple[date, Decimal, Decimal]:
    """The risk day, the equity the day's loss is measured from, and the peak. The one place
    these are worked out: a decision and the status a person reads use the same figures."""
    today = now.astimezone(RISK_DAY_ZONE).date()
    if book["risk_day"] == today and book["day_start_equity"] is not None:
        day_start = book["day_start_equity"]
    else:
        day_start = book["last_equity"] if book["last_equity"] is not None else value.equity
    peak = max(
        book["peak_equity"] if book["peak_equity"] is not None else value.equity, value.equity
    )
    return today, day_start, peak


async def _account_facts(
    conn: Connection, book: dict[str, Any], value: AccountValue | None, now: datetime
) -> engine.AccountFacts | None:
    """Equity now, with the marks losses are measured from. The day's opening mark is the
    last equity seen before the day began; the peak is the highest equity ever seen."""
    if value is None:
        return None
    today, day_start, peak = account_marks(book, value, now)
    await conn.execute(
        """
        UPDATE account_books SET currency = %s, risk_day = %s, day_start_equity = %s,
               peak_equity = %s, last_equity = %s, updated_at = %s
        WHERE account_id = %s
        """,
        [value.currency, today, day_start, peak, value.equity, now, book["account_id"]],
    )  # fmt: skip
    return engine.AccountFacts(
        currency=value.currency, equity=value.equity, day_start_equity=day_start, peak_equity=peak
    )


# Facts from other services ---------------------------------------------------------------

# The instrument, the quotes, what the account is worth, whether the data service said
# anything about the instrument (it may have said that there is none), and its finished days.
_Facts = tuple[
    models.Instrument | None,
    dict[str, models.Quote],
    AccountValue | None,
    bool,
    list[Day] | None,
    dict[str, list[Day] | None],
    engine.Underlying | None,
]
"""The last is the finished days of every other instrument the account holds, to tell which
of them move together with the order's. None where the data service did not answer."""


async def _outside_facts(
    risk: Risk, intent: models.OrderIntent, held: list[str], compared: bool
) -> _Facts:
    """Ask the data service and the ledger. Whatever does not arrive is simply missing, and
    the engine refuses for want of it. The daily prices of what is held are asked for only
    when they are ``compared``, which a budget for positions that move together does."""
    tenant = intent.tenant_id

    async def instrument() -> models.Instrument | None:
        return await risk.market.instrument(tenant, intent.instrument_id) if risk.market else None

    async def quotes() -> dict[str, models.Quote]:
        wanted = sorted({intent.instrument_id, *held})
        return await risk.market.quotes(tenant, wanted) if risk.market else {}

    async def value() -> AccountValue | None:
        if risk.portfolio is None:
            return None
        return await risk.portfolio.account_value(tenant, intent.account_id)

    async def days() -> list[Day] | None:
        if risk.market is None:
            return None
        return await risk.market.days(tenant, intent.instrument_id, risk.clock())

    async def history() -> dict[str, list[Day] | None]:
        others = sorted({*held} - {intent.instrument_id})
        if risk.market is None or not others or not compared:
            return dict.fromkeys(others)
        market, now = risk.market, risk.clock()
        found = await asyncio.gather(
            *(market.days(tenant, other, now) for other in others), return_exceptions=True
        )
        for answer in found:
            if isinstance(answer, BaseException) and not isinstance(answer, Exception):
                raise answer
        return {
            other: answer if isinstance(answer, list) else None
            for other, answer in zip(others, found, strict=True)
        }

    results = await asyncio.gather(
        instrument(), quotes(), value(), days(), history(), return_exceptions=True
    )
    for name, result in zip(
        ("instrument", "quotes", "account value", "days", "history"), results, strict=True
    ):
        if isinstance(result, BaseException):
            if not isinstance(result, Exception):
                raise result
            log.warning("risk input unavailable", extra={"fields": {"input": name, "error": type(result).__name__}})  # fmt: skip
    found, prices, worth, before, others = results
    underlying: engine.Underlying | None = None
    if isinstance(found, models.Instrument) and found.asset_class in engine.CONTRACTS:
        underlying = await _underlying(risk, tenant, found.underlying_instrument_id)
    return (
        found if isinstance(found, models.Instrument) else None,
        prices if isinstance(prices, dict) else {},
        worth if isinstance(worth, AccountValue) else None,
        risk.market is not None and not isinstance(found, BaseException),
        before if isinstance(before, list) else None,
        others if isinstance(others, dict) else {},
        underlying,
    )


async def _underlying(risk: Risk, tenant: str, instrument_id: str | None) -> engine.Underlying:
    """What a contract is a contract on: its finished days and its price now. Whatever the
    data service does not give is missing, and the engine then adds no exposure."""
    if risk.market is None or instrument_id is None:
        return engine.Underlying()
    market = risk.market
    days, quotes = await asyncio.gather(
        market.days(tenant, instrument_id, risk.clock()),
        market.quotes(tenant, [instrument_id]),
        return_exceptions=True,
    )
    for answer in (days, quotes):
        if isinstance(answer, BaseException) and not isinstance(answer, Exception):
            raise answer
    quote = quotes.get(instrument_id) if isinstance(quotes, dict) else None
    usable = quote is not None and not quote.stale and not quote.disputed
    return engine.Underlying(
        days=days if isinstance(days, list) else None,
        mark=_quote_facts(quote).mark if quote is not None and usable else None,
    )


# reserveRisk ---------------------------------------------------------------------------


async def _stored(conn: Connection, intent: models.OrderIntent) -> dict[str, Any] | None:
    row = await (
        await conn.execute(
            "SELECT intent_hash, decision FROM risk_decisions WHERE intent_id = %s",
            [intent.intent_id],
        )
    ).fetchone()
    if row is None:
        return None
    # The stored answer belongs to exactly the terms that were decided. The hash is worked
    # out from what was sent now, so changed terms under the old hash are refused too.
    if row["intent_hash"] != intent.intent_hash or engine.intent_hash(intent) != intent.intent_hash:
        raise ApiError.conflict("This intent was already decided with different terms.")
    decision: dict[str, Any] = row["decision"]
    return decision


async def _conduct(
    conn: Connection, account_id: str, instrument_id: str, now: datetime
) -> engine.Conduct:
    """The account's open orders in the instrument, and how many it placed and let go."""
    open_rows = await (
        await conn.execute(
            """
            SELECT reservation_id, side, resting_price FROM reservations
            WHERE account_id = %s AND instrument_id = %s
              AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
            ORDER BY created_at, reservation_id
            """,
            [account_id, instrument_id],
        )
    ).fetchall()
    counts = await (
        await conn.execute(
            """
            SELECT
              count(*) FILTER (WHERE created_at > %(day)s) AS placed,
              count(*) FILTER (WHERE status IN ('RELEASED', 'EXPIRED')
                                 AND updated_at > %(hour)s
                                 AND NOT EXISTS (SELECT 1 FROM reservation_fills f
                                                 WHERE f.reservation_id = r.reservation_id)
                              ) AS unfilled
            FROM reservations r WHERE account_id = %(a)s AND instrument_id = %(i)s
            """,
            {
                "a": account_id,
                "i": instrument_id,
                "day": now - timedelta(days=1),
                "hour": now - timedelta(hours=1),
            },
        )
    ).fetchone()
    if counts is None:
        raise RuntimeError("counts were not returned")
    return engine.Conduct(
        resting=tuple(
            engine.RestingOrder(r["reservation_id"], r["side"], r["resting_price"])
            for r in open_rows
        ),
        orders_last_day=int(counts["placed"]),
        unfilled_last_hour=int(counts["unfilled"]),
    )


async def losing_streak(conn: Connection, account_id: str) -> Streak:
    """The run of losing trades the account is in, as far back as any limit counts."""
    rows = await (
        await conn.execute(
            "SELECT realized, closed_at FROM closing_trades WHERE account_id = %s "
            "ORDER BY closed_at DESC, reservation_id DESC LIMIT %s",
            [account_id, COUNT_CEILINGS["max_losing_streak"]],
        )
    ).fetchall()
    return streak_of([(r["realized"], r["closed_at"]) for r in rows])


async def _way_out(
    conn: Connection, account_id: str, instrument_id: str, side: str, without: str = ""
) -> tuple[Decimal, Decimal]:
    """The position in an instrument, and what the account's open orders on ``side`` could
    still fill, not counting the reservation ``without``."""
    row = await (
        await conn.execute(
            """
            SELECT
              coalesce((SELECT quantity FROM positions
                WHERE account_id = %(a)s AND instrument_id = %(i)s), 0) AS held,
              coalesce((SELECT sum(remaining_quantity) FROM reservations
                WHERE account_id = %(a)s AND instrument_id = %(i)s AND side = %(s)s
                  AND reservation_id <> %(w)s
                  AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')), 0) AS closing
            """,
            {"a": account_id, "i": instrument_id, "s": side, "w": without},
        )
    ).fetchone()
    assert row is not None
    return row["held"], row["closing"]


async def _evaluate(
    conn: Connection,
    intent: models.OrderIntent,
    book: dict[str, Any],
    facts: _Facts,
    now: datetime,
    settings: Settings,
) -> tuple[engine.Verdict, dict[str, Any] | None]:
    """Load everything risk holds about the account and run the rules. Called under the
    account's lock. Returns the verdict and the policy it was checked against."""
    instrument, quotes, value, instrument_answered, days, history, underlying = facts
    policy = await policies.latest_policy(conn, intent.account_id)
    limits = effective(models.RiskLimits.model_validate(policy["limits"])) if policy else None
    if limits is not None:
        limits = replace(
            limits,
            max_open_orders_per_instrument=settings.max_open_orders_per_instrument,
            max_orders_per_instrument_per_day=settings.max_orders_per_instrument_per_day,
            max_unfilled_orders_per_hour=settings.max_unfilled_orders_per_hour,
            max_spread_pct=settings.max_spread_pct,
            max_option_spread_pct=settings.max_option_spread_pct,
            max_depth_participation_pct=settings.max_depth_participation_pct,
            max_volume_participation_pct=settings.max_volume_participation_pct,
            require_liquidity_data=settings.require_liquidity_data,
        )
    mandate_row = None
    if intent.mandate_id is not None:
        mandate_row = await (
            await conn.execute("SELECT * FROM mandates WHERE mandate_id = %s", [intent.mandate_id])
        ).fetchone()
    counts = await (
        await conn.execute(
            """
            SELECT
              (SELECT count(*) FROM risk_decisions
                WHERE account_id = %(a)s AND decided_at > %(since)s) AS recent,
              (SELECT count(*) FROM reservations
                WHERE account_id = %(a)s AND status = 'LOCKED_UNKNOWN') AS unknown,
              (SELECT count(*) FROM external_trades
                WHERE account_id = %(a)s AND status = 'PARKED') AS parked,
              (SELECT count(*) FROM reconciliation_cases
                WHERE account_id = %(a)s AND status = 'OPEN') AS cases,
              (SELECT count(*) FROM risk_decisions
                WHERE account_id = %(a)s AND client_order_id = %(c)s
                  AND outcome = 'APPROVED') AS duplicates
            """,
            {
                "a": intent.account_id,
                "c": intent.client_order_id,
                "since": now - timedelta(minutes=1),
            },
        )
    ).fetchone()
    if counts is None:
        raise RuntimeError("counts were not returned")
    quote = quotes.get(intent.instrument_id)
    conduct = await _conduct(conn, intent.account_id, intent.instrument_id, now)
    held, closing = await _way_out(conn, intent.account_id, intent.instrument_id, intent.side.value)
    exposures = await _exposures(conn, intent.account_id, quotes, now)
    verdict = engine.evaluate(
        engine.Inputs(
            intent=intent,
            now=now,
            limits=limits,
            instrument=_instrument_facts(instrument) if instrument else None,
            instrument_answered=instrument_answered,
            quote=_quote_facts(quote) if quote else None,
            account=await _account_facts(conn, book, value, now),
            exposures=exposures,
            groups=await _groups(conn, intent, exposures, days, history),
            underlying=underlying,
            contracts=await contract_facts(conn, intent.account_id, instrument, value, quotes),
            halts=await halts.active_halts(conn),
            permits=await permits.current(conn),
            held=held,
            closing=closing,
            mandate=await mandates.with_contracts(
                conn, mandates.mandate_facts(mandate_row), intent.instrument_id, now
            )
            if mandate_row
            else None,
            orders_last_minute=int(counts["recent"]),
            unknown_orders=int(counts["unknown"]),
            uncounted_external_trades=int(counts["parked"]),
            open_reconciliation_cases=int(counts["cases"]),
            duplicate=int(counts["duplicates"]) > 0,
            conduct=conduct,
            streak=await losing_streak(conn, intent.account_id),
            days=days,
        )
    )
    return verdict, policy


async def _held_instruments(conn: Connection, account_id: str) -> tuple[list[str], bool]:
    """What the account holds, and whether its policy limits what moves together. Read before
    the lock: if such a budget is set in between, the daily prices are missing from the
    decision and everything held counts as moving with the order."""
    rows = await (
        await conn.execute(
            "SELECT instrument_id FROM positions WHERE account_id = %s AND quantity <> 0",
            [account_id],
        )
    ).fetchall()
    policy = await policies.latest_policy(conn, account_id)
    set_ = (policy["limits"].get("budgets") if policy else None) or {}
    share = Decimal(set_.get("max_correlated_exposure_pct") or 100)
    return [row["instrument_id"] for row in rows], share < 100


def _checks(verdict: engine.Verdict) -> list[dict[str, Any]]:
    return [
        {"check": c.name, "passed": c.passed, "limit": c.limit, "observed": c.observed}
        for c in verdict.checks
    ]


def _margin(margin: engine.Margin | None) -> dict[str, Any] | None:
    if margin is None:
        return None

    def money(amount: Decimal) -> dict[str, Any]:
        return {"amount": amount, "currency": margin.currency}

    return {
        "required_by_order": money(margin.required_by_order),
        "required_in_total": money(margin.required_in_total),
        "equity": money(margin.equity),
        "left": money(margin.equity - margin.required_in_total),
        "leverage_after": margin.leverage_after,
        "max_leverage": margin.max_leverage,
        "simulated": True,
    }


def _contract_risk(demand: contracts.Demand | None) -> dict[str, Any] | None:
    if demand is None:
        return None

    def money(amount: Decimal | None) -> dict[str, Any] | None:
        return None if amount is None else {"amount": amount, "currency": demand.currency}

    return {
        "largest_loss": money(demand.largest_loss),
        "margin": money(demand.margin),
        "margin_in_total": money(demand.margin_in_total),
        "free_cash": money(demand.free_cash),
        "basis": demand.basis,
        "version": demand.version,
        "simulated": True,
    }


@router.post("/internal/v1/risk/preview", response_model=models.RiskPreview)
async def preview_risk(
    intent: models.OrderIntent, principal: OrderManager, risk: RiskDep
) -> models.RiskPreview:
    """The same checks as a decision, with nothing kept: no reservation, no decision, no
    change to any mark. The transaction is rolled back whatever the outcome."""
    tenant = principal.tenant_id
    if intent.tenant_id != tenant:
        raise ApiError.forbidden("The intent belongs to another tenant.")
    async with risk.db.tenant(tenant) as conn:
        held, compared = await _held_instruments(conn, intent.account_id)
    facts = await _outside_facts(risk, intent, held, compared)
    async with risk.db.tenant(tenant) as conn:
        now = risk.clock()
        book = await lock_account(conn, tenant, intent.account_id, now)
        await _expire_unconfirmed(conn, intent.account_id, now)
        verdict, policy = await _evaluate(conn, intent, book, facts, now, risk.settings)
        await conn.rollback()
    quote = facts[1].get(intent.instrument_id)
    reserve = verdict.estimate
    return models.RiskPreview.model_validate(
        {
            "would_be_accepted": verdict.approved,
            "reason_codes": list(verdict.reason_codes),
            "checks": _checks(verdict),
            "estimated_notional": (
                {"amount": reserve.notional, "currency": reserve.currency} if reserve else None
            ),
            "margin": _margin(verdict.margin),
            "contract": _contract_risk(verdict.contract),
            "policy_version": int(policy["version"]) if policy else 0,
            "quote_stale": quote is None or quote.stale,
            "mode": intent.mode,
            "simulated": True,
        }
    )


@router.post("/internal/v1/risk/reservations", response_model=models.RiskDecision)
async def reserve_risk(
    intent: models.OrderIntent, request: Request, principal: OrderManager, risk: RiskDep
) -> Response:
    """Decide one intent. A rejection is a normal answer; an error means no decision was
    made, and the caller must treat that as a refusal too."""
    tenant = principal.tenant_id
    if intent.tenant_id != tenant:
        raise ApiError.forbidden("The intent belongs to another tenant.")
    key = idempotency.key_of(request)
    async with risk.db.tenant(tenant) as conn:
        earlier = await _stored(conn, intent)
        held_instruments, compared = await _held_instruments(conn, intent.account_id)
    if earlier is not None:
        return Response(models.RiskDecision.model_validate(earlier).model_dump_json(), media_type="application/json")  # fmt: skip
    facts = await _outside_facts(risk, intent, held_instruments, compared)

    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(conn, tenant, key, "reserveRisk", intent)
        if replay is not None:
            return replay.response()
        now = risk.clock()
        book = await lock_account(conn, tenant, intent.account_id, now)
        earlier = await _stored(conn, intent)
        if earlier is not None:
            return await idempotency.complete(conn, tenant, key, 200, earlier)
        await _expire_unconfirmed(conn, intent.account_id, now)

        verdict, policy = await _evaluate(conn, intent, book, facts, now, risk.settings)

        expires_at = min(now + timedelta(seconds=risk.settings.approval_ttl_seconds), intent.expires_at)  # fmt: skip
        reservation: models.RiskReservation | None = None
        if verdict.approved and verdict.reserve is not None:
            held = verdict.reserve
            assert facts[0] is not None, "nothing is approved without the instrument"
            terms = _instrument_facts(facts[0])
            row = await (
                await conn.execute(
                    """
                    INSERT INTO reservations (
                      tenant_id, reservation_id, account_id, instrument_id, intent_id, intent_hash,
                      side, currency, unit_price, multiplier, reserved_quantity, remaining_quantity,
                      reserved_notional, remaining_notional, status, mandate_id,
                      strategy_version_id, bot_id, expires_at, created_at, updated_at,
                      resting_price, venue, legal_subject, asset_class, expiry,
                      underlying_instrument_id, option_type, strike)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'HELD', %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    [
                        tenant,
                        new_id("reservation"),
                        intent.account_id,
                        intent.instrument_id,
                        intent.intent_id,
                        intent.intent_hash,
                        intent.side.value,
                        held.currency,
                        held.unit_price,
                        held.multiplier,
                        held.quantity,
                        held.quantity,
                        held.notional,
                        held.notional,
                        intent.mandate_id,
                        intent.strategy_version_id,
                        intent.bot_id,
                        expires_at,
                        now,
                        now,
                        intent.limit_price,
                        terms.venue,
                        engine.legal_subject(terms.asset_class, terms.prices),
                        terms.asset_class.value,
                        terms.expiry,
                        terms.underlying_instrument_id,
                        terms.option_type,
                        terms.strike,
                    ],
                )
            ).fetchone()
            if row is None:
                raise RuntimeError("the reservation was not stored")
            reservation = reservation_model(row)

        def build(approved: bool, reasons: list[str], checks: list[dict[str, Any]], event_hash: str | None) -> models.RiskDecision:  # fmt: skip
            return models.RiskDecision.model_validate(
                {
                    "risk_decision_id": decision_id,
                    "account_id": intent.account_id,
                    "intent_id": intent.intent_id,
                    "intent_hash": intent.intent_hash,
                    "outcome": "APPROVED" if approved else "REJECTED",
                    "reason_codes": reasons,
                    "checks": checks,
                    "reservation": reservation if approved else None,
                    "policy_version": int(policy["version"]) if policy else 0,
                    "mandate_id": intent.mandate_id,
                    "kill_epoch": kill_epoch,
                    "passport_event_hash": event_hash,
                    "decided_at": now,
                    "expires_at": expires_at if approved else None,
                    "mode": intent.mode,
                    "simulated": True,
                }
            )

        decision_id = new_id("risk_decision")
        kill_epoch = await halts.current_epoch(conn)
        approved, reasons, checks = verdict.approved, [str(c) for c in verdict.reason_codes], _checks(verdict)  # fmt: skip
        # The decision goes into the signed record before anyone may act on it. An approval
        # that cannot be signed is not an approval: its reservation is dropped and the answer
        # is no. A rejection stands either way; it is also kept here and published.
        event_hash = await _record(risk, tenant, intent, build(approved, reasons, checks, None), now)  # fmt: skip
        if approved and event_hash is None:
            if reservation is not None:
                await conn.execute(
                    "DELETE FROM reservations WHERE reservation_id = %s",
                    [reservation.reservation_id],
                )
            approved, reasons = False, ["INCOMPLETE_EVIDENCE"]
            checks = [*checks, {"check": "decision_recorded", "passed": False, "limit": None, "observed": None}]  # fmt: skip
        decision = build(approved, reasons, checks, event_hash)
        await conn.execute(
            """
            INSERT INTO risk_decisions (tenant_id, risk_decision_id, account_id, intent_id,
                                        client_order_id, intent_hash, outcome, decided_at,
                                        decision, intent)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [tenant, decision.risk_decision_id, intent.account_id, intent.intent_id,
             intent.client_order_id, intent.intent_hash, decision.outcome.value, now,
             Jsonb(decision.to_wire()), Jsonb(intent.to_wire())],
        )  # fmt: skip
        sequence = int(book["event_sequence"]) + 1
        await conn.execute(
            "UPDATE account_books SET event_sequence = %s WHERE account_id = %s",
            [sequence, intent.account_id],
        )
        await queue_event(
            conn,
            new_event("risk.decision/v1", decision, producer="risk",
                      correlation_id=intent.decision_id or intent.intent_id,
                      sequence=sequence, tenant_id=tenant, event_time=now),
        )  # fmt: skip
        return await idempotency.complete(conn, tenant, key, 200, decision)


async def _record(
    risk: Risk,
    tenant: str,
    intent: models.OrderIntent,
    decision: models.RiskDecision,
    now: datetime,
) -> str | None:
    """Have the Passport sign the risk decision and the final decision that follows from it.
    Returns the hash of the final event, or None if the record could not be made."""
    if risk.record is None or intent.decision_id is None:
        return None
    approved = decision.outcome.value == "APPROVED"
    payload = decision.to_wire()
    payload.pop("passport_event_hash", None)
    final = {
        "decision_code": "APPROVED" if approved else "REJECTED",
        "reason_codes": [code.value for code in decision.reason_codes],
        "approval_refs": [decision.risk_decision_id],
        "decided_by": "risk",
    }
    try:
        # Both in one request: a decision never has the first without the second, and the
        # account waits for one answer instead of two.
        signed = await risk.record.append(
            tenant, decision_id=intent.decision_id, event_time=now,
            events=[("RISK_DECIDED", payload), ("DECISION_MADE", final)],
            idempotency_key=f"risk-{decision.risk_decision_id}",
        )  # fmt: skip
    except Unavailable:
        return None
    return str(signed[-1]["event_hash"])


# confirm, unknown, release -----------------------------------------------------------------
# Each is a move to a named state, safe to repeat: asking twice changes nothing the second
# time. A refusal still commits what it had to change (an expiry, a release) before it answers.


async def _mandate_ended(
    conn: Connection, row: Mapping[str, Any], now: datetime
) -> models.ReasonCode | None:
    """Why the mandate the order was approved under no longer covers it, or None. One that
    reached its end date still covers an order that only reduces the position."""
    if row["mandate_id"] is None:
        return None
    mandate = await (
        await conn.execute("SELECT * FROM mandates WHERE mandate_id = %s", [row["mandate_id"]])
    ).fetchone()
    if mandate is None:
        return models.ReasonCode.INELIGIBLE
    facts = mandates.mandate_facts(mandate)
    way_out = now >= facts.expires_at and await _only_reduces(conn, row)
    if way_out and row["asset_class"] in ("FUTURE", "OPTION"):
        # As when it was approved: out of what the mandate itself holds.
        own = (
            await mandates.with_contracts(
                conn, facts, row["instrument_id"], now, row["reservation_id"]
            )
        ).contracts
        way_out = own is not None and engine.leaves_own(row["side"], row["remaining_quantity"], own)
    return engine.mandate_ended(facts, now, way_out=way_out)


async def _only_reduces(conn: Connection, row: Mapping[str, Any]) -> bool:
    held, closing = await _way_out(
        conn, row["account_id"], row["instrument_id"], row["side"], row["reservation_id"]
    )
    return engine.only_reduces(row["side"], row["remaining_quantity"], held, closing)


async def _still_permitted(conn: Connection, row: Mapping[str, Any], now: datetime) -> bool:
    """Whether the order may still go, as far as connectors and legal rules decide. One that
    only reduces the position always may."""
    if engine.permitted(await permits.current(conn), row["venue"], row["legal_subject"], now):
        return True
    return await _only_reduces(conn, row)


@router.post(
    "/internal/v1/risk/reservations/{reservation_id}/confirm",
    response_model=models.RiskReservation,
)
async def confirm_risk_reservation(
    reservation_id: str, body: models.ReservationConfirm, principal: OrderManager, risk: RiskDep
) -> models.RiskReservation:
    """The recheck just before an order is sent: still the same intent, still in time, no
    halt since, its mandate not withdrawn, and its mandate, connector and legal rule not ended
    unless it only reduces the position. Only then is the reservation WORKING and the
    order may go."""
    require_id(reservation_id, "reservation", "Reservation")
    tenant, now = principal.tenant_id, risk.clock()
    refusal: ApiError | None = None
    async with risk.db.tenant(tenant) as conn:
        row = await _locked_reservation(conn, tenant, reservation_id, now)
        if row["intent_hash"] != body.intent_hash:
            raise ApiError.conflict("This is not the intent that was approved.")
        if row["status"] == "LOCKED_UNKNOWN":
            # Reconciliation found the order at the venue: it is working after all.
            if not body.evidence_ref:
                raise ApiError.conflict("An unknown order needs reconciliation evidence.")
            row = await _set(conn, reservation_id, status="WORKING", evidence_ref=body.evidence_ref, updated_at=now)  # fmt: skip
        elif row["status"] == "HELD":
            halted = engine.halt_for(
                await halts.active_halts(conn),
                account_id=row["account_id"],
                strategy_version_id=row["strategy_version_id"],
                bot_id=row["bot_id"],
            )
            if row["expires_at"] <= now:
                await _set(conn, reservation_id, status="EXPIRED", remaining_quantity=_ZERO,
                           remaining_notional=_ZERO, updated_at=now)  # fmt: skip
                refusal = ApiError(models.ErrorCode.CONFLICT, 409, "The approval expired",
                                   "Ask for a new risk decision.", reason_codes=["EXPIRED"])  # fmt: skip
            elif halted is not None:
                await _set(conn, reservation_id, status="RELEASED", remaining_quantity=_ZERO,
                           remaining_notional=_ZERO, updated_at=now)  # fmt: skip
                refusal = ApiError.halted()
            elif (ended := await _mandate_ended(conn, row, now)) is not None:
                await _set(conn, reservation_id, status="RELEASED", remaining_quantity=_ZERO,
                           remaining_notional=_ZERO, updated_at=now)  # fmt: skip
                refusal = ApiError(models.ErrorCode.CONFLICT, 409, "The mandate has ended",
                                   "The mandate this order was approved under was withdrawn or has ended.",
                                   reason_codes=[ended.value])  # fmt: skip
            elif not await _still_permitted(conn, row, now):
                await _set(conn, reservation_id, status="RELEASED", remaining_quantity=_ZERO,
                           remaining_notional=_ZERO, updated_at=now)  # fmt: skip
                refusal = ApiError(models.ErrorCode.CONFLICT, 409, "No longer permitted",
                                   "The connector or the legal rule this order depends on was suspended or has ended.",
                                   reason_codes=["INELIGIBLE"])  # fmt: skip
            else:
                row = await _set(conn, reservation_id, status="WORKING", updated_at=now)
        elif row["status"] != "WORKING":
            raise ApiError.conflict("The reservation is no longer held. The order must not be sent.")  # fmt: skip
    if refusal is not None:
        raise refusal
    return reservation_model(row)


@router.post(
    "/internal/v1/risk/reservations/{reservation_id}/unknown",
    response_model=models.RiskReservation,
)
async def mark_risk_reservation_unknown(
    reservation_id: str, body: models.ReservationUnknown, principal: OrderManager, risk: RiskDep
) -> models.RiskReservation:
    """The order may or may not be at the venue. Its exposure stays held, and the account
    takes on no new exposure, until reconciliation settles it."""
    require_id(reservation_id, "reservation", "Reservation")
    tenant, now = principal.tenant_id, risk.clock()
    async with risk.db.tenant(tenant) as conn:
        row = await _locked_reservation(conn, tenant, reservation_id, now)
        if row["status"] in ("HELD", "WORKING"):
            row = await _set(conn, reservation_id, status="LOCKED_UNKNOWN",
                             evidence_ref=body.evidence_ref, updated_at=now)  # fmt: skip
        elif row["status"] != "LOCKED_UNKNOWN":
            raise ApiError.conflict("The reservation is already settled.")
    return reservation_model(row)


async def apply_fill(
    conn: Connection, row: Mapping[str, Any], quantity: Decimal, price: Decimal, now: datetime
) -> None:
    """Move a fill into the position at average cost and book what it realised. ``row``
    names the tenant, account, instrument, side, currency, multiplier and mandate."""
    signed = quantity if row["side"] == "BUY" else -quantity
    position = await (
        await conn.execute(
            "SELECT quantity, average_cost FROM positions "
            "WHERE account_id = %s AND instrument_id = %s FOR UPDATE",
            [row["account_id"], row["instrument_id"]],
        )
    ).fetchone()
    held: Decimal = position["quantity"] if position else _ZERO
    cost: Decimal = position["average_cost"] if position else _ZERO
    after, cost, per_unit = shares.move(held, cost, signed, price)
    realized = per_unit * row["multiplier"]
    await conn.execute(
        """
        INSERT INTO positions (tenant_id, account_id, instrument_id, currency, quantity,
                               average_cost, multiplier, mark_price, realized_pnl, updated_at,
                               venue, asset_class, expiry, underlying_instrument_id,
                               option_type, strike)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, account_id, instrument_id) DO UPDATE
        SET quantity = EXCLUDED.quantity, average_cost = EXCLUDED.average_cost,
            mark_price = EXCLUDED.mark_price, updated_at = EXCLUDED.updated_at,
            realized_pnl = positions.realized_pnl + EXCLUDED.realized_pnl,
            venue = COALESCE(EXCLUDED.venue, positions.venue),
            asset_class = COALESCE(EXCLUDED.asset_class, positions.asset_class),
            expiry = COALESCE(EXCLUDED.expiry, positions.expiry),
            underlying_instrument_id = COALESCE(EXCLUDED.underlying_instrument_id,
                                                positions.underlying_instrument_id),
            option_type = COALESCE(EXCLUDED.option_type, positions.option_type),
            strike = COALESCE(EXCLUDED.strike, positions.strike)
        """,
        [row["tenant_id"], row["account_id"], row["instrument_id"], row["currency"],
         after, cost, row["multiplier"], price, realized, now,
         row.get("venue"), row.get("asset_class"), row.get("expiry"),
         row.get("underlying_instrument_id"), row.get("option_type"), row.get("strike")],
    )  # fmt: skip
    if row.get("strategy_version_id") is not None:
        # What the strategy itself holds, for its budget (V3-11.04).
        await conn.execute(
            """
            INSERT INTO strategy_positions (tenant_id, account_id, strategy_version_id,
                                            instrument_id, quantity, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, account_id, strategy_version_id, instrument_id) DO UPDATE
            SET quantity = strategy_positions.quantity + EXCLUDED.quantity,
                updated_at = EXCLUDED.updated_at
            """,
            [row["tenant_id"], row["account_id"], row["strategy_version_id"],
             row["instrument_id"], signed, now],
        )  # fmt: skip
    closes = held != 0 and (held > 0) != (signed > 0)
    if closes and row.get("reservation_id") is not None:
        # One order is one trade, in however many parts it filled. Trades imported from
        # elsewhere are history: they say nothing about how trading here goes now.
        await conn.execute(
            """
            INSERT INTO closing_trades (tenant_id, reservation_id, account_id, realized, closed_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (reservation_id) DO UPDATE
               SET realized = closing_trades.realized + EXCLUDED.realized,
                   closed_at = EXCLUDED.closed_at
            """,
            [row["tenant_id"], row["reservation_id"], row["account_id"], realized, now],
        )
    if row["mandate_id"] is not None and row.get("asset_class") in ("FUTURE", "OPTION"):
        realized = await mandates.book_contract(conn, row, signed, price, now)
    if realized != 0 and row["mandate_id"] is not None:
        await conn.execute(
            "UPDATE mandates SET realized_pnl = realized_pnl + %s WHERE mandate_id = %s",
            [realized, row["mandate_id"]],
        )


@router.post(
    "/internal/v1/risk/reservations/{reservation_id}/release",
    response_model=models.RiskReservation,
)
async def release_risk_reservation(
    reservation_id: str, body: models.ReservationRelease, principal: OrderManager, risk: RiskDep
) -> models.RiskReservation:
    require_id(reservation_id, "reservation", "Reservation")
    tenant, now = principal.tenant_id, risk.clock()
    reason = body.reason.value
    is_fill = reason in ("FILLED", "PARTIALLY_FILLED")
    if is_fill and not (
        body.fill_quantity is not None and body.fill_quantity > 0
        and body.fill_price is not None and body.fill_price > 0
        and body.venue_execution_id
    ):  # fmt: skip
        raise ApiError.validation("A fill needs fill_quantity, fill_price and venue_execution_id.")
    async with risk.db.tenant(tenant) as conn:
        row = await _locked_reservation(conn, tenant, reservation_id, now)
        live = row["status"] in _LIVE
        if not is_fill:
            if not live:
                return reservation_model(row)  # already settled: nothing left to release
            if row["status"] == "LOCKED_UNKNOWN" and not body.evidence_ref:
                raise ApiError.conflict("An unknown order is released only with reconciliation evidence.")  # fmt: skip
            _cross_check(body, row["remaining_notional"], row["currency"])
            row = await _set(conn, reservation_id, status=_TERMINAL[reason],
                             remaining_quantity=_ZERO, remaining_notional=_ZERO,
                             evidence_ref=body.evidence_ref or row["evidence_ref"], updated_at=now)  # fmt: skip
            return reservation_model(row)

        quantity, price = body.fill_quantity or _ZERO, body.fill_price or _ZERO
        fresh = await (
            await conn.execute(
                """
                INSERT INTO reservation_fills (tenant_id, reservation_id, venue_execution_id,
                                               quantity, price, applied_at)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1
                """,
                [tenant, reservation_id, body.venue_execution_id, quantity, price, now],
            )
        ).fetchone()
        if fresh is None:
            return reservation_model(row)  # this fill was applied before
        # A fill is a fact, whatever state the reservation is in: a late fill after a cancel
        # or an expiry still moves the position.
        await apply_fill(conn, row, quantity, price, now)
        await shares.restate(conn, row["account_id"], now)
        if not live:
            log.warning("fill for a settled reservation", extra={"fields": {"reservation_id": reservation_id}})  # fmt: skip
            return reservation_model(row)
        if quantity > row["remaining_quantity"]:
            log.error("fill larger than the reservation", extra={"fields": {"reservation_id": reservation_id}})  # fmt: skip
        remaining = max(row["remaining_quantity"] - quantity, _ZERO)
        if reason == "FILLED" or remaining == 0:
            status, remaining, left = "CONSUMED", _ZERO, _ZERO
        else:
            # The venue has the order, so it is no longer unknown.
            status = "WORKING"
            left = (
                Money.of(row["unit_price"], row["currency"])
                .times(remaining).times(row["multiplier"]).round(Rounding.UP).amount
            )  # fmt: skip
        _cross_check(body, row["remaining_notional"] - left, row["currency"])
        row = await _set(conn, reservation_id, status=status, remaining_quantity=remaining,
                         remaining_notional=left,
                         evidence_ref=body.evidence_ref or row["evidence_ref"], updated_at=now)  # fmt: skip
    return reservation_model(row)


def _cross_check(body: models.ReservationRelease, released: Decimal, currency: str) -> None:
    """If the order manager says how much it expects to release, it must agree with risk."""
    expected = body.release_notional
    if expected is None:
        return
    if expected.currency != currency or expected.amount != released:
        raise ApiError.conflict(
            f"Risk would release {format(released, 'f')} {currency}, not "
            f"{format(expected.amount, 'f')} {expected.currency}. Nothing was changed."
        )


# Oversight -------------------------------------------------------------------------------


@router.get("/v1/risk/events", response_model=models.RiskDecisionPage)
async def list_risk_events(
    principal: CurrentPrincipal,
    risk: RiskDep,
    account_id: Annotated[str | None, Query(max_length=64)] = None,
    outcome: models.RiskOutcome | None = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.RiskDecisionPage:
    """Risk decisions, newest first. An overseer sees the workspace; anyone else sees the
    accounts assigned to them."""
    if account_id is not None:
        require_id(account_id, "account", "Account")
    params = {
        "account": account_id,
        "outcome": outcome.value if outcome else None,
        "all": principal.has_any_role(OVERSEERS),
        "mine": sorted(principal.account_ids),
        "before": decode_cursor(cursor),
        "limit": limit + 1,
    }
    async with risk.db.tenant(principal.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT risk_decision_id, decision FROM risk_decisions
                WHERE (%(account)s::text IS NULL OR account_id = %(account)s)
                  AND (%(outcome)s::text IS NULL OR outcome = %(outcome)s)
                  AND (%(all)s OR account_id = ANY(%(mine)s))
                  AND (%(before)s::text IS NULL OR risk_decision_id < %(before)s)
                ORDER BY risk_decision_id DESC LIMIT %(limit)s
                """,
                params,
            )
        ).fetchall()
    page = rows[:limit]
    return models.RiskDecisionPage(
        items=[models.RiskDecision.model_validate(row["decision"]) for row in page],
        next_cursor=encode_cursor(page[-1]["risk_decision_id"]) if len(rows) > limit else None,
    )
