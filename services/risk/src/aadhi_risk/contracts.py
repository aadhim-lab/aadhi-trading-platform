"""Rules of their own for futures and options (V3-02.03, V3-02.04).

Everything here is arithmetic on facts that are handed in; nothing is read from anywhere.
What is not known is a failed check.

What may be done with simulated contracts:

- buy a future, with margin, and sell what was bought. Selling one that is not held is
  refused: its loss has no limit.
- buy an option, paid for in full, and sell what was bought.
- sell an option only against bought options of the same kind, underlying and expiry that are
  already held, unit for unit. Its loss then has a limit, and that limit is held as margin.
- a bought option that covers a sold one is not sold before the sold one is bought back.

Pending orders count at their worst: every pending sale as filled, no pending purchase as
cover. So two orders can never use the same cover.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.margin import SIM_MARGIN, MarginTable

__all__ = [
    "Contract",
    "Demand",
    "Facts",
    "Line",
    "cash_kept",
    "check",
    "margin_of",
    "sold_loss",
]

R = models.ReasonCode
_ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class Contract:
    """The terms of one future or option. None is "not known"."""

    instrument_id: str
    asset_class: str
    multiplier: Decimal
    currency: str
    """The currency it is quoted in. Margin is set in one currency, and a contract in
    another has none here."""
    underlying_id: str | None
    expiry: datetime | None
    option_type: str | None = None
    strike: Decimal | None = None

    def complete(self, table: MarginTable) -> bool:
        """Everything needed to judge it is known, and the table speaks its currency."""
        if self.currency != table.currency:
            return False
        if self.underlying_id is None or self.expiry is None or self.multiplier <= 0:
            return False
        if self.asset_class == "FUTURE":
            return True
        return self.option_type in ("CALL", "PUT") and self.strike is not None and self.strike > 0

    def same_group(self, other: Contract) -> bool:
        """One can cover the other: options of one kind, underlying and expiry."""
        return (
            self.asset_class == other.asset_class == "OPTION"
            and (self.underlying_id, self.expiry, self.option_type)
            == (other.underlying_id, other.expiry, other.option_type)
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Line:
    """What the account has in one contract. All are quantities, not amounts."""

    contract: Contract
    held: Decimal = _ZERO  # signed: bought above zero, sold below
    pending_buys: Decimal = _ZERO
    pending_sells: Decimal = _ZERO
    price: Decimal | None = None
    """What a future is worth now. Needed for a future only."""

    @property
    def lowest(self) -> Decimal:
        """The position if every pending sale fills and no pending purchase does."""
        return self.held - self.pending_sells


@dataclass(frozen=True, slots=True)
class Facts:
    """What a decision needs of an account that has contracts or orders one."""

    lines: Sequence[Line] | None = None
    """Everything it has in contracts, pending orders included, each contract once. None
    when that is not known."""
    free_cash: Decimal | None = None
    """What would be left in cash if every future were closed at its price now: the equity
    less the value of what is paid for (shares, coins and options), less what pending
    purchases of those hold back. A future's loss is in it at once, so a falling price
    never frees room by lowering the margin. Pending futures are not taken off: their margin
    is counted from the lines. None when it is not known."""


@dataclass(frozen=True, slots=True)
class Demand:
    """What an order in a contract asks of the account. Shown to a person before the order
    is placed. ``basis`` says that the rate is assumed."""

    margin: Decimal
    """Cash the order ties up beyond what is tied up already."""
    margin_in_total: Decimal
    largest_loss: Decimal
    """The most the order itself can lose, charges aside. Zero for one that only closes."""
    free_cash: Decimal | None
    currency: str
    version: str
    basis: str


def margin_of(lines: Sequence[Line], table: MarginTable = SIM_MARGIN) -> Decimal | None:
    """Cash that must stay free for everything the account has in contracts, pending orders
    at their worst. None when it cannot be worked out: terms or a price are missing, a
    future is sold, or more options are sold than bought."""
    total = _ZERO
    groups: list[tuple[Contract, dict[Decimal, Decimal]]] = []
    for line in lines:
        contract = line.contract
        if not (line.held or line.pending_buys or line.pending_sells):
            continue
        if not contract.complete(table):
            return None
        if contract.asset_class == "FUTURE":
            if line.lowest < 0 or line.price is None or line.price < 0:
                return None
            most = line.held + line.pending_buys
            total += table.bought_future(most * line.price * contract.multiplier).margin
            continue
        assert contract.strike is not None  # complete
        units = line.lowest * contract.multiplier
        for one, by_strike in groups:
            if one.same_group(contract):
                by_strike[contract.strike] = by_strike.get(contract.strike, _ZERO) + units
                break
        else:
            groups.append((contract, {contract.strike: units}))
    for one, by_strike in groups:
        if sum(by_strike.values(), _ZERO) < 0:
            return None
        total += table.options_of_one_expiry(one.option_type or "", by_strike).margin
    return total


def sold_loss(
    lines: Sequence[Line], near: Contract | None = None, table: MarginTable = SIM_MARGIN
) -> Decimal:
    """The most that the sold options can lose, pending sales included: of the whole account,
    or of the options that go with ``near``. It counts as exposure beside the value of the
    positions, which for a sold option says little. Zero where no figure exists: such an
    account opens nothing, because its margin cannot be worked out either."""
    return margin_of(
        [x for x in lines if x.contract.asset_class == "OPTION"
         and (near is None or x.contract.same_group(near))], table,
    ) or _ZERO  # fmt: skip


Add = Callable[..., bool]


def check(
    add: Add,
    *,
    buying: bool,
    quantity: Decimal,
    unit_price: Decimal,
    contract: Contract,
    facts: Facts | None,
    now: datetime,
    table: MarginTable = SIM_MARGIN,
) -> Demand | None:
    """Record the contract checks of one order through ``add`` (the engine's own recorder).

    ``unit_price`` is the worst price the order may trade at. Returns what the order asks of
    the account, also for one that is refused, or None when that cannot be worked out."""
    lines = facts.lines if facts is not None else None
    free_cash = facts.free_cash if facts is not None else None
    complete = contract.complete(table)
    open_now = complete and contract.expiry is not None and now < contract.expiry
    add("contract_open", open_now, R.INELIGIBLE,
        limit=contract.expiry.isoformat() if contract.expiry else None,
        observed=now.isoformat() if complete else "terms not known")  # fmt: skip
    if not add("contract_positions", lines is not None, R.INCOMPLETE_EVIDENCE):
        return None
    if not complete:
        return None
    assert lines is not None
    own = next((x for x in lines if x.contract.instrument_id == contract.instrument_id), Line(contract))  # fmt: skip
    own = replace(own, contract=contract)
    future = contract.asset_class == "FUTURE"
    if future:
        # A future rests on the higher of its price now and the price of the order.
        own = replace(own, price=max(own.price or _ZERO, unit_price))
    others = [x for x in lines if x.contract.instrument_id != contract.instrument_id]
    after = replace(
        own,
        pending_buys=own.pending_buys + (quantity if buying else _ZERO),
        pending_sells=own.pending_sells + (_ZERO if buying else quantity),
    )

    limited = True
    if not buying and future:
        limited = add("no_short_future", after.lowest >= 0, R.INELIGIBLE,
                      limit=own.lowest, observed=quantity)  # fmt: skip
    elif not buying:
        group = [x for x in (*others, after) if x.contract.same_group(contract)]
        spare = sum((x.lowest * x.contract.multiplier for x in group), _ZERO)
        # Selling what is held uncovers what was sold against it; selling beyond it is a new
        # sale that needs cover. Both come down to the same figure, named for the person.
        name = "cover_kept" if after.lowest >= 0 else "option_sale_covered"
        limited = add(name, spare >= 0, R.INELIGIBLE, limit=_ZERO, observed=spare)

    if not limited:
        return None  # a loss without a limit has no margin that would do

    # Only the part of a purchase that does not buy back a sold option opens anything.
    closing = max(min(-(own.held + own.pending_buys), quantity), _ZERO) if buying else _ZERO
    opened = quantity - closing
    value = opened * unit_price * contract.multiplier
    # What the order adds is worked out from the contracts it touches alone, so a figure that
    # is missing elsewhere never traps the account in this position.
    near = [x for x in others if x.contract.same_group(contract)]
    was, will = margin_of([*near, own], table), margin_of([*near, after], table)
    more = None if was is None or will is None else max(will - was, _ZERO)
    asks = opened > 0 if buying else more is None or more > 0
    total = margin_of([*others, after], table)
    # A bought option is paid for in full: its premium leaves the account's cash.
    needed = None if total is None else total + (value if buying and not future else _ZERO)
    if not asks:
        add("margin_available", True, R.RISK_LIMIT, limit=free_cash, observed="asks for none")
    elif needed is None or free_cash is None:
        add("margin_available", False, R.INCOMPLETE_EVIDENCE, limit=free_cash,
            observed="cannot be worked out")  # fmt: skip
    else:
        add("margin_available", needed <= free_cash, R.RISK_LIMIT, limit=free_cash,
            observed=f"{needed:f} ({table.basis}, {table.version})")  # fmt: skip
    if more is None or total is None:
        return None
    if buying:
        required = table.bought_future(value) if future else table.bought_option(value)
        largest = required.largest_loss
    else:
        largest = more
    return Demand(more, total, largest, free_cash, table.currency, table.version, table.basis)


def cash_kept(add: Add, *, cost: Decimal, facts: Facts, table: MarginTable = SIM_MARGIN) -> None:
    """A purchase of something else, by an account that has contracts: what they hold as
    margin is not spent on it."""
    total = margin_of(facts.lines, table) if facts.lines is not None else None
    if total == 0:
        return  # nothing is held: the account's other limits say all there is to say
    if total is None or facts.free_cash is None:
        add("margin_kept", False, R.INCOMPLETE_EVIDENCE, observed="cannot be worked out")
        return
    add("margin_kept", total + cost <= facts.free_cash, R.RISK_LIMIT, limit=facts.free_cash,
        observed=f"{total + cost:f} ({table.basis}, {table.version})")  # fmt: skip
