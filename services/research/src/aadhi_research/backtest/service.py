"""Backtests as jobs: accept, queue, run, keep.

A request is checked and stored at once and answered with ``QUEUED``. The run happens
afterwards in a process of its own that can only calculate (``confined.py``), a few at a time
and behind everything else, so a long backtest never blocks the service and a tenant cannot crowd out others (Version 3.0 section 6: backtests cannot starve
trading). Every attempt is kept, including the failed ones, and each one records how many
came before it for the same strategy: tuning until it looks good stays visible.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_research import marks
from aadhi_research.backtest import ENGINE_VERSION
from aadhi_research.backtest.confined import run_backtest
from aadhi_research.backtest.contracts import ContractMarket, candle_ends
from aadhi_research.backtest.costs import COST_MODELS, CostModel, get_cost_model
from aadhi_research.backtest.data import MarketData
from aadhi_research.backtest.runner import (
    BacktestError,
    Inputs,
    Outcome,
    dataset_hash,
    fingerprint,
    planned_work,
)
from aadhi_research.strategy.access import page, request_hash, require_read, require_write
from aadhi_research.strategy.contracts import rules_of
from aadhi_research.strategy.goal import outside
from aadhi_research.strategy.sdk import Bar, InstrumentRules
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.spec import StrategySpec
from aadhi_research.strategy.store import IdempotencyMismatch, ResearchStore

__all__ = ["MAX_ACTIVE_PER_TENANT", "BacktestService", "MonitoringRun"]

log = logging.getLogger("aadhi.research.backtest")

SERVICE: Final = "research"
MAX_ACTIVE_PER_TENANT: Final = 3
MAX_INSTRUMENTS: Final = 20
MAX_BARS: Final = 150_000
MAX_WORK: Final = 1_500_000
MAX_POINTS: Final = 2_000
MAX_FILLS: Final = 5_000
MAX_TRADES: Final = 5_000
_SECONDS: Final = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
_ACTIVE: Final = ("QUEUED", "RUNNING")
# The work ceilings keep a run to minutes. A run still unfinished after this long was cut off,
# for example by a restart of the service, and is closed as failed.
STALE_AFTER: Final = timedelta(minutes=30)
# A monitoring run is about the newest prices. Markets close for weekends and holidays, so
# the last candle may be some days old; older than this and the history has stopped.
NEWEST_WITHIN: Final = timedelta(days=7)


def _utc_now() -> datetime:
    return datetime.now(UTC)


_CONTRACT_COSTS: Final = {
    "FUTURE": "sim-futures-v1", "CALL": "sim-options-v1", "PUT": "sim-options-v1",
}  # fmt: skip
BASELINE_COST: Final = "sim-conservative-v1"
"""What holding the underlying is charged when a strategy trades contracts on it."""


NOT_ON_CANDLES: Final = (
    "A price gap strategy cannot be tested on past prices: a candle does not show what two "
    "exchanges asked and offered at the same moment. Run it as a bot with simulated money."
)


def _traded(spec: StrategySpec) -> models.AssetClass | None:
    """What the strategy trades when it is not the instrument its rules read."""
    if spec.contracts is None:
        return None
    future = spec.contracts.kind == "FUTURE"
    return models.AssetClass.FUTURE if future else models.AssetClass.OPTION


def _bars(candles: list[models.Candle]) -> list[Bar]:
    """Candles as bars, in time order, refusing anything a simulation cannot trust."""
    out: list[Bar] = []
    for candle in sorted(candles, key=lambda c: c.start):
        start = candle.start.astimezone(UTC)
        if out and start == out[-1].start:
            raise BacktestError("The price history holds the same candle twice.")
        if candle.low <= 0 or candle.high < max(candle.open, candle.close) or candle.low > min(candle.open, candle.close) or candle.volume < 0:  # fmt: skip
            raise BacktestError("The price history holds a candle whose prices contradict each other.")  # fmt: skip
        out.append(Bar(start, candle.open, candle.high, candle.low, candle.close, candle.volume))
    return out


@dataclass(slots=True)
class Adjusted:
    """The splits and bonus issues a run's prices were restated for."""

    hashes: dict[str, str]
    """Per instrument that has any: the data service's hash of the actions applied."""
    action_ids: list[str]


@dataclass(frozen=True, slots=True)
class MonitoringRun:
    """A test repeated on the newest prices, to see whether an earlier result still holds.

    It is deliberately not a backtest record. It is stored nowhere among a strategy's
    backtests, so it cannot count as an attempt at tuning, cannot mark a version validated
    and cannot be shown as evidence for an approval. Whoever asked keeps what they need of
    it; the hashes make the run repeatable.
    """

    of_backtest_id: str
    strategy_version_id: str
    spec_hash: str
    tested_from: datetime
    tested_to: datetime
    assessment: models.BacktestAssessment
    in_sample: models.BacktestMetrics
    out_of_sample: models.BacktestMetrics | None
    dataset_hash: str
    fingerprint: str
    result_hash: str
    data_source: models.DataSource
    corporate_action_ids: list[str]
    engine_version: str
    cost_model_version: str
    checked_at: datetime
    simulated: bool = True


class BacktestService:
    def __init__(
        self,
        store: ResearchStore,
        strategies: StrategyService,
        market: MarketData,
        *,
        clock: Callable[[], datetime] = _utc_now,
        workers: int = 2,
        service_token: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        # This service's own token for a tenant. Only a monitoring run reads prices with it.
        self._service_token = service_token
        self._store = store
        self._strategies = strategies
        self._market = market
        self._clock = clock
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="backtest")
        self._sequence = 0

    def cost_models(self, principal: Principal) -> models.CostModelList:
        require_read(principal)
        return models.CostModelList(items=[model.to_contract() for model in COST_MODELS.values()])

    # -- accept -------------------------------------------------------------------------

    async def create(
        self, principal: Principal, token: str, body: models.BacktestRequest, key: str
    ) -> tuple[models.Backtest, bool]:
        """Check and queue a backtest. The flag is False when the key was seen before."""
        require_write(principal)
        tenant = principal.tenant_id
        digest = request_hash("createBacktest", body.to_wire())
        try:
            existing = await self._store.seen(tenant, key, digest)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        if existing:
            return await self.get(principal, existing), False

        strategy, version, spec = await self._strategies.version(
            principal, body.strategy_version_id
        )
        if spec.kind is models.StrategyKind.ARBITRAGE:
            raise ApiError.validation(NOT_ON_CANDLES)
        cost = get_cost_model(body.cost_model_version)
        if cost is None:
            raise ApiError.validation(
                f"Unknown cost model. Choose one of: {', '.join(sorted(COST_MODELS))}."
            )
        now = self._clock()
        start, end = body.from_.astimezone(UTC), body.to.astimezone(UTC)
        if end <= start:
            raise ApiError.validation("'to' must be after 'from'.")
        if end > now:
            raise ApiError.validation("'to' is in the future. A backtest reads history only.")
        if body.initial_capital.amount <= 0:
            raise ApiError.validation("The starting capital must be above zero.")
        if len(set(body.instrument_ids)) != len(body.instrument_ids) or len(body.instrument_ids) > MAX_INSTRUMENTS:  # fmt: skip
            raise ApiError.validation(f"Give 1 to {MAX_INSTRUMENTS} different instruments.")
        if spec.contracts is not None and len(body.instrument_ids) != 1:
            raise ApiError.validation("A strategy in futures or options reads exactly one instrument.")  # fmt: skip
        walk_forward = body.mode.value == "WALK_FORWARD"
        if walk_forward and body.walk_forward_folds is None:
            raise ApiError.validation("A walk-forward test needs walk_forward_folds.")
        if not walk_forward and body.walk_forward_folds is not None:
            raise ApiError.validation("walk_forward_folds belongs to a walk-forward test only.")
        interval = spec.interval  # the candle size is part of the strategy
        estimate = int((end - start).total_seconds()) // _SECONDS[interval.value] * len(body.instrument_ids)  # fmt: skip
        if estimate > MAX_BARS or planned_work(spec, body.mode.value, body.walk_forward_folds, estimate) > MAX_WORK * 4:  # fmt: skip
            raise ApiError.validation("The test is too large. Use larger candles, a shorter period, fewer folds or fewer tunable values.")  # fmt: skip

        # The locked held-out period: nothing at or after it is read, by this or any later run.
        lock = strategy.holdout_from
        if body.holdout_from is not None:
            if body.holdout_from.astimezone(UTC) <= start:
                raise ApiError.validation("holdout_from must be after 'from'.")
            lock = await self._strategies.lock_holdout(tenant, strategy.strategy_id, body.holdout_from.astimezone(UTC))  # fmt: skip
        effective_to = min(end, lock.astimezone(UTC)) if lock is not None else end
        if effective_to <= start:
            raise ApiError.validation("The whole period lies inside the locked held-out data of this strategy.")  # fmt: skip

        currency = body.initial_capital.currency
        restricted: list[str | None] = []
        for instrument_id in body.instrument_ids:
            instrument = await self._market.instrument(token, instrument_id)
            restricted.append(sharing.restricted_source(instrument.data_source.value, instrument.venue))  # fmt: skip
            if (
                reason := outside(spec.goal, instrument.asset_class, instrument.symbol)
            ) is not None:
                raise ApiError.validation(reason)
            if instrument.quote_currency != currency:
                raise ApiError.validation(f"{instrument.symbol} is priced in {instrument.quote_currency}, not {currency}.")  # fmt: skip
            charged = _traded(spec) or instrument.asset_class
            if not cost.accepts(charged, currency):
                raise ApiError.validation(f"Cost model {cost.version} does not cover {instrument.symbol}." if spec.contracts is None else f"Cost model {cost.version} does not cover what this strategy trades. Use {_CONTRACT_COSTS[spec.contracts.kind]}.")  # fmt: skip

        earlier = await self._store.list_backtests(tenant, strategy.strategy_id)
        everything = [
            await self._settle(tenant, b) for b in await self._store.list_backtests(tenant)
        ]
        active = [b for b in everything if b.status.value in _ACTIVE]
        if len(active) >= MAX_ACTIVE_PER_TENANT:
            raise ApiError.rate_limited(30)
        backtest = models.Backtest(
            backtest_id=new_id("backtest"),
            status="QUEUED",
            request=body,
            attempts_before_this=len(earlier),
            strategy_id=strategy.strategy_id,
            spec_hash=version.spec_hash,
            engine_version=ENGINE_VERSION,
            interval=interval,
            effective_to=effective_to,
            cost_model=cost.to_contract(),
            folds=[],
            sharing_notice=sharing.notice(restricted),
            created_at=now,
            simulated=True,
        )
        await self._store.put_backtest(tenant, backtest)
        await self._store.remember(tenant, key, digest, backtest.backtest_id)
        return backtest, True

    # -- run ----------------------------------------------------------------------------

    async def run_job(self, principal: Principal, token: str, backtest_id: str) -> None:
        tenant = principal.tenant_id
        backtest = await self._store.get_backtest(tenant, backtest_id)
        if backtest is None or backtest.status.value != "QUEUED":
            return
        backtest.status = type(backtest.status)("RUNNING")
        await self._store.put_backtest(tenant, backtest)
        curve = None
        try:
            outcome, data_hash, print_, source, actions = await self._simulate(tenant, token, backtest)  # fmt: skip
        except (BacktestError, ApiError) as error:
            backtest.status = type(backtest.status)("FAILED")
            backtest.failure_reason = (error.detail or error.title) if isinstance(error, ApiError) else str(error)  # fmt: skip
        except Exception:
            log.exception("backtest failed", extra={"fields": {"backtest_id": backtest_id}})
            backtest.status = type(backtest.status)("FAILED")
            backtest.failure_reason = "The backtest stopped on an internal error, which was logged."
        else:
            backtest.status = type(backtest.status)("SUCCEEDED")
            backtest.dataset_hash = data_hash
            backtest.price_adjustment = models.PriceAdjustmentMode.SPLITS
            backtest.corporate_action_ids = actions
            backtest.fingerprint = print_
            backtest.data_source = source
            backtest.in_sample = outcome.in_sample
            backtest.out_of_sample = outcome.out_of_sample
            backtest.folds = outcome.folds
            backtest.assessment = outcome.assessment
            backtest.result_hash = outcome.result_hash(print_)
            backtest.equity_curve_url = f"/v1/backtests/{backtest_id}/equity-curve"
            curve = {
                "segment": outcome.segment, "points": outcome.points, "fills": outcome.fills,
                "trades": outcome.trades,
            }  # fmt: skip
        backtest.finished_at = self._clock()
        self._sequence += 1
        event = new_event("backtest.completed/v1", backtest, producer=SERVICE, correlation_id=backtest_id,
                          sequence=self._sequence, tenant_id=tenant, event_time=backtest.finished_at)  # fmt: skip
        # The result and the event that announces it are stored together.
        await self._store.put_backtest(tenant, backtest, curve, event)
        if backtest.assessment is not None and backtest.assessment.verdict is models.BacktestVerdict.PASSES_RESEARCH_GATE:  # fmt: skip
            assert backtest.strategy_id is not None
            await self._strategies.mark_validated(tenant, backtest.strategy_id, backtest.request.strategy_version_id)  # fmt: skip

    async def monitor(self, tenant_id: str, backtest_id: str) -> MonitoringRun:
        """Repeat a finished backtest on the newest prices and return what it shows.

        The same version, instruments, mode, folds, seed, cost model and length of period,
        with the period ending at the last closed candle. Nobody is signed in when this
        runs, so prices are read with this service's own identity; the data service decides
        what that identity may see. Nothing is stored and no event is published: see
        ``MonitoringRun``. Raises when the run cannot be made; the caller then knows
        nothing new and must not read that as a pass or as a failure.
        """
        if self._service_token is None:
            raise ApiError.dependency_unavailable("The research service's own identity")
        source = await self._store.get_backtest(tenant_id, backtest_id)
        if source is None:
            raise ApiError.not_found("Backtest")
        if source.status.value != "SUCCEEDED":
            raise ApiError.conflict("Only a backtest that finished can be repeated.")
        request = source.request
        strategy, version, spec = await self._strategies.version_of(tenant_id, request.strategy_version_id)  # fmt: skip
        cost = get_cost_model(request.cost_model_version)
        if cost is None:
            raise ApiError.conflict("The cost model of this backtest no longer exists.")
        now = self._clock().astimezone(UTC)
        seconds = _SECONDS[spec.interval.value]
        end = datetime.fromtimestamp(int(now.timestamp()) // seconds * seconds, UTC)
        start = end - (request.to - request.from_)
        # The locked held-out period stays unread, by this run as by every other.
        lock = strategy.holdout_from
        if lock is not None and lock.astimezone(UTC) < end:
            raise ApiError.conflict(
                "The newest prices lie inside the locked held-out data of this strategy, "
                "so the test cannot be repeated on them."
            )
        # Never written to the store: only the shape the simulation reads.
        run = models.Backtest(
            backtest_id=new_id("backtest"),
            status="RUNNING",
            request=request.model_copy(update={"from_": start, "to": end, "holdout_from": None}),
            strategy_id=strategy.strategy_id,
            spec_hash=version.spec_hash,
            engine_version=ENGINE_VERSION,
            interval=spec.interval,
            effective_to=end,
            cost_model=cost.to_contract(),
            folds=[],
            created_at=now,
            simulated=True,
        )
        token = await self._service_token(tenant_id)
        try:
            outcome, data_hash, print_, data_source, actions = await self._simulate(
                tenant_id, token, run, newest_within=max(NEWEST_WITHIN, timedelta(seconds=seconds * 5))
            )  # fmt: skip
        except BacktestError as error:
            raise ApiError.conflict(str(error)) from None
        return MonitoringRun(
            of_backtest_id=backtest_id,
            strategy_version_id=request.strategy_version_id,
            spec_hash=version.spec_hash,
            tested_from=start,
            tested_to=end,
            assessment=outcome.assessment,
            in_sample=outcome.in_sample,
            out_of_sample=outcome.out_of_sample,
            dataset_hash=data_hash,
            fingerprint=print_,
            result_hash=outcome.result_hash(print_),
            data_source=data_source,
            corporate_action_ids=actions,
            engine_version=ENGINE_VERSION,
            cost_model_version=cost.version,
            checked_at=now,
        )

    async def _simulate(
        self, tenant_id: str, token: str, backtest: models.Backtest, *,
        newest_within: timedelta | None = None,
    ) -> tuple[Outcome, str, str, models.DataSource, list[str]]:  # fmt: skip
        request = backtest.request
        _, version, spec = await self._strategies.version_of(tenant_id, request.strategy_version_id)  # fmt: skip
        await self._strategies.require_signed(tenant_id, version)
        cost = get_cost_model(request.cost_model_version)
        assert cost is not None and backtest.interval is not None and backtest.effective_to is not None  # fmt: skip
        start, end = request.from_.astimezone(UTC), backtest.effective_to.astimezone(UTC)
        rules, bars, sources, adjusted = await self.load(token, request.instrument_ids, backtest.interval, start, end)  # fmt: skip
        if newest_within is not None and any(
            series[-1].start < end - newest_within for series in bars.values()
        ):
            raise BacktestError("The price history of one of the instruments stops before the newest prices.")  # fmt: skip
        contracts = await self.contract_market(token, spec, bars, start, end)
        total = sum(len(series) for series in bars.values())
        if planned_work(spec, request.mode.value, request.walk_forward_folds, total) > MAX_WORK:
            raise BacktestError("The test is too large. Use larger candles, a shorter period, fewer folds or fewer tunable values.")  # fmt: skip
        inputs = Inputs(
            spec=spec, rules=rules, bars=bars, currency=request.initial_capital.currency,
            initial_capital=request.initial_capital.amount, cost=cost, mode=request.mode.value,
            folds=request.walk_forward_folds, seed=request.seed or 0, start=start, end=end,
            contracts=contracts,
        )  # fmt: skip
        data_hash = dataset_hash(bars, backtest.interval.value, sources, adjusted.hashes)
        print_ = self._fingerprint(version.spec_hash, data_hash, backtest, cost, contracts)
        outcome = await asyncio.get_running_loop().run_in_executor(self._pool, run_backtest, inputs)
        # One label for the run: synthetic if any price was synthetic.
        seen = sorted(set(sources.values()))
        # The prices of a contract come from a formula, also when the underlying's are real.
        label = "SYNTHETIC" if "SYNTHETIC" in seen or contracts is not None else seen[0]
        return outcome, data_hash, print_, models.DataSource(label), adjusted.action_ids

    async def load(
        self, token: str, instrument_ids: Sequence[str], interval: models.CandleInterval,
        start: datetime, end: datetime,
    ) -> tuple[dict[str, InstrumentRules], dict[str, list[Bar]], dict[str, str], Adjusted]:  # fmt: skip
        """Trading rules, bars, the source of the bars and the splits and bonus issues the
        bars were restated for, for each instrument."""
        adjusted = Adjusted({}, [])
        rules: dict[str, InstrumentRules] = {}
        bars: dict[str, list[Bar]] = {}
        sources: dict[str, str] = {}
        for instrument_id in instrument_ids:
            rules[instrument_id] = rules_of(await self._market.instrument(token, instrument_id))
            history = await self._market.adjusted_history(
                token, instrument_id, interval, start, end
            )
            source, candles = history.source, history.candles
            if history.corporate_action_ids:
                adjusted.hashes[instrument_id] = history.adjustment_hash
                adjusted.action_ids.extend(history.corporate_action_ids)
            # Whatever the source sent, nothing outside the allowed period goes any further.
            bars[instrument_id] = _bars([c for c in candles if start <= c.start.astimezone(UTC) < end])  # fmt: skip
            sources[instrument_id] = source.value
            if not bars[instrument_id]:
                raise BacktestError("There is no price history for one of the instruments in this period.")  # fmt: skip
        return rules, bars, sources, adjusted

    async def contract_market(
        self, token: str, spec: StrategySpec, prices: Mapping[str, Sequence[Bar]],
        start: datetime, end: datetime,
    ) -> ContractMarket | None:  # fmt: skip
        """The contracts a strategy in futures or options can trade in this period."""
        traded = _traded(spec)
        if traded is None:
            return None
        [(underlying_id, bars)] = prices.items()
        underlying = await self._market.instrument(token, underlying_id)
        found = await self._market.contracts(token, underlying_id, traded)
        listed = [
            c for c in (found.listed if found is not None else [])
            if c.expiry is not None and c.listed_at is not None
            and c.expiry > start and c.listed_at < end
        ]  # fmt: skip
        if found is None or not listed:
            raise BacktestError(f"There are no simulated futures or options on {underlying.symbol} in this period.")  # fmt: skip
        baseline = get_cost_model(BASELINE_COST)
        assert baseline is not None
        return ContractMarket(
            listed=tuple(sorted(listed, key=lambda c: c.instrument_id)),
            volatility=found.volatility,
            ends=candle_ends(
                underlying.calendar, timedelta(seconds=_SECONDS[spec.interval.value]), bars
            ),
            baseline_cost=baseline,
        )

    async def in_pool[T](self, work: Callable[[], T]) -> T:
        """Run ``work`` in turn with the backtests, off the event loop."""
        return await asyncio.get_running_loop().run_in_executor(self._pool, work)

    @staticmethod
    def _fingerprint(spec_digest: str, data_hash: str, backtest: models.Backtest, cost: CostModel, contracts: ContractMarket | None) -> str:  # fmt: skip
        request = backtest.request
        assert backtest.interval is not None and backtest.effective_to is not None
        return fingerprint(
            spec_hash=spec_digest,
            data_hash=data_hash,
            settings={
                "instrument_ids": list(request.instrument_ids),
                "from": request.from_.astimezone(UTC).isoformat(),
                "to": backtest.effective_to.astimezone(UTC).isoformat(),
                "initial_capital": request.initial_capital,
                "mode": request.mode.value,
                "walk_forward_folds": request.walk_forward_folds,
                "seed": request.seed or 0,
                "interval": backtest.interval.value,
                **({"contracts": contracts.terms()} if contracts is not None else {}),
            },
            cost_model_hash=cost.to_contract().model_hash,
        )

    # -- read ---------------------------------------------------------------------------

    async def get(self, principal: Principal, backtest_id: str) -> models.Backtest:
        require_read(principal)
        backtest = await self._store.get_backtest(principal.tenant_id, backtest_id)
        if backtest is None:
            raise ApiError.not_found("Backtest")
        return await self._settle(principal.tenant_id, backtest)

    async def _settle(self, tenant: str, backtest: models.Backtest) -> models.Backtest:
        """Close a run that was cut off. Nothing will finish it, and left as it is it would
        count against the tenant's running tests for ever."""
        backtest.sharing_notice = marks.line(backtest)
        if backtest.status.value not in _ACTIVE:
            return backtest
        now = self._clock()
        if now - backtest.created_at < STALE_AFTER:
            return backtest
        backtest.status = type(backtest.status)("FAILED")
        backtest.failure_reason = "The backtest was interrupted before it finished. Start it again."
        backtest.finished_at = now
        await self._store.put_backtest(tenant, backtest)
        return backtest

    async def list(
        self, principal: Principal, strategy_id: str | None, cursor: str | None, limit: int
    ) -> models.BacktestPage:
        require_read(principal)
        found = [
            await self._settle(principal.tenant_id, b)
            for b in await self._store.list_backtests(principal.tenant_id, strategy_id)
        ]
        items, following = page(found, [b.backtest_id for b in found], cursor, limit)
        return models.BacktestPage(items=items, next_cursor=following, simulated=True)

    async def equity_curve(self, principal: Principal, backtest_id: str) -> models.BacktestEquityCurve:  # fmt: skip
        backtest = await self.get(principal, backtest_id)
        curve = await self._store.get_curve(principal.tenant_id, backtest_id)
        if curve is None:
            raise ApiError.conflict("The backtest has no result yet.")
        points: list[models.EquityPoint] = curve["points"]
        if len(points) > MAX_POINTS:
            # Thin the curve evenly for display, always keeping the first and the last point.
            stride = Decimal(len(points) - 1) / Decimal(MAX_POINTS - 1)
            points = [points[int(stride * n)] for n in range(MAX_POINTS - 1)] + [points[-1]]
        fills: list[models.BacktestFill] = curve["fills"]
        return models.BacktestEquityCurve(
            backtest_id=backtest_id,
            currency=backtest.request.initial_capital.currency,
            segment=curve["segment"],
            points=points,
            fills=fills[:MAX_FILLS],
            fills_truncated=len(fills) > MAX_FILLS,
            sharing_notice=backtest.sharing_notice,
            simulated=True,
        )

    async def trades(self, principal: Principal, backtest_id: str) -> models.BacktestTrades:
        backtest = await self.get(principal, backtest_id)
        found = await self._trades_of(principal.tenant_id, backtest)
        if found is None:
            raise ApiError.conflict("The backtest has no result yet.")
        if len(found.trades) > MAX_TRADES:
            found.trades, found.trades_truncated = found.trades[:MAX_TRADES], True
        return found

    async def trade_evidence(
        self, tenant_id: str, strategy_version_id: str
    ) -> models.BacktestTrades | None:
        """Every trade of the newest walk-forward run of ``strategy_version_id`` that passed
        the research gate, or None when no run has. For code inside this service that needs
        tested evidence; a caller cannot supply or alter any of it."""
        found = await self._store.find_version(tenant_id, strategy_version_id)
        if found is None:
            return None
        for backtest in await self._store.list_backtests(tenant_id, found[0].strategy_id):
            if (
                backtest.request.strategy_version_id == strategy_version_id
                and backtest.status.value == "SUCCEEDED"
                and backtest.out_of_sample is not None
                and backtest.assessment is not None
                and backtest.assessment.verdict is models.BacktestVerdict.PASSES_RESEARCH_GATE
            ):
                return await self._trades_of(tenant_id, backtest)
        return None

    async def _trades_of(self, tenant: str, backtest: models.Backtest) -> models.BacktestTrades | None:  # fmt: skip
        curve = await self._store.get_curve(tenant, backtest.backtest_id)
        if curve is None:
            return None
        assessment = backtest.assessment
        return models.BacktestTrades(
            backtest_id=backtest.backtest_id,
            strategy_version_id=backtest.request.strategy_version_id,
            currency=backtest.request.initial_capital.currency,
            interval=backtest.interval,
            dataset_hash=backtest.dataset_hash,
            price_adjustment=backtest.price_adjustment,
            corporate_action_ids=backtest.corporate_action_ids,
            gate_version=assessment.gate_version if assessment else None,
            verdict=assessment.verdict if assessment else None,
            # A run stored before trades were kept has none.
            trades=list(curve.get("trades", [])),
            trades_truncated=False,
            sharing_notice=marks.line(backtest),
            simulated=True,
        )
