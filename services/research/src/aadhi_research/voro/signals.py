"""Signals from the bot runtime and from outside, turned into VORO candidates with a tested forecast.

``POST /internal/v1/signals`` takes what a running strategy decided at the close of a
candle: account, strategy version, instrument, side and size. It takes no forecast and no
confidence, and refuses a request that tries to send one. VORO reads the strategy version's
stored out-of-sample trades (``forecast.py``), prices the candidate against the served
quote, and records its decision in the Passport like any other candidate.

The answer is shown to a person on the Opportunities screen. It goes nowhere else: it
never places, changes or cancels an order, and a bot's own orders keep to the bot-rules
route whatever VORO says here.
"""

from __future__ import annotations

from typing import Any, Final, Protocol

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import service_scope
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from aadhi_research.voro import forecast as tested
from aadhi_research.voro.intake import Outcome, counting_route
from aadhi_research.voro.ports import MarketUnavailable
from aadhi_research.voro.service import VoroService, away

__all__ = ["NO_TESTED_FORECAST", "SENDERS", "SignalService", "TradeEvidence", "build_router"]

SENDERS: Final = frozenset({service_scope("oms"), service_scope("ingress")})
"""The bot runtime lives in the order manager. The gateway for signed signals from outside
lives in the import service: it has checked who sent one and what they may name, and here the
signal is assessed like any other."""
NO_TESTED_FORECAST: Final = "NO_TESTED_FORECAST"

Record = dict[str, Any]


class TradeEvidence(Protocol):
    async def trade_evidence(
        self, tenant_id: str, strategy_version_id: str
    ) -> models.BacktestTrades | None: ...


def _signal_id(signal: models.SignalSubmission) -> str:
    """One signal per strategy version, instrument, venue, side and candle."""
    if signal.signal_id:
        return signal.signal_id
    return ":".join(
        (
            signal.strategy_version_id,
            signal.instrument_id,
            signal.venue_id,
            signal.side.value,
            signal.bar_time.isoformat(),
        )
    )


class SignalService:
    def __init__(self, voro: VoroService, evidence: TradeEvidence) -> None:
        self.voro = voro
        self._evidence = evidence
        self._market = voro.market

    async def _eligibility(self, tenant_id: str, signal: models.SignalSubmission) -> str:
        """From the instrument master: an instrument that is listed and active, of the
        class and currency the signal names. Unknown when it cannot be looked up. The venue
        is where the order would be simulated or costed, not where the instrument is
        listed, so it is not compared."""
        if self._market is None:
            return "UNKNOWN"
        try:
            instrument = await self._market.instrument(tenant_id, signal.instrument_id)
        except MarketUnavailable:
            raise away("Market data", "MARKET_DATA_UNAVAILABLE") from None
        if instrument is None:
            return "UNKNOWN"
        sound = (
            instrument.status.value == "ACTIVE"
            and instrument.asset_class == signal.asset_class
            and instrument.quote_currency == signal.currency
        )
        return "ELIGIBLE" if sound else "INELIGIBLE"

    async def submit(
        self, principal: Principal, signal: models.SignalSubmission, idempotency_key: str
    ) -> Record:
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(SENDERS):
            raise ApiError.forbidden(
                "Only the bot runtime and the signal gateway may send a signal."
            )
        async with self.voro.intake.input(principal.tenant_id) as outcome:
            return await self._evaluate(principal.tenant_id, signal, idempotency_key, outcome)

    async def _evaluate(
        self,
        tenant_id: str,
        signal: models.SignalSubmission,
        idempotency_key: str,
        outcome: Outcome,
    ) -> Record:
        side = signal.side.value
        run = await self._evidence.trade_evidence(tenant_id, signal.strategy_version_id)
        try:
            found = tested.derive(run, instrument_id=signal.instrument_id, side=side)
        except tested.NoTestedForecast as exc:
            # Nothing is recorded: there is no candidate without a tested forecast.
            raise ApiError(
                models.ErrorCode.UNSUPPORTED_OPERATION,
                422,
                "No tested forecast",
                str(exc),
                reason_codes=[NO_TESTED_FORECAST],
            ) from None
        eligibility = await self._eligibility(tenant_id, signal)
        submission = models.OpportunitySubmission(
            account_id=signal.account_id,
            strategy_version=signal.strategy_version_id,
            instrument_id=signal.instrument_id,
            venue_id=signal.venue_id,
            asset_class=signal.asset_class,
            side=signal.side,
            quantity=signal.quantity,
            currency=signal.currency,
            observation_time=signal.bar_time,
            expiry_time=signal.expiry_time,
            mode=signal.mode,
            short_sale=signal.short_sale,
            available_quantity=signal.available_quantity,
            source_signal_id=_signal_id(signal),
        )

        def with_forecast(sub: models.OpportunitySubmission) -> models.OpportunitySubmission:
            update: dict[str, Any] = {
                "eligibility_status": eligibility,
                "confidence": found.confidence,
                "calibration_ref": found.backtest_id,
                "model_version": tested.MODEL_VERSION,
                "benchmark_ref": found.gate_version,
            }
            quote = sub.quote
            if quote is not None and quote.bid is not None and quote.ask is not None:
                # The same reference price the cost model uses: the middle of the quote.
                prices = tested.price_range(found, side=side, reference=(quote.bid + quote.ask) / 2)
                if prices is not None:
                    low, expected, high = prices
                    update["forecast_range"] = {
                        "low": low, "expected": expected, "high": high,
                        "horizon_seconds": found.horizon_seconds,
                    }  # fmt: skip
            # Without a served quote there is no price to forecast from: VORO abstains.
            return models.OpportunitySubmission.model_validate({**sub.model_dump(), **update})

        assert run is not None  # without a run there was no forecast
        return await self.voro.evaluate(
            tenant_id, submission, idempotency_key, outcome, prepare=with_forecast,
            trades=tested.used(run, instrument_id=signal.instrument_id, side=side),
        )  # fmt: skip


def build_router(service: SignalService) -> APIRouter:
    router = APIRouter(tags=["research"], route_class=counting_route(service.voro.intake, SENDERS))

    @router.post(
        "/internal/v1/signals",
        status_code=201,
        responses={201: {"model": models.DecisionEvidence}},
        operation_id="submitSignal",
    )
    async def submit_signal(
        body: models.SignalSubmission, request: Request, principal: CurrentPrincipal
    ) -> JSONResponse:
        record = await service.submit(principal, body, request.headers["idempotency-key"])
        return JSONResponse(record, status_code=201)

    return router
