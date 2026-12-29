"""A range, levels and an amount for a grid, by fixed rules from past bars and costs.

``suggest`` is the rules and has no side effects. ``GridRangeService`` reads the bars with the
caller's own token and hands them to it. The answer describes the past. It is not a forecast,
and it says so: the price can leave the range, and a grid then holds what it bought on the
way down.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Annotated, Any, Final

from aadhi_contracts import models
from aadhi_contracts.base import IdStr
from aadhi_sdk import sharing
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Query, Request

from aadhi_research.backtest.data import MarketData
from aadhi_research.strategy.goal import cheapest_round_trip
from aadhi_research.strategy.indicators import CONTEXT
from aadhi_research.strategy.spec import MARKETS
from aadhi_research.voro.context import INTERVAL

__all__ = [
    "MARGIN", "MAX_LEVELS", "MIN_BARS", "RULES_VERSION", "STATEMENT",
    "GridRangeService", "Suggestion", "build_router", "suggest",
]  # fmt: skip

RULES_VERSION: Final = "grid-range@1"
MIN_BARS: Final = 30
MAX_LEVELS: Final = 50
MARGIN: Final = Decimal(2)
"""Every step is at least this many times what a buy and a sell cost in fees and taxes."""
_CENT: Final = Decimal("0.01")
_DEFAULT_BARS: Final = 120
_INTRADAY_REACH: Final = 12
"""Shares trade 6 hours and a quarter of 24 on 5 days of 7: under a fifth of the time. Twelve
times the span leaves room for holidays as well."""
STATEMENT: Final = (
    "The range is the lowest and the highest price of the latest closed bars. It describes "
    "the past and is not a forecast: the price can leave the range, and what a grid bought on "
    "the way down is then held at a loss. A step above the costs does not mean a gain."
)


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A grid that meets the rules, or the reason there is none."""

    lower: Decimal | None = None
    upper: Decimal | None = None
    levels: int | None = None
    order_amount: Decimal | None = None
    lowest_step_pct: Decimal | None = None
    highest_step_pct: Decimal | None = None
    round_trip_cost_pct: Decimal | None = None
    cost_model_id: str | None = None
    reason: models.GridSuggestionReason | None = None
    message: str | None = None


def _none(reason: models.GridSuggestionReason, message: str, **known: Any) -> Suggestion:
    return Suggestion(reason=reason, message=message, **known)


def _fills_every_level(
    order_amount: Decimal, prices: Sequence[Decimal], lot: Decimal,
    min_quantity: Decimal, min_notional: Decimal,
) -> bool:  # fmt: skip
    """Whether the money of a level makes an order the instrument takes at every buying
    level. The quantity is rounded down to whole lots first, as the order manager does, and
    an order under the smallest quantity or value is left out by it."""
    for price in prices:
        quantity = order_amount / price
        if lot > 0:
            quantity = (quantity / lot).to_integral_value(rounding=ROUND_DOWN) * lot
        if quantity <= 0 or quantity < min_quantity or quantity * price < min_notional:
            return False
    return True


def suggest(
    bars: Sequence[tuple[Decimal, Decimal]],
    amount: Decimal,
    currency: str,
    asset_class: models.AssetClass,
    *,
    lot: Decimal = Decimal(0),
    min_quantity: Decimal = Decimal(0),
    min_notional: Decimal = Decimal(0),
) -> Suggestion:
    """``bars`` are the (low, high) of closed bars. ``lot``, ``min_quantity`` and
    ``min_notional`` are the instrument's quantity step, smallest quantity and smallest
    order value.

    The most levels are taken for which the money of a level still makes an order the
    instrument takes at every buying level, and the step at the top of the range, where it
    is the smallest share of the price, is at least ``MARGIN`` times the fees and taxes of
    a buy and a sell."""
    reasons = models.GridSuggestionReason
    if len(bars) < MIN_BARS:
        return _none(reasons.NOT_ENOUGH_BARS, f"There are {len(bars)} closed bars. A range is read from at least {MIN_BARS}.")  # fmt: skip
    lower = min(low for low, _ in bars)
    upper = max(high for _, high in bars)
    if lower <= 0 or upper <= lower:
        return _none(reasons.NO_RANGE, "The bars have one price only, so there is no range to trade.")  # fmt: skip
    cost: Decimal | None = None
    model_id: str | None = None
    for levels in range(MAX_LEVELS, 1, -1):
        # The top level only sells, so the money is shared among the levels below it.
        order_amount = (amount / (levels - 1)).quantize(_CENT, rounding=ROUND_DOWN)
        step = CONTEXT.divide(upper - lower, Decimal(levels - 1))
        buying = [lower + step * k for k in range(levels - 1)]
        if order_amount <= 0 or not _fills_every_level(order_amount, buying, lot, min_quantity, min_notional):  # fmt: skip
            continue
        least = cheapest_round_trip([asset_class], currency, order_amount)
        if least is None:
            return _none(reasons.NO_COST_MODEL, "No cost model takes this instrument, so a step cannot be set against its costs.")  # fmt: skip
        cost, model = least
        model_id = model.version
        lowest = CONTEXT.divide(step * 100, upper - step)
        if lowest >= MARGIN * cost:
            return Suggestion(
                lower=lower, upper=upper, levels=levels, order_amount=order_amount,
                lowest_step_pct=lowest.quantize(_CENT),
                highest_step_pct=CONTEXT.divide(step * 100, lower).quantize(_CENT),
                round_trip_cost_pct=cost.quantize(_CENT), cost_model_id=model_id,
            )  # fmt: skip
    if cost is None:
        return _none(reasons.AMOUNT_TOO_SMALL, f"{amount} {currency} does not make one order that this instrument takes, even with two levels. It has a smallest quantity or a smallest order value.")  # fmt: skip
    width = CONTEXT.divide((upper - lower) * 100, lower).quantize(_CENT)
    return _none(
        reasons.RANGE_TOO_NARROW,
        f"The range of these bars is {width}% of the price. A buy and a sell cost about {cost.quantize(_CENT)}% in fees and taxes, and a step should be at least {MARGIN} times that. Even two levels do not leave it.",
        round_trip_cost_pct=cost.quantize(_CENT), cost_model_id=model_id,
    )  # fmt: skip


def _utc_now() -> datetime:
    return datetime.now(UTC)


class GridRangeService:
    def __init__(self, market: MarketData, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._market = market
        self._clock = clock

    async def suggest(
        self,
        principal: Principal,
        token: str,
        instrument_id: str,
        interval: models.CandleInterval,
        amount: Decimal,
        bars: int,
    ) -> models.GridSuggestion:
        if principal.actor_type != "USER":
            raise ApiError.forbidden()
        if amount <= 0:
            raise ApiError.validation("amount must be above zero.")
        instrument = await self._market.instrument(token, instrument_id)
        if not any(instrument.asset_class in classes for classes in MARKETS.values()):
            raise ApiError.validation("A grid trades shares, funds or coins bought outright.")
        currency = instrument.quote_currency
        now = self._clock()
        size = INTERVAL[interval.value]
        # Far enough back that nights, weekends and holidays still leave the bars asked for.
        # Coins trade all week. Shares trade about a quarter of the hours of five days in
        # seven, so bars shorter than a day need a much longer look back.
        around_the_clock = instrument.asset_class is models.AssetClass.CRYPTO_SPOT
        reach = 2 if around_the_clock or size >= timedelta(days=1) else _INTRADAY_REACH
        # Restated in today's shares: a split inside the bars is not a range.
        history = await self._market.adjusted_history(
            token, instrument_id, interval, now - reach * bars * size, now
        )
        closed = [c for c in history.candles if c.start + size <= now][-bars:]
        source = history.source
        notional = instrument.min_notional
        found = suggest(
            [(c.low, c.high) for c in closed], amount, currency, instrument.asset_class,
            lot=instrument.lot_size, min_quantity=instrument.lot_size if instrument.min_quantity is None else instrument.min_quantity,
            min_notional=notional.amount if notional is not None and notional.currency == currency else Decimal(0),
        )  # fmt: skip
        grid = None
        if found.levels is not None:
            grid = models.GridSuggestionParams(
                lower=found.lower, upper=found.upper, levels=found.levels,
                order_amount=found.order_amount,
            )  # fmt: skip
        return models.GridSuggestion(
            rules_version=RULES_VERSION, instrument_id=instrument_id, interval=interval,
            as_of=now, bars=len(closed),
            first_bar=closed[0].start if closed else None,
            last_bar=closed[-1].start if closed else None,
            data_source=source if closed else None, currency=currency,
            suggested=grid is not None, grid=grid,
            lowest_step_pct=found.lowest_step_pct, highest_step_pct=found.highest_step_pct,
            round_trip_cost_pct=found.round_trip_cost_pct, cost_model_id=found.cost_model_id,
            reason=found.reason, message=found.message, statement=STATEMENT,
            sharing_notice=sharing.notice(
                [sharing.restricted_source(instrument.data_source.value, instrument.venue)]
            ),
        )  # fmt: skip


def build_router(service: GridRangeService) -> APIRouter:
    router = APIRouter(tags=["strategies"])

    @router.get("/v1/grid-suggestion", response_model=models.GridSuggestion, operation_id="suggestGridRange")  # fmt: skip
    async def suggest_grid_range(
        principal: CurrentPrincipal,
        request: Request,
        instrument_id: IdStr,
        interval: models.CandleInterval,
        amount: Annotated[Decimal, Query(gt=0, max_digits=24, decimal_places=8)],
        bars: Annotated[int, Query(ge=MIN_BARS, le=500)] = _DEFAULT_BARS,
    ) -> models.GridSuggestion:
        # Already verified by CurrentPrincipal. Passed on so the data service applies the
        # caller's own entitlements.
        token = request.headers.get("authorization", "").partition(" ")[2].strip()
        return await service.suggest(principal, token, instrument_id, interval, amount, bars)

    return router
