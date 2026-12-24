"""Comparing a finished order with the books, and telling the Decision Passport (V3-27.05).

When an order that came from a recorded decision reaches a final state, the ledger makes
three comparisons, each from figures that were arrived at separately:

- **FILL**: the quantity the order manager says was filled, against the fills the ledger
  has booked for that order.
- **POSITION**: the position the ledger holds in the instrument, against the plain sum of
  the instrument's trades (with any split or bonus applied to the running total).
- **CASH**: the cash the ledger posted for the order's fills, against their value and fees
  worked out again from the fills.

All three agree: ``RECONCILED``. Any differs: ``EXCEPTION``, with what was expected and what
was found. Nothing is adjusted to make them agree. A final order whose fills have not all
arrived is left alone for a short while, because the order's state and its fills travel
separately; after that a missing fill is an exception too. An exception is compared again
with every later delivery for the account, and a new finding is recorded when it changes.

The finding is stored, published as ``reconcile.outcome/v1`` through the outbox, and
written to the decision's Passport as a ``RECONCILED`` event by ``PassportDelivery``, which
runs inside the outbox relay: it is retried until the Passport has it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import httpx
from aadhi_contracts import models, topics
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import to_wire
from aadhi_sdk.outbox import HttpDelivery

from aadhi_ledger import book
from aadhi_ledger.store import OrderRecord, TradeRecord

__all__ = [
    "FINAL_STATES",
    "GRACE",
    "Evidence",
    "PassportDelivery",
    "compare",
    "digest",
    "expected_cash",
    "expected_margined_cash",
    "expected_position",
    "finding",
]

log = logging.getLogger("aadhi.ledger.reconcile")

FINAL_STATES: Final = frozenset({"FILLED", "CANCELED", "REJECTED", "EXPIRED", "RISK_REJECTED"})
"""States after which an order takes no more fills. UNKNOWN is not one of them: an order
whose outcome is not known is never called reconciled."""

GRACE: Final = timedelta(minutes=2)
"""How long a final order may wait for fills the order manager has counted."""

FUNDING_ACCOUNTS: Final = ("cash:", "broker:")
_ZERO: Final = Decimal(0)
_OUTCOME_TOPIC: Final = topics.RECONCILE_OUTCOME_V1.name


@dataclass(frozen=True, slots=True)
class Evidence:
    """Everything one comparison reads, gathered from the store in one transaction."""

    order: OrderRecord
    fills: Sequence[TradeRecord]
    """Trades booked with this order's ID."""
    unbooked: int
    """Fills received for this order that could not be booked (a reconciliation case is open)."""
    expected_position: Decimal
    """The instrument's trades in force, added up (see ``expected_position``)."""
    traded: bool
    """Whether the account has any trade in force in the instrument."""
    position: Decimal | None
    """Quantity of the position record; None when the ledger has none for the instrument."""
    cash_posted: Decimal | None
    """Net cash posted for ``fills`` (money in is positive); None when a fill has no posting."""
    cash_expected: Decimal | None = None
    """Set for a future (``expected_margined_cash``): what every trade and settlement of the
    instrument should have moved in all. ``cash_posted`` is then the instrument's total."""


def expected_position(trades: Sequence[book.Trade], actions: Sequence[book.Action]) -> Decimal:
    """What the account should hold: its trades in order, added up, with each split or bonus
    applied to the running total. Worked out without the lots the booking keeps."""
    pending = sorted(actions, key=lambda a: (a.effective_at, a.action_id))
    total = _ZERO

    def act(until: datetime | None) -> None:
        nonlocal total
        while pending and (until is None or pending[0].effective_at <= until):
            action = pending.pop(0)
            if action.type is book.ActionType.SETTLEMENT:
                total = _ZERO  # the contract ended: whatever was open was closed
            elif action.type in (book.ActionType.SPLIT, book.ActionType.BONUS) and total != 0:
                whole, _ = book.scaled(abs(total), action)
                total = whole if total > 0 else -whole

    for trade in sorted(trades, key=lambda t: t.sort_key):
        act(trade.executed_at)
        total += trade.quantity if trade.side is book.Side.BUY else -trade.quantity
    act(None)
    return total


def expected_cash(fills: Sequence[TradeRecord]) -> Decimal:
    """What the fills should have moved: value out for a buy, in for a sell, fees out."""
    total = _ZERO
    for fill in fills:
        value = fill.quantity * fill.price * fill.multiplier
        total += value if fill.side is models.Side.SELL else -value
        total -= sum((amount for _, amount in fill.fees), _ZERO)
    return total


def expected_margined_cash(
    trades: Sequence[TradeRecord], carried: Decimal, settlement_charges: Decimal = _ZERO
) -> Decimal:
    """What every trade of a future in force should have moved, in all.

    A future's value is never paid; only differences in its price are. So over the whole
    instrument the cash moved is the value sold less the value bought, plus what the open
    position is carried at (``carried``: positive for a bought position, negative for a
    sold one, zero once the contract is closed or settled), less the fees. The daily
    settlements, the closing differences and the final settlement together must come to
    exactly this, whichever days were settled and in whatever order trades arrived."""
    return expected_cash(trades) + carried - settlement_charges


def _check(name: str, expected: Decimal, found: Decimal | None, detail: str) -> dict[str, Any]:
    agrees = found is not None and found == expected
    return {
        "name": name,
        "agrees": agrees,
        # Without trailing zeros, so that equal figures read the same.
        "expected": to_wire(expected.normalize()),
        "found": None if found is None else to_wire(found.normalize()),
        "detail": None if agrees else detail,
    }


def compare(
    evidence: Evidence, now: datetime, *, grace: timedelta = GRACE
) -> list[dict[str, Any]] | None:
    """The three checks, or None while the order may still be waiting for its fills."""
    order = evidence.order
    mine = [
        f for f in evidence.fills if f.instrument_id == order.instrument_id and f.side is order.side
    ]
    strays = len(evidence.fills) - len(mine)
    booked = sum((f.quantity for f in evidence.fills), _ZERO)
    reported = order.filled_quantity

    if (
        booked < reported
        and not strays
        and not evidence.unbooked
        and order.final_since is not None
        and now - order.final_since < grace
    ):
        return None

    if strays:
        fill_detail = f"{strays} fill(s) booked for this order are in another instrument or on the other side."  # fmt: skip
    elif evidence.unbooked:
        fill_detail = f"{evidence.unbooked} fill(s) received for this order could not be booked; a reconciliation case is open."  # fmt: skip
    elif booked < reported:
        fill_detail = "The order reports more filled than the fills the ledger has received."
    else:
        fill_detail = "The ledger has booked more for this order than the order reports filled."
    fill = _check("FILL", reported, booked, fill_detail)
    if strays or evidence.unbooked:
        fill["agrees"], fill["detail"] = False, fill_detail

    held = evidence.expected_position
    found_position = evidence.position
    if found_position is None and not evidence.traded:
        found_position = _ZERO  # nothing traded, nothing held
    position = _check(
        "POSITION", held, found_position,
        "The position held is not the sum of the instrument's trades."
        if found_position is not None
        else "The ledger has trades in the instrument but no position.",
    )  # fmt: skip
    if evidence.cash_expected is not None:
        cash = _check(
            "CASH", evidence.cash_expected, evidence.cash_posted,
            "The cash posted for this future is not the differences in its price and its fees.",
        )  # fmt: skip
    else:
        cash = _check(
            "CASH", expected_cash(evidence.fills), evidence.cash_posted,
            "The cash posted for the order's fills is not their value and fees."
            if evidence.cash_posted is not None
            else "A fill of this order has no posting.",
        )  # fmt: skip
    return [fill, position, cash]


def digest(checks: Sequence[dict[str, Any]], state: str) -> str:
    """Identifies a finding, so that the same finding is not recorded twice."""
    return sha256_hex({"checks": list(checks), "order_state": state})


def finding(
    order: OrderRecord, checks: Sequence[dict[str, Any]], now: datetime
) -> models.OrderReconciliation:
    assert order.decision_id is not None
    return models.OrderReconciliation.model_validate(
        {
            "reconciliation_id": new_id("reconciliation"),
            "account_id": order.account_id,
            "order_id": order.order_id,
            "decision_id": order.decision_id,
            "instrument_id": order.instrument_id,
            "status": "RECONCILED" if all(c["agrees"] for c in checks) else "EXCEPTION",
            "order_state": order.state,
            "checks": list(checks),
            "reconciled_at": now,
            "simulated": order.simulated,
        }
    )


class PassportDelivery:
    """The relay's publisher for the ledger: records each ``reconcile.outcome/v1`` on its
    decision's Passport, then hands the event to the usual subscribers, if there are any.

    An answer that will never change (the decision does not exist, was not approved, or the
    event is refused as invalid) is logged as an error and the event is let go, because
    holding it would hold every later finding for the account. Anything else, such as the
    Passport being down, raises, and the relay tries again.
    """

    def __init__(
        self,
        routed: HttpDelivery | None,
        token_for_tenant: Callable[[str], Awaitable[str]],
        passport: httpx.AsyncClient | None,
    ) -> None:
        self._routed = routed
        self._token_for_tenant = token_for_tenant
        self._passport = passport

    @property
    def topics(self) -> list[str]:
        routed = set(self._routed.topics) if self._routed is not None else set()
        if self._passport is not None:
            routed.add(_OUTCOME_TOPIC)
        return sorted(routed)

    async def publish(
        self, *, topic: str, key: str, value: bytes, event_id: str, tenant_id: str | None
    ) -> None:
        if topic == _OUTCOME_TOPIC and self._passport is not None:
            if not tenant_id:
                raise ValueError("a reconciliation without a tenant cannot be recorded")
            await self._record(json.loads(value)["payload"], tenant_id)
        if self._routed is not None and topic in self._routed.topics:
            await self._routed.publish(
                topic=topic, key=key, value=value, event_id=event_id, tenant_id=tenant_id
            )

    async def _record(self, outcome: dict[str, Any], tenant_id: str) -> None:
        assert self._passport is not None
        reference = str(outcome["reconciliation_id"])
        token = await self._token_for_tenant(tenant_id)
        response = await self._passport.post(
            "/internal/v1/passport/events",
            json={
                "decision_id": outcome["decision_id"],
                "event_type": "RECONCILED",
                "event_time": outcome["reconciled_at"],
                # A reference only: the figures stay in the ledger.
                "payload": {"status": outcome["status"], "outcome_ref": reference},
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": f"reconciled-{reference}",
            },
        )
        if 200 <= response.status_code < 300:
            return
        if response.status_code in (404, 409, 422):
            log.error(
                "the Passport refused a reconciliation result; it is kept in the ledger only",
                extra={"fields": {"reconciliation_id": reference, "status": response.status_code}},
            )
            return
        raise RuntimeError(f"the Passport answered {response.status_code} for {reference}")

    async def close(self) -> None:
        for client in (self._passport, self._routed):
            if client is not None:
                await (client.aclose() if isinstance(client, httpx.AsyncClient) else client.close())
