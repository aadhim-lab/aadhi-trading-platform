"""Platform defaults and ceilings for risk limits.

A risk policy holds the limits a workspace sets for one account. The platform has its own
ceilings on top: nobody, and no token, can set a limit looser than these. A limit a policy
leaves out takes the platform default, never "no limit".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

from aadhi_risk.budgets import Budgets

__all__ = [
    "CEILINGS",
    "COUNT_CEILINGS",
    "COUNT_DEFAULTS",
    "DEFAULTS",
    "MAX_AMOUNT",
    "Limits",
    "effective",
    "validate",
]

MAX_AMOUNT: Final = Decimal("1000000000000")
DEFAULTS: Final[dict[str, Decimal]] = {
    "max_concentration_pct": Decimal("25"),
    "price_collar_pct": Decimal("5"),
    "max_volatility_ratio": Decimal("4"),
}
CEILINGS: Final[dict[str, Decimal]] = {
    "max_concentration_pct": Decimal("100"),
    "max_drawdown_pct": Decimal("50"),
    "max_leverage": Decimal("5"),
    "price_collar_pct": Decimal("20"),
    "max_volatility_ratio": Decimal("20"),
}
COUNT_DEFAULTS: Final[dict[str, int]] = {
    "max_orders_per_minute": 60,
    "max_quote_age_ms": 5_000,
    "max_losing_streak": 5,
}
COUNT_CEILINGS: Final[dict[str, int]] = {
    "max_orders_per_minute": 600,
    "max_quote_age_ms": 60_000,
    "max_losing_streak": 20,
}
# Market conduct. The same for every account: set by the platform, not by a policy.
MAX_OPEN_ORDERS_PER_INSTRUMENT: Final = 50
MAX_ORDERS_PER_INSTRUMENT_PER_DAY: Final = 500
MAX_UNFILLED_ORDERS_PER_HOUR: Final = 60
# Liquidity (V3-11.06). Also the platform's. An order that adds exposure must find a market
# that is tight enough and large enough for it.
MAX_SPREAD_PCT: Final = Decimal("2")
# An option costs little, so one step of its price is already a large part of it: 2 percent
# would measure the step and not the market (ADR 0078).
MAX_OPTION_SPREAD_PCT: Final = Decimal("10")
MAX_DEPTH_PARTICIPATION_PCT: Final = Decimal("100")
MAX_VOLUME_PARTICIPATION_PCT: Final = Decimal("10")
_BUDGET_FIELDS = (
    "max_venue_exposure_pct",
    "max_asset_class_exposure_pct",
    "max_currency_exposure_pct",
    "max_strategy_exposure_pct",
    "max_correlated_exposure_pct",
)
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_AMOUNTS = ("max_order_notional", "max_position_notional", "max_gross_exposure", "max_daily_loss")


@dataclass(frozen=True, slots=True)
class Limits:
    """The limits a decision is checked against: every one present, in one currency."""

    currency: str
    max_order_notional: Decimal
    max_position_notional: Decimal
    max_gross_exposure: Decimal
    max_concentration_pct: Decimal
    max_daily_loss: Decimal
    max_drawdown_pct: Decimal
    max_leverage: Decimal
    max_orders_per_minute: int
    max_quote_age_ms: int
    price_collar_pct: Decimal
    max_losing_streak: int
    max_volatility_ratio: Decimal
    # Market conduct: how much order traffic one instrument may see from one account.
    max_open_orders_per_instrument: int = MAX_OPEN_ORDERS_PER_INSTRUMENT
    max_orders_per_instrument_per_day: int = MAX_ORDERS_PER_INSTRUMENT_PER_DAY
    max_unfilled_orders_per_hour: int = MAX_UNFILLED_ORDERS_PER_HOUR
    # Liquidity: the widest spread, and the most of the displayed size and of the traded
    # volume one order may be. With ``require_liquidity_data`` an order is refused when the
    # feed gives no size or volume; without it the gap is recorded and the order goes on.
    max_spread_pct: Decimal = MAX_SPREAD_PCT
    max_option_spread_pct: Decimal = MAX_OPTION_SPREAD_PCT
    max_depth_participation_pct: Decimal = MAX_DEPTH_PARTICIPATION_PCT
    max_volume_participation_pct: Decimal = MAX_VOLUME_PARTICIPATION_PCT
    require_liquidity_data: bool = False
    # How much of the gross limit one venue, kind of market, currency or strategy, and the
    # positions that move together, may take (V3-11.04). Left out, each is the gross limit.
    budgets: Budgets = field(default_factory=Budgets)


def _invalid(field: str, message: str) -> ApiError:
    return ApiError.validation(
        "The risk limits are not valid.",
        [models.FieldError(field=field, message=message, code="risk_limit")],
    )


def validate(limits: models.RiskLimits) -> None:
    """Refuse limits that are not positive, mix currencies or exceed a platform ceiling."""
    currency = limits.max_order_notional.currency
    for name in _AMOUNTS:
        money: models.Money = getattr(limits, name)
        if money.currency != currency:
            raise _invalid(name, "Every amount must be in the same currency.")
        if money.amount <= 0 or money.amount > MAX_AMOUNT:
            raise _invalid(name, "The amount must be above zero and within the platform maximum.")
    if limits.max_order_notional.amount > limits.max_position_notional.amount:
        raise _invalid("max_order_notional", "An order cannot be larger than the position limit.")
    if limits.max_position_notional.amount > limits.max_gross_exposure.amount:
        raise _invalid(
            "max_position_notional", "A position cannot be larger than the exposure limit."
        )
    for name in (
        "max_drawdown_pct",
        "max_leverage",
        "max_concentration_pct",
        "price_collar_pct",
        "max_volatility_ratio",
    ):
        value: Decimal | None = getattr(limits, name)
        if value is None:
            continue
        if value <= 0 or value > CEILINGS[name]:
            raise _invalid(name, f"Must be above zero and at most {CEILINGS[name]}.")
    for name in ("max_orders_per_minute", "max_quote_age_ms", "max_losing_streak"):
        count: int | None = getattr(limits, name)
        if count is not None and not 1 <= count <= COUNT_CEILINGS[name]:
            raise _invalid(name, f"Must be between 1 and {COUNT_CEILINGS[name]}.")
    if limits.budgets is not None:
        shares: dict[str, Decimal | None] = {
            name: getattr(limits.budgets, name) for name in _BUDGET_FIELDS
        }
        for group, named in (
            ("venue_budgets", [(b.venue, b.max_exposure_pct) for b in limits.budgets.venue_budgets or []]),
            ("strategy_budgets", [(b.strategy_version_id, b.max_exposure_pct) for b in limits.budgets.strategy_budgets or []]),
        ):  # fmt: skip
            if len({key for key, _ in named}) != len(named):
                raise _invalid(f"budgets.{group}", "Each one may be listed once.")
            for key, own in named:
                shares[f"{group}.{key}"] = own
        for name, set_ in shares.items():
            if set_ is not None and not _ZERO < set_ <= _HUNDRED:
                raise _invalid(f"budgets.{name}", "Must be above zero and at most 100.")


def effective(limits: models.RiskLimits) -> Limits:
    """A stored policy with the platform defaults filled in and the ceilings applied."""

    def capped(name: str, value: Decimal | None) -> Decimal:
        return min(DEFAULTS[name] if value is None else value, CEILINGS[name])

    def count(name: str, value: int | None) -> int:
        return min(COUNT_DEFAULTS[name] if value is None else value, COUNT_CEILINGS[name])

    return Limits(
        currency=limits.max_order_notional.currency,
        max_order_notional=limits.max_order_notional.amount,
        max_position_notional=limits.max_position_notional.amount,
        max_gross_exposure=limits.max_gross_exposure.amount,
        max_concentration_pct=capped("max_concentration_pct", limits.max_concentration_pct),
        max_daily_loss=limits.max_daily_loss.amount,
        max_drawdown_pct=min(limits.max_drawdown_pct, CEILINGS["max_drawdown_pct"]),
        max_leverage=min(limits.max_leverage, CEILINGS["max_leverage"]),
        max_orders_per_minute=count("max_orders_per_minute", limits.max_orders_per_minute),
        max_quote_age_ms=count("max_quote_age_ms", limits.max_quote_age_ms),
        price_collar_pct=capped("price_collar_pct", limits.price_collar_pct),
        max_losing_streak=count("max_losing_streak", limits.max_losing_streak),
        max_volatility_ratio=capped("max_volatility_ratio", limits.max_volatility_ratio),
        budgets=_budgets(limits.budgets),
    )


def _budgets(set_: models.RiskBudgets | None) -> Budgets:
    """A share that was left out is the whole gross limit; none is ever above it."""
    if set_ is None:
        return Budgets()

    def share(value: Decimal | None) -> Decimal:
        return _HUNDRED if value is None else min(value, _HUNDRED)

    return Budgets(
        venue_pct=share(set_.max_venue_exposure_pct),
        asset_class_pct=share(set_.max_asset_class_exposure_pct),
        currency_pct=share(set_.max_currency_exposure_pct),
        strategy_pct=share(set_.max_strategy_exposure_pct),
        correlated_pct=share(set_.max_correlated_exposure_pct),
        venues={b.venue: share(b.max_exposure_pct) for b in set_.venue_budgets or []},
        strategies={
            b.strategy_version_id: share(b.max_exposure_pct) for b in set_.strategy_budgets or []
        },
    )
