"""The arithmetic of a rebalancing proposal. Pure: no clock, no database, no network.

Each target is a share of the capital. For each one the plan compares what the account holds
with what the share is worth and proposes the trade between the two, rounded towards doing
less: it never buys past a target, never sells past a target and never sells what is not
held. Hard limits are not part of this arithmetic and are not optimised away by it: every
proposed order is shown to the risk service afterwards, and what risk refuses is blocked.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

__all__ = ["Line", "Terms", "plan", "unallocated"]

_ZERO, _HUNDRED = Decimal(0), Decimal(100)


@dataclass(frozen=True, slots=True)
class Terms:
    """What is needed to size a trade in one instrument."""

    price: Decimal
    multiplier: Decimal
    lot_size: Decimal
    min_quantity: Decimal

    @property
    def unit(self) -> Decimal:
        """What one unit of quantity is worth."""
        return self.price * self.multiplier


@dataclass(frozen=True, slots=True)
class Line:
    instrument_id: str
    weight_pct: Decimal
    target_value: Decimal
    held: Decimal
    current_value: Decimal | None
    action: str  # BUY, SELL, NONE or BLOCKED
    quantity: Decimal
    notional: Decimal | None
    note: str | None = None


def unallocated(weights: list[Decimal]) -> Decimal:
    return _HUNDRED - sum(weights, _ZERO)


def _lots(quantity: Decimal, lot_size: Decimal) -> Decimal:
    """``quantity`` rounded down to a whole number of lots."""
    return (quantity / lot_size).to_integral_value(rounding=ROUND_FLOOR) * lot_size


def plan(
    capital: Decimal,
    targets: list[tuple[str, Decimal]],
    holdings: dict[str, Decimal],
    terms: dict[str, Terms | None],
    allowed: frozenset[str],
) -> list[Line]:
    """One line per target, sales first and then in the order given.

    ``terms`` holds None for an instrument that has no current price; ``allowed`` is what the
    mandate names. Either gap blocks the line: nothing is proposed on a guess.
    """
    if capital <= 0:
        raise ValueError("the capital must be above zero")
    weights = [weight for _, weight in targets]
    if any(weight < 0 or weight > _HUNDRED for weight in weights) or sum(weights, _ZERO) > _HUNDRED:
        raise ValueError("weights are from 0 to 100 and add up to at most 100")
    if len({instrument_id for instrument_id, _ in targets}) != len(targets):
        raise ValueError("an instrument is named once")

    lines: list[Line] = []
    for instrument_id, weight in targets:
        target = capital * weight / _HUNDRED
        held = holdings.get(instrument_id, _ZERO)
        known = terms.get(instrument_id)

        def line(action: str, quantity: Decimal = _ZERO, note: str | None = None, *, current: Decimal | None = None, unit: Decimal | None = None) -> Line:  # fmt: skip
            return Line(
                instrument_id, weight, target, held, current, action, quantity,  # noqa: B023
                quantity * unit if unit is not None and quantity > 0 else None, note,
            )  # fmt: skip

        if instrument_id not in allowed:
            lines.append(line("BLOCKED", note="The mandate does not name this instrument."))
            continue
        if known is None or known.price <= 0 or known.lot_size <= 0 or known.multiplier <= 0:
            lines.append(line("BLOCKED", note="There is no current price for this instrument."))
            continue
        current = held * known.unit
        if held < 0:
            lines.append(line("BLOCKED", note="The account is short this instrument; a proposal does not trade a short position.", current=current))  # fmt: skip
            continue
        difference = target - current
        side = "BUY" if difference > 0 else "SELL"
        quantity = _lots(abs(difference) / known.unit, known.lot_size)
        if side == "SELL":
            quantity = min(quantity, _lots(held, known.lot_size))
        if quantity <= 0 or quantity < known.min_quantity:
            note = None if difference == 0 else "The difference is smaller than the smallest tradable quantity."  # fmt: skip
            lines.append(line("NONE", note=note, current=current))
            continue
        lines.append(line(side, quantity, current=current, unit=known.unit))
    return sorted(lines, key=lambda item: item.action != "SELL")
