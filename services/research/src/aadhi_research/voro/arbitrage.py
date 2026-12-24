"""An estimate of buying on one market and selling on another (Version 3.0 section 9.6).

It answers one question about the quotes served right now: if both orders filled at once,
what would be left after costs, for how much of the size asked, and how often has an order
like each leg fallen short? It places nothing and reserves nothing; the arbitrage bot that
would act on such an estimate is not built.

- Size. The executable quantity is the size asked, cut to what is shown at the touch on
  each side and, when the caller states them, to the cash on the buying side and the
  holding on the selling side. Balances are the caller's statement, not read from a venue,
  and the answer says so.
- Edge. Mid price of the selling leg minus mid price of the buying leg, times the units.
  Each leg's costs (fees and taxes at its schedule, half the spread, slippage for its size)
  are taken from the same cost model VORO uses, one way. Net is edge minus both.
- Failed leg. From the workspace's own executed orders on the leg's venue, instrument class
  and currency over the last 30 days: the share that filled less than was intended, with a
  90 % range. Fewer than 30 such orders give no figure. The chance that at least one leg
  falls short treats the two legs as independent, which is stated with the figure.

Nothing is estimated from a stale quote, across currencies, or without a fee schedule.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any, Final, Protocol

import httpx
from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Request

from aadhi_research.voro.calibration import CalibrationStore
from aadhi_research.voro.costs import CostInput, ScheduleBook, estimate_costs
from aadhi_research.voro.learning import Cohort, Observation

__all__ = [
    "LOOKBACK",
    "MIN_ORDERS",
    "RULES",
    "STATEMENT",
    "ArbitrageService",
    "HttpQuoteFeed",
    "QuoteFeed",
    "build_router",
    "estimate",
    "shortfall",
]

RULES: Final = "arbitrage-estimate@1"
MIN_ORDERS: Final = 30
"""Fewer executed orders than this give no likelihood."""
LOOKBACK: Final = timedelta(days=30)
PAPER_VENUE: Final = "PAPER"
_Z90: Final = Decimal("1.645")
_PLACES: Final = Decimal("0.0001")
_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
STATEMENT: Final = (
    "An estimate from the quotes served at the time named, for two orders that fill at "
    "once. It is not an order, not advice and not a promise of any result; prices move "
    "before a second leg fills, and one leg can fill without the other."
)

Leg = dict[str, Any]


def _text(value: Decimal) -> str:
    return format(value, "f")


def _share(value: Decimal) -> str:
    return _text(min(max(value, _ZERO), _ONE).quantize(_PLACES))


def shortfall(observations: Sequence[Observation]) -> dict[str, Any]:
    """How often an executed order filled less than was intended, with a 90 % range."""
    known = [o for o in observations if o.intended_quantity is not None]
    answer: dict[str, Any] = {
        "observations": len(known),
        "likelihood": None,
        "low": None,
        "high": None,
        "reason": None,
        "simulated": all(o.simulated for o in known),
    }
    n = len(known)
    if n < MIN_ORDERS:
        answer["reason"] = "NOT_ENOUGH_DATA"
        return answer
    short = sum(1 for o in known if o.executed_quantity < (o.intended_quantity or _ZERO))
    with localcontext() as context:
        context.prec = 34
        share = Decimal(short) / n
        z2 = _Z90 * _Z90
        centre = share + z2 / (2 * n)
        margin = _Z90 * (share * (_ONE - share) / n + z2 / (4 * n * n)).sqrt()
        low, high = (centre - margin) / (_ONE + z2 / n), (centre + margin) / (_ONE + z2 / n)
    answer |= {"likelihood": _share(share), "low": _share(low), "high": _share(high)}
    return answer


def _leg(
    side: str,
    instrument: models.Instrument,
    quote: models.Quote | None,
    venue_id: str | None,
) -> Leg:
    return {
        "side": side,
        "instrument_id": instrument.instrument_id,
        "venue_id": venue_id,
        "price": None,
        "size_at_touch": None,
        "quote_as_of": quote.as_of if quote else None,
        "stale": quote.stale if quote else None,
        "data_source": instrument.data_source.value,
        "fee_schedule_version": None,
        "cost_basis": None,
        "costs": None,
        "fill_shortfall": None,
    }


def estimate(
    *,
    buy: models.Instrument,
    sell: models.Instrument,
    buy_quote: models.Quote | None,
    sell_quote: models.Quote | None,
    quantity: Decimal,
    buy_cash: Decimal | None,
    sell_quantity: Decimal | None,
    venues: tuple[str | None, str | None],
    schedules: ScheduleBook,
    shortfalls: tuple[dict[str, Any], dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """The estimate, or the reasons there is none. ``venues`` names where each leg is
    costed; ``shortfalls`` is ``shortfall`` of each leg's cohort."""
    legs = [_leg("BUY", buy, buy_quote, venues[0]), _leg("SELL", sell, sell_quote, venues[1])]
    for leg, found in zip(legs, shortfalls, strict=True):
        leg["fill_shortfall"] = found
    reasons: list[str] = []
    answer: dict[str, Any] = {
        "rules_version": RULES,
        "as_of": now,
        "legs": legs,
        "currency": buy.quote_currency,
        "requested_quantity": _text(quantity),
        "executable_quantity": None,
        "limited_by": [],
        "balance_source": (
            "NOT_GIVEN" if buy_cash is None and sell_quantity is None else "STATED_BY_CALLER"
        ),
        "gross_edge": None,
        "costs": None,
        "net_edge": None,
        "failed_leg": None,
        "executable": False,
        "reasons": reasons,
        "statement": STATEMENT,
        "simulated": True,
    }

    def no(*codes: str) -> dict[str, Any]:
        reasons.extend(code for code in codes if code not in reasons)
        return answer

    if buy.quote_currency != sell.quote_currency:
        return no("CURRENCY_MISMATCH")
    if buy.asset_class != sell.asset_class:
        return no("INSTRUMENT_MISMATCH")
    if buy.status.value != "ACTIVE" or sell.status.value != "ACTIVE":
        return no("INELIGIBLE")
    if buy_quote is None or sell_quote is None:
        return no("INCOMPLETE_EVIDENCE")
    if buy_quote.stale or sell_quote.stale:
        return no("STALE_DATA")
    ask, ask_size = buy_quote.ask, buy_quote.ask_size
    bid, bid_size = sell_quote.bid, sell_quote.bid_size
    legs[0] |= {"price": _text(ask) if ask else None, "size_at_touch": _text(ask_size) if ask_size else None}  # fmt: skip
    legs[1] |= {"price": _text(bid) if bid else None, "size_at_touch": _text(bid_size) if bid_size else None}  # fmt: skip
    if not (ask and bid and ask_size and bid_size) or min(ask, bid, ask_size, bid_size) <= 0:
        return no("INCOMPLETE_EVIDENCE")

    # What can be done at once: the size asked, cut to the touch and the stated balances.
    multiplier = buy.contract_multiplier or _ONE
    limits = {"REQUESTED": quantity, "DEPTH_BUY": ask_size, "DEPTH_SELL": bid_size}
    if buy_cash is not None:
        lot = buy.lot_size if buy.lot_size and buy.lot_size > 0 else _ONE
        affordable = buy_cash / (ask * multiplier)
        limits["BUY_CASH"] = (affordable // lot) * lot
    if sell_quantity is not None:
        limits["SELL_QUANTITY"] = sell_quantity
    executable = min(limits.values())
    answer["executable_quantity"] = _text(executable)
    answer["limited_by"] = sorted(
        name for name, cap in limits.items() if name != "REQUESTED" and cap < quantity
    )
    if executable <= 0:
        return no("INSUFFICIENT_BALANCE")

    costs = []
    for leg, quote, instrument, venue in zip(
        legs, (buy_quote, sell_quote), (buy, sell), venues, strict=True
    ):
        schedule = schedules.for_venue(venue) if venue else None
        cost = estimate_costs(
            CostInput(
                side=leg["side"], quantity=executable,
                multiplier=instrument.contract_multiplier or _ONE,
                currency=instrument.quote_currency, asset_class=instrument.asset_class.value,
                bid=quote.bid, ask=quote.ask, bid_size=quote.bid_size, ask_size=quote.ask_size,
                round_trip=False,
            ),
            schedule,
        )  # fmt: skip
        if not cost.available:
            return no(
                "NO_FEE_SCHEDULE" if "fee_schedule" in cost.missing else "INCOMPLETE_EVIDENCE"
            )
        assert schedule is not None
        leg |= {
            "fee_schedule_version": cost.fee_schedule_version,
            "cost_basis": schedule.basis,
            "costs": cost.to_wire(),
        }
        costs.append(cost)

    assert buy_quote.bid and sell_quote.ask
    mid_buy, mid_sell = (buy_quote.bid + ask) / 2, (bid + sell_quote.ask) / 2
    currency = buy.quote_currency
    gross = (mid_sell - mid_buy) * executable * multiplier
    total = costs[0].total.amount + costs[1].total.amount
    net = gross - total
    answer |= {
        "gross_edge": {"amount": _text(gross), "currency": currency},
        "costs": {"amount": _text(total), "currency": currency},
        "net_edge": {"amount": _text(net), "currency": currency},
    }
    first, second = shortfalls
    if first["likelihood"] is not None and second["likelihood"] is not None:
        with localcontext() as context:
            context.prec = 34
            either = _ONE - (_ONE - Decimal(first["likelihood"])) * (_ONE - Decimal(second["likelihood"]))  # fmt: skip
            worst = _ONE - (_ONE - Decimal(first["high"])) * (_ONE - Decimal(second["high"]))
        answer["failed_leg"] = {
            "likelihood": _share(either),
            "high": _share(worst),
            "basis": "INDEPENDENT_LEGS",
        }
    if net <= 0:
        return no("COST_EXCEEDS_EDGE")
    answer["executable"] = True
    return answer


class QuoteFeed(Protocol):
    """Instruments and quotes, read with the caller's own token."""

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument: ...

    async def quotes(
        self, token: str, instrument_ids: Sequence[str]
    ) -> dict[str, models.Quote]: ...


class HttpQuoteFeed:
    _NAME: Final = "The market data service"

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def _get(self, token: str, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, timeout=5.0
            ) as client:
                response = await client.get(
                    path, params=params, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError:
            raise ApiError.dependency_unavailable(self._NAME) from None
        if response.status_code == 404:
            raise ApiError.not_found("Instrument")
        if response.status_code in (401, 403):
            raise ApiError.forbidden("You do not have access to this market data.")
        if response.status_code != 200:
            raise ApiError.dependency_unavailable(self._NAME)
        try:
            return response.json()
        except ValueError:
            raise ApiError.dependency_unavailable(self._NAME) from None

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        body = await self._get(token, f"/v1/markets/instruments/{instrument_id}")
        return models.Instrument.model_validate(body)

    async def quotes(self, token: str, instrument_ids: Sequence[str]) -> dict[str, models.Quote]:
        body = await self._get(
            token, "/v1/markets/quotes", {"instrument_ids": ",".join(instrument_ids)}
        )
        found = models.QuoteList.model_validate(body).items
        return {quote.instrument_id: quote for quote in found}


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ArbitrageService:
    def __init__(
        self,
        quotes: QuoteFeed | None,
        orders: CalibrationStore | None,
        *,
        schedules: ScheduleBook | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._quotes = quotes
        self._orders = orders
        self._schedules = schedules or ScheduleBook()
        self._clock = clock or _utc_now

    def _venue(self, instrument: models.Instrument) -> str | None:
        """Where a leg is costed: at its own market's schedule when there is one, and a
        simulated instrument at the simulated venue's. Otherwise nowhere."""
        if self._schedules.for_venue(instrument.venue) is not None:
            return instrument.venue
        if instrument.data_source is models.DataSource.SYNTHETIC:
            return PAPER_VENUE
        return None

    async def _shortfall(
        self, tenant_id: str, venue: str | None, instrument: models.Instrument, now: datetime
    ) -> dict[str, Any]:
        if self._orders is None or venue is None:
            return shortfall([])
        cohort = Cohort(venue, instrument.asset_class.value, instrument.quote_currency)
        return shortfall(await self._orders.window(tenant_id, cohort, now - LOOKBACK, now))

    async def estimate(
        self, principal: Principal, token: str, body: models.ArbitrageEstimateRequest
    ) -> models.ArbitrageEstimate:
        if principal.actor_type != "USER":
            raise ApiError.forbidden()
        if self._quotes is None:
            raise ApiError.dependency_unavailable("The market data service")
        if body.buy_instrument_id == body.sell_instrument_id:
            raise ApiError.validation("Name two different instruments.")
        if body.quantity <= 0:
            raise ApiError.validation("quantity must be more than zero.")
        buy = await self._quotes.instrument(token, body.buy_instrument_id)
        sell = await self._quotes.instrument(token, body.sell_instrument_id)
        quotes = await self._quotes.quotes(token, [buy.instrument_id, sell.instrument_id])
        now = self._clock()
        venues = (self._venue(buy), self._venue(sell))
        cash = body.buy_cash
        if cash is not None and cash.currency != buy.quote_currency:
            raise ApiError.validation("buy_cash must be in the buying instrument's currency.")
        answer = estimate(
            buy=buy,
            sell=sell,
            buy_quote=quotes.get(buy.instrument_id),
            sell_quote=quotes.get(sell.instrument_id),
            quantity=body.quantity,
            buy_cash=cash.amount if cash is not None else None,
            sell_quantity=body.sell_quantity,
            venues=venues,
            schedules=self._schedules,
            shortfalls=(
                await self._shortfall(principal.tenant_id, venues[0], buy, now),
                await self._shortfall(principal.tenant_id, venues[1], sell, now),
            ),
            now=now,
        )
        return models.ArbitrageEstimate.model_validate(answer)


def build_router(service: ArbitrageService) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/v1/arbitrage/estimates",
        response_model=models.ArbitrageEstimate,
        operation_id="estimateArbitrage",
    )
    async def estimate_arbitrage(
        principal: CurrentPrincipal, request: Request, body: models.ArbitrageEstimateRequest
    ) -> models.ArbitrageEstimate:
        # Already verified by CurrentPrincipal. Passed on so the data service applies the
        # caller's own entitlements.
        token = request.headers.get("authorization", "").partition(" ")[2].strip()
        return await service.estimate(principal, token, body)

    return router
