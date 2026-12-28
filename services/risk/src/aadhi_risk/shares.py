"""Positions across a split or bonus issue (V3-01.12).

A two-for-one split doubles the shares held overnight. The ledger converts the account's
holding; if risk kept counting the old number, a position valued at today's price would look
half its size and the limits would be checked on too little. So risk converts too, by the
ledger's own rules, and the two hold the same number of shares:

- An action takes effect at the start of its ex-date (UTC): after the last trade before the
  ex-date and before the first trade on it. Nothing is converted before that.
- The shares held then become ``held x numerator / denominator``, rounded down to a whole
  share, long or short. A bonus issue is the same arithmetic as a split. The cost of the
  position stays what it was, so the cost of one share changes with the number.
- A dividend changes no share count and is not kept.
- An action that is removed no longer applies, and one recorded again with other terms
  applies with the new terms. A recording that arrives after its own removal changes nothing.

Rounding down happens at the action, on what was held then, so the result depends on which
trades came before it. A running total cannot give that once a trade is delivered late or an
action is removed. For an instrument that has such an action, the position is therefore
worked out again from its trades and fills in the order they happened: ``replay``. Positions
in every other instrument are untouched by this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.money import Rounding, divide
from pydantic import ValidationError

__all__ = [
    "OWNER", "RECORDED", "REMOVED", "TOPICS", "Change", "Movement", "keep", "move", "parse",
    "replay", "restate", "scaled",
]  # fmt: skip

RECORDED: Final = "market.corporate_action.recorded/v1"
REMOVED: Final = "market.corporate_action.removed/v1"
TOPICS: Final = (RECORDED, REMOVED)
OWNER: Final = "data"
COST_PLACES: Final = 12
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Movement:
    """A trade or a fill: ``quantity`` is signed, bought above zero and sold below."""

    at: datetime
    quantity: Decimal
    price: Decimal


@dataclass(frozen=True, slots=True)
class Change:
    """A split or bonus issue: shares held become shares x numerator / denominator."""

    effective_at: datetime
    numerator: Decimal
    denominator: Decimal


def move(
    held: Decimal, cost: Decimal, signed: Decimal, price: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """Put one trade into a position kept at average cost. Returns the quantity and the
    average cost afterwards, and what the trade realised per unit of the multiplier."""
    quantity = abs(signed)
    realized = _ZERO
    if held == 0 or (held > 0) == (signed > 0):
        total = abs(held) + quantity
        cost = divide(abs(held) * cost + quantity * price, total, COST_PLACES, Rounding.HALF_EVEN)
    else:
        closing = min(quantity, abs(held))
        realized = closing * (price - cost) * (1 if held > 0 else -1)
        if quantity > abs(held):
            cost = price  # the rest opens a position the other way
        elif quantity == abs(held):
            cost = _ZERO
    return held + signed, cost, realized


def scaled(held: Decimal, change: Change) -> Decimal:
    """The whole shares held after the action, long or short. The fraction is dropped."""
    whole = (abs(held) * change.numerator) // change.denominator
    return whole if held > 0 else -whole


def replay(movements: Iterable[Movement], changes: Iterable[Change]) -> tuple[Decimal, Decimal]:
    """The quantity and average cost after every movement, with each action applied before
    the movements at or after the moment it takes effect. Pass only actions in effect."""
    pending = sorted(changes, key=lambda c: c.effective_at)
    held = cost = _ZERO

    def act(until: datetime | None) -> None:
        nonlocal held, cost
        while pending and (until is None or pending[0].effective_at <= until):
            change = pending.pop(0)
            after = scaled(held, change)
            if after != held:
                # The position cost what it cost; only the number of shares it is spread over changed.
                cost = _ZERO if after == 0 else divide(abs(held) * cost, abs(after), COST_PLACES, Rounding.HALF_EVEN)  # fmt: skip
                held = after

    for movement in sorted(movements, key=lambda m: m.at):
        act(movement.at)
        held, cost, _ = move(held, cost, movement.quantity, movement.price)
    act(None)
    return held, cost


def parse(envelope: models.EventEnvelope) -> tuple[str, bool, models.CorporateAction]:
    try:
        action = models.CorporateAction.model_validate(envelope.payload)
    except ValidationError:
        raise ApiError.validation("An event does not carry a corporate action.") from None
    if action.factor_numerator < 1 or action.factor_denominator < 1:
        raise ApiError.validation("A corporate action's factor must be positive.")
    return envelope.event_id, envelope.event_type == REMOVED, action


async def keep(
    conn: Connection,
    tenant: str,
    items: Sequence[tuple[str, bool, models.CorporateAction]],
    now: datetime,
) -> tuple[int, int, set[str]]:
    """Keep each action or mark it removed. Returns how many deliveries were new, how many
    were known, and the instruments whose positions may change."""
    applied = duplicates = 0
    changed: set[str] = set()
    for event_id, removal, action in items:
        fresh = await (
            await conn.execute(
                "INSERT INTO share_change_events (tenant_id, event_id, received_at) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1",
                [tenant, event_id, now],
            )
        ).fetchone()
        if fresh is None:
            duplicates += 1
            continue
        applied += 1
        known = await (
            await conn.execute(
                "SELECT removed FROM share_changes WHERE corporate_action_id = %s",
                [action.corporate_action_id],
            )
        ).fetchone()
        if known is None and action.factor_numerator == action.factor_denominator and not removal:
            continue  # a dividend, or a factor of one: no share count changes
        if not removal and known is not None and known["removed"]:
            continue  # recorded after its own removal
        await conn.execute(
            """
            INSERT INTO share_changes (tenant_id, corporate_action_id, instrument_id,
                effective_at, numerator, denominator, removed, received_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, corporate_action_id) DO UPDATE
               SET instrument_id = EXCLUDED.instrument_id, effective_at = EXCLUDED.effective_at,
                   numerator = EXCLUDED.numerator, denominator = EXCLUDED.denominator,
                   removed = EXCLUDED.removed, updated_at = EXCLUDED.updated_at
            """,
            [
                tenant, action.corporate_action_id, action.instrument_id,
                datetime.combine(action.ex_date, time.min, UTC), action.factor_numerator,
                action.factor_denominator, removal, now, now,
            ],
        )  # fmt: skip
        changed.add(action.instrument_id)
    return applied, duplicates, changed


async def restate(conn: Connection, account_id: str, now: datetime) -> int:
    """Work out again the account's positions in instruments that have an action whose
    ex-date has been reached, removed or not. The caller holds the account's lock. Returns
    how many positions changed."""
    rows = await (
        await conn.execute(
            """
            SELECT p.instrument_id, p.quantity, p.average_cost, p.mark_price
              FROM positions p
             WHERE p.account_id = %s
               AND EXISTS (SELECT 1 FROM share_changes s
                            WHERE s.instrument_id = p.instrument_id AND s.effective_at <= %s)
             ORDER BY p.instrument_id
             FOR UPDATE OF p
            """,
            [account_id, now],
        )
    ).fetchall()
    moved = 0
    for row in rows:
        instrument_id = row["instrument_id"]
        changes = await (
            await conn.execute(
                "SELECT effective_at, numerator, denominator FROM share_changes "
                "WHERE instrument_id = %s AND effective_at <= %s AND NOT removed",
                [instrument_id, now],
            )
        ).fetchall()
        history = await (
            await conn.execute(
                """
                SELECT executed_at AS at, side, quantity, price, trade_id AS id
                  FROM external_trades
                 WHERE account_id = %(a)s AND instrument_id = %(i)s AND status = 'COUNTED'
                UNION ALL
                SELECT f.applied_at, r.side, f.quantity, f.price, f.venue_execution_id
                  FROM reservation_fills f JOIN reservations r USING (reservation_id)
                 WHERE r.account_id = %(a)s AND r.instrument_id = %(i)s
                 ORDER BY at, id
                """,
                {"a": account_id, "i": instrument_id},
            )
        ).fetchall()
        quantity, cost = replay(
            (Movement(h["at"], h["quantity"] if h["side"] == "BUY" else -h["quantity"], h["price"]) for h in history),
            (Change(c["effective_at"], c["numerator"], c["denominator"]) for c in changes),
        )  # fmt: skip
        before: Decimal = row["quantity"]
        if quantity == before and cost == row["average_cost"]:
            continue
        mark: Decimal = row["mark_price"]
        if quantity != before and quantity != 0 and before != 0:
            # The last price seen was for the old shares: one new share is worth the same part less.
            mark = divide(mark * abs(before), abs(quantity), COST_PLACES, Rounding.HALF_EVEN)
        await conn.execute(
            "UPDATE positions SET quantity = %s, average_cost = %s, mark_price = %s, updated_at = %s "
            "WHERE account_id = %s AND instrument_id = %s",
            [quantity, cost, mark, now, account_id, instrument_id],
        )
        if quantity != before:
            # A strategy's part of the position is in the same shares as the position.
            await conn.execute(
                "UPDATE strategy_positions SET quantity = CASE WHEN %s = 0 THEN 0 "
                "ELSE quantity * %s / %s END, updated_at = %s "
                "WHERE account_id = %s AND instrument_id = %s",
                [before, quantity, before if before != 0 else 1, now, account_id, instrument_id],
            )
        moved += 1
    return moved
