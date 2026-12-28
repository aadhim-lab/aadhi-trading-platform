"""Budgets for parts of an account's exposure (V3-11.04).

The account's whole exposure has one limit, ``max_gross_exposure``. A budget says how much of
that limit one part may take: one venue, one kind of market, one currency, one strategy, or
the positions that move together with the instrument of the order. A budget is a share of
the gross limit in percent, so it can never be looser than the limit itself.

Everything here is arithmetic on facts that are handed in; nothing is read from anywhere.
It fails closed in one way throughout: what is not known counts against the order. A
position whose venue is unknown counts in every venue. An instrument whose movement cannot
be compared counts as moving with the order's instrument, in the direction that makes the
group larger. An order of a strategy whose own positions are not known is held against
everything the account has.

Getting out is never held back: an order that fits within the position, with what is already
on its way out, passes every budget. An order that turns the position round does not only get
out, whatever its size: it is held to the strategy's and the group's budget like a new one.

Pending orders count as in the gross limit: each instrument at the worst case of its
position with every pending buy, or with every pending sale, filled.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from itertools import pairwise
from typing import Final, Protocol

from aadhi_contracts import models

__all__ = [
    "MIN_RETURNS",
    "THRESHOLD",
    "Budgets",
    "Exposure",
    "Facts",
    "Member",
    "check",
    "moves_with",
    "worst_case",
]

_ZERO: Final = Decimal(0)
_HUNDRED: Final = Decimal(100)
THRESHOLD: Final = Decimal("0.7")
"""Two instruments move together when the correlation of their daily returns is at least
this, and against each other when it is at most its negative."""
MIN_RETURNS: Final = 15
"""Daily returns on the same days that two instruments must share to be compared."""
_UNKNOWN: Final = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class Exposure:
    """One instrument of the account, in the account's currency."""

    position: Decimal = _ZERO  # signed: long above zero, short below
    pending_buys: Decimal = _ZERO
    pending_sells: Decimal = _ZERO


def worst_case(exposure: Exposure) -> Decimal:
    return max(
        abs(exposure.position + exposure.pending_buys),
        abs(exposure.position - exposure.pending_sells),
    )


@dataclass(frozen=True, slots=True)
class Budgets:
    """Shares of the gross exposure limit, in percent. 100 is the gross limit itself."""

    venue_pct: Decimal = _HUNDRED
    asset_class_pct: Decimal = _HUNDRED
    currency_pct: Decimal = _HUNDRED
    strategy_pct: Decimal = _HUNDRED
    correlated_pct: Decimal = _HUNDRED
    venues: Mapping[str, Decimal] = field(default_factory=dict)
    """A venue's own share, where it differs from ``venue_pct``."""
    strategies: Mapping[str, Decimal] = field(default_factory=dict)
    """A strategy version's own share, where it differs from ``strategy_pct``."""


@dataclass(frozen=True, slots=True)
class Member:
    """Where one instrument of the account belongs. None is "not known"."""

    venue: str | None = None
    asset_class: str | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class Facts:
    """What is known about the other instruments of the account."""

    members: Mapping[str, Member] = field(default_factory=dict)
    """Per instrument with a position or a pending order. One that is missing is unknown."""
    together: Mapping[str, int | None] = field(default_factory=dict)
    """Per other instrument: 1 when it moves with the order's instrument, -1 when it moves
    against it, 0 when neither, None when that cannot be told. Missing is None."""
    strategy: Mapping[str, Exposure] | None = None
    """What the order's own strategy holds and has pending, per instrument, before the
    order. None when that is not known."""
    strategy_reduces: bool = False
    """Whether the order is no larger than what its own strategy holds the other way."""


class _Day(Protocol):
    @property
    def close(self) -> Decimal: ...
    @property
    def on(self) -> date | None: ...


def moves_with(first: Sequence[_Day] | None, second: Sequence[_Day] | None) -> int | None:
    """Whether two instruments move together, judged on the daily returns of the days both
    traded. 1: together. -1: against each other. 0: neither. None: it cannot be told, for
    want of history, of dates or of any movement at all.

    Exact arithmetic: the correlation is never taken as a root. Its square is compared with
    the square of the threshold, and the sign of the covariance says which way."""
    if not first or not second:
        return None
    a = {day.on: day.close for day in first if day.on is not None and day.close > 0}
    b = {day.on: day.close for day in second if day.on is not None and day.close > 0}
    shared = sorted(a.keys() & b.keys())
    if len(shared) < MIN_RETURNS + 1:
        return None
    with localcontext() as context:
        context.prec = 50
        pairs = [
            (a[today] / a[before] - 1, b[today] / b[before] - 1)
            for before, today in pairwise(shared)
        ]
        count = Decimal(len(pairs))
        mean_a = sum((x for x, _ in pairs), _ZERO) / count
        mean_b = sum((y for _, y in pairs), _ZERO) / count
        covariance = sum(((x - mean_a) * (y - mean_b) for x, y in pairs), _ZERO)
        spread_a = sum(((x - mean_a) ** 2 for x, _ in pairs), _ZERO)
        spread_b = sum(((y - mean_b) ** 2 for _, y in pairs), _ZERO)
        if spread_a == 0 or spread_b == 0:
            return None  # one of them did not move: nothing to compare
        if covariance * covariance < THRESHOLD * THRESHOLD * spread_a * spread_b:
            return 0
        return 1 if covariance > 0 else -1


def _share(limit: Decimal, pct: Decimal) -> Decimal:
    return limit * min(pct, _HUNDRED) / _HUNDRED


def _part(
    exposures: Mapping[str, Exposure], members: Mapping[str, Member], attribute: str, key: str | None
) -> Decimal:  # fmt: skip
    """Worst-case exposure of the instruments that belong to ``key``, or may belong to it."""
    total = _ZERO
    for instrument_id, exposure in exposures.items():
        value = getattr(members.get(instrument_id, Member()), attribute)
        if key is None or value is None or value == key:
            total += worst_case(exposure)
    return total


def _together(
    exposures: Mapping[str, Exposure], instrument_id: str, together: Mapping[str, int | None]
) -> Decimal:
    """The largest net exposure the order's instrument and everything that moves with it,
    or against it, can come to."""
    own = exposures.get(instrument_id, Exposure())
    high = own.position + own.pending_buys
    low = own.position - own.pending_sells
    for other, exposure in exposures.items():
        if other == instrument_id:
            continue
        long = exposure.position + exposure.pending_buys
        short = exposure.position - exposure.pending_sells
        way = together.get(other)
        if way is None:
            size = max(abs(long), abs(short))
            high, low = high + size, low - size
        elif way > 0:
            high, low = high + long, low + short
        elif way < 0:
            high, low = high - short, low - long
    return max(abs(high), abs(low))


Add = Callable[..., bool]


def check(
    add: Add,
    *,
    budgets: Budgets,
    gross_limit: Decimal,
    instrument_id: str,
    member: Member,
    strategy_id: str | None,
    before: Mapping[str, Exposure],
    after: Exposure,
    adds_exposure: bool,
    only_reduces: bool,
    facts: Facts | None,
) -> None:
    """Record one check for each budget that is set, through ``add`` (the engine's own
    recorder). ``before`` is every instrument of the account before the order, ``after`` the
    order's instrument with the order pending. ``only_reduces`` says that the order, with what
    is open on its side, fits within the position: it passes every one of them. A venue, a kind
    of market and a currency count sizes, which an order that adds none cannot raise. A strategy
    and a group are nets of their own: such an order can still raise those, by turning the
    account's position round, so it is judged on their own figures. A share of 100 is the gross
    limit itself, which has its own check, so it is not recorded a second time."""
    known = facts if facts is not None else Facts()
    reason = models.ReasonCode.RISK_LIMIT
    exposures = {**before, instrument_id: after}
    members = {**known.members, instrument_id: member}

    for name, attribute, key, pct in (
        ("venue_budget", "venue", member.venue,
         budgets.venues.get(member.venue or _UNKNOWN, budgets.venue_pct)),
        ("asset_class_budget", "asset_class", member.asset_class, budgets.asset_class_pct),
        ("currency_budget", "currency", member.currency, budgets.currency_pct),
    ):  # fmt: skip
        if pct >= _HUNDRED:
            continue
        limit = _share(gross_limit, pct)
        total = _part(exposures, members, attribute, key)
        add(name, not adds_exposure or total <= limit, reason,
            limit=limit, observed=f"{key or _UNKNOWN} {total}")  # fmt: skip

    strategy_pct = budgets.strategies.get(strategy_id or "", budgets.strategy_pct)
    if strategy_id is not None and strategy_pct < _HUNDRED:
        limit = _share(gross_limit, strategy_pct)
        if known.strategy is None:
            # Its own positions are not known: hold it against everything the account has.
            total = sum((worst_case(e) for e in exposures.values()), _ZERO)
            closes = False
        else:
            own_before = known.strategy.get(instrument_id, Exposure())
            order = Exposure(
                position=own_before.position,
                pending_buys=own_before.pending_buys + (after.pending_buys - before.get(instrument_id, Exposure()).pending_buys),
                pending_sells=own_before.pending_sells + (after.pending_sells - before.get(instrument_id, Exposure()).pending_sells),
            )  # fmt: skip
            own = {**known.strategy, instrument_id: order}
            total = sum((worst_case(e) for e in own.values()), _ZERO)
            # Over its share already, a strategy may still close what it holds itself.
            closes = known.strategy_reduces and total <= sum(
                (worst_case(e) for e in known.strategy.values()), _ZERO
            )
        add("strategy_budget", only_reduces or closes or total <= limit, reason,
            limit=limit, observed=total)  # fmt: skip

    if budgets.correlated_pct >= _HUNDRED:
        return
    limit = _share(gross_limit, budgets.correlated_pct)
    was = _together(before, instrument_id, known.together)
    now = _together(exposures, instrument_id, known.together)
    # An order that makes the group smaller is a hedge, and is never refused for the group.
    add("correlated_budget", only_reduces or now <= limit or now <= was, reason,
        limit=limit, observed=now)  # fmt: skip
