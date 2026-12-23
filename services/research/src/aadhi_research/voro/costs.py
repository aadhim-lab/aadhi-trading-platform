"""The cost model: what a trade is expected to cost, component by component.

Every component is computed from a versioned fee schedule and the quote the candidate was
priced against. Nothing is guessed: if a value the model needs is missing (a side of the
book, the size at the touch, a funding rate for a perpetual), the estimate is refused and
the missing input is named. Amounts are exact decimals and each component is rounded up to
the currency's smallest unit, so an estimate errs towards more cost, not less.

Spread and slippage are separate. Spread is the cost of crossing from the mid price to the
touch; slippage is the extra cost of the order's own size beyond the touch.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.money import Money, Rounding, divide, to_decimal, total

__all__ = [
    "COMPONENTS",
    "PAPER_SCHEDULE",
    "SCHEDULES",
    "CostEstimate",
    "CostInput",
    "FeeSchedule",
    "ScheduleBook",
    "estimate_costs",
]

COMPONENTS: Final = (
    "brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees",
    "spread", "slippage", "funding", "fx",
)  # fmt: skip
_ZERO: Final = Decimal(0)
_PERPETUAL: Final = "CRYPTO_DERIVATIVE"


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Rates for one venue. Rates are fractions of notional (0.0005 is 5 basis points)."""

    version: str
    venue_id: str
    brokerage_rate: Decimal
    brokerage_min: Decimal
    brokerage_cap: Decimal | None
    exchange_fee_rate: Decimal
    regulatory_fee_rate: Decimal
    transaction_tax_buy_rate: Decimal
    transaction_tax_sell_rate: Decimal
    stamp_duty_buy_rate: Decimal
    fee_tax_rate: Decimal
    """Tax charged on brokerage, exchange and regulatory fees."""
    slippage_base_rate: Decimal
    slippage_impact_rate: Decimal
    """Extra slippage per unit of participation (order size over size at the touch)."""
    basis: str
    """Where the rates come from. Shown with every estimate."""

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, Decimal) and (not value.is_finite() or value < 0):
                raise ValueError(f"{name} must be a non-negative number")


PAPER_SCHEDULE: Final = FeeSchedule(
    version="paper-assumed@1",
    venue_id="PAPER",
    brokerage_rate=Decimal("0.0005"),
    brokerage_min=_ZERO,
    brokerage_cap=None,
    exchange_fee_rate=Decimal("0.0001"),
    regulatory_fee_rate=Decimal("0.00001"),
    transaction_tax_buy_rate=_ZERO,
    transaction_tax_sell_rate=Decimal("0.001"),
    stamp_duty_buy_rate=Decimal("0.00015"),
    fee_tax_rate=Decimal("0.18"),
    slippage_base_rate=Decimal("0.0002"),
    slippage_impact_rate=Decimal("0.001"),
    basis=(
        "Assumed, deliberately high costs for the simulated venue. Not the tariff of any "
        "broker or exchange; a venue's own schedule replaces this when it is connected."
    ),
)


SCHEDULES: Final = {PAPER_SCHEDULE.version: PAPER_SCHEDULE}
"""Every fee schedule version ever used. A version is never changed or removed."""


class ScheduleBook:
    """Fee schedules by venue. A venue without a schedule has no cost estimate."""

    def __init__(self, schedules: Mapping[str, FeeSchedule] | None = None) -> None:
        self._by_venue = dict(schedules) if schedules is not None else {"PAPER": PAPER_SCHEDULE}

    def for_venue(self, venue_id: str) -> FeeSchedule | None:
        return self._by_venue.get(venue_id)

    def pinned(self, venue_id: str, version: str) -> ScheduleBook | None:
        """A book holding exactly the named version for the venue, for replaying an old
        decision. ``None`` when that version is not known: it is never substituted."""
        schedule = SCHEDULES.get(version)
        if schedule is None or schedule.venue_id != venue_id:
            return None
        return ScheduleBook({venue_id: schedule})


@dataclass(frozen=True, slots=True)
class CostInput:
    side: str
    quantity: Decimal
    multiplier: Decimal
    currency: str
    asset_class: str
    bid: Decimal | None
    ask: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None
    horizon_seconds: int | None = None
    funding_rate: Decimal | None = None
    funding_interval_seconds: int | None = None
    round_trip: bool = True
    """An edge is realised only by getting out again, so by default the way out is costed too."""


@dataclass(frozen=True, slots=True)
class CostEstimate:
    """Either a full breakdown or the list of inputs that were missing. Never a partial sum."""

    currency: str
    fee_schedule_version: str | None
    components: dict[str, Money] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    reference_price: Decimal | None = None
    notional: Money | None = None

    @property
    def available(self) -> bool:
        return not self.missing

    @property
    def total(self) -> Money:
        if self.missing:
            raise ValueError("an incomplete cost estimate has no total")
        return total(self.components.values(), self.currency)

    def to_wire(self) -> dict[str, str]:
        """Wire form of ``CostBreakdown``."""
        wire = {name: str(self.components[name].amount) for name in COMPONENTS}
        return {
            "currency": self.currency,
            **wire,
            "total": str(self.total.amount),
            "fee_schedule_version": str(self.fee_schedule_version),
        }

    def reference(self) -> str:
        """A stable name for this estimate, for the Passport."""
        return "cost_" + sha256_hex(self.to_wire())[:24]


def _positive(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and value > 0


def estimate_costs(order: CostInput, schedule: FeeSchedule | None) -> CostEstimate:
    """Estimate every cost of ``order``, or say which inputs are missing."""
    missing: list[str] = []
    if schedule is None:
        missing.append("fee_schedule")
    if not _positive(order.bid):
        missing.append("quote.bid")
    if not _positive(order.ask):
        missing.append("quote.ask")
    entry_size = order.ask_size if order.side == "BUY" else order.bid_size
    exit_size = order.bid_size if order.side == "BUY" else order.ask_size
    if not _positive(entry_size):
        missing.append("quote.ask_size" if order.side == "BUY" else "quote.bid_size")
    if order.round_trip and not _positive(exit_size):
        missing.append("quote.bid_size" if order.side == "BUY" else "quote.ask_size")
    perpetual = order.asset_class == _PERPETUAL
    if perpetual and order.funding_rate is None:
        missing.append("funding_rate")
    if perpetual and not order.funding_interval_seconds:
        missing.append("funding_interval_seconds")
    if perpetual and order.horizon_seconds is None:
        missing.append("forecast_range.horizon_seconds")
    if not missing and order.ask < order.bid:  # type: ignore[operator]
        missing.append("quote")  # a crossed book is not a price
    if missing or schedule is None:
        return CostEstimate(
            order.currency, schedule.version if schedule else None, missing=tuple(missing)
        )
    assert order.bid is not None and order.ask is not None
    assert entry_size is not None

    units = order.quantity * order.multiplier
    mid = (order.bid + order.ask) / 2
    notional = Money(mid * units, order.currency)
    crossings = 2 if order.round_trip else 1
    sides = [order.side] + (
        [("SELL" if order.side == "BUY" else "BUY")] if order.round_trip else []
    )

    def cost(amount: Decimal) -> Money:
        return Money(amount, order.currency).round(Rounding.UP)

    def brokerage_once() -> Decimal:
        fee = max(notional.amount * schedule.brokerage_rate, schedule.brokerage_min)
        return min(fee, schedule.brokerage_cap) if schedule.brokerage_cap is not None else fee

    brokerage = brokerage_once() * crossings
    exchange = notional.amount * schedule.exchange_fee_rate * crossings
    regulatory = notional.amount * schedule.regulatory_fee_rate * crossings
    transaction_tax = sum(
        (
            notional.amount
            * (
                schedule.transaction_tax_buy_rate
                if s == "BUY"
                else schedule.transaction_tax_sell_rate
            )
            for s in sides
        ),
        _ZERO,
    )
    taxes = transaction_tax + (brokerage + exchange + regulatory) * schedule.fee_tax_rate
    stamp_duty = notional.amount * schedule.stamp_duty_buy_rate * sides.count("BUY")
    spread = (order.ask - order.bid) / 2 * units * crossings

    def slippage_once(size: Decimal) -> Decimal:
        participation = divide(order.quantity, size, 12, Rounding.UP)
        rate = schedule.slippage_base_rate + schedule.slippage_impact_rate * participation
        return notional.amount * rate

    slippage = slippage_once(entry_size)
    if order.round_trip:
        assert exit_size is not None
        slippage += slippage_once(exit_size)

    funding = _ZERO
    if perpetual:
        assert order.funding_rate is not None and order.funding_interval_seconds
        periods = -(-(order.horizon_seconds or 0) // order.funding_interval_seconds)
        signed = order.funding_rate if order.side == "BUY" else -order.funding_rate
        # Funding the position would receive is not counted as income: it is not certain.
        funding = max(signed, _ZERO) * notional.amount * periods

    amounts = {
        "brokerage": brokerage, "exchange_fees": exchange, "taxes": taxes,
        "stamp_duty": stamp_duty, "regulatory_fees": regulatory, "spread": spread,
        "slippage": slippage, "funding": funding, "fx": _ZERO,
    }  # fmt: skip
    return CostEstimate(
        currency=order.currency,
        fee_schedule_version=schedule.version,
        components={name: cost(to_decimal(amount)) for name, amount in amounts.items()},
        reference_price=mid,
        notional=notional,
    )
