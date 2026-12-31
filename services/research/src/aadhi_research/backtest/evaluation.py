"""Locked evaluations: one look at held-out data, under a plan fixed beforehand.

Version 3.0 sections 8.2 and 25.1. A backtest may be repeated until it looks good. An
evaluation may not. Its plan (which version, which period, which baseline, which figure
decides, how many days at least) is registered and hashed before anything is run, and then:

* the period must be data that no backtest of the strategy has read, and from then on no
  backtest of the strategy can read it;
* the instruments, the capital and the cost model are those of the version's newest
  successful backtest, so they cannot be picked to suit the held-out data;
* the specification runs once, exactly as frozen. Nothing is tuned;
* the pass criteria below are fixed and carry a version;
* every evaluation is kept and listed, also the failed ones, and each records how many
  were registered before it for the same strategy.

Meeting every criterion gives ``AWAITING_SIGN_OFF``, never ``PASSED``: a second person
confirms in phase 2. It says the evidence held up once. It does not say the strategy is
or will be profitable.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from aadhi_research import marks
from aadhi_research.backtest import ENGINE_VERSION
from aadhi_research.backtest.confined import run_evaluation
from aadhi_research.backtest.costs import get_cost_model
from aadhi_research.backtest.runner import BacktestError, Inputs, dataset_hash
from aadhi_research.backtest.service import _SECONDS, NOT_ON_CANDLES, BacktestService
from aadhi_research.strategy.access import page, request_hash, require_read, require_write
from aadhi_research.strategy.builtin import build_strategy
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.store import IdempotencyMismatch, ResearchStore

__all__ = ["METRICS", "RULES_VERSION", "EvaluationService", "judge"]

log = logging.getLogger("aadhi.research.evaluation")

RULES_VERSION: Final = "evaluation-rules@1"
METRICS: Final = ("NET_RETURN", "SHARPE")
_ZERO = Decimal(0)
_TEXT: Final = {
    "TOO_SHORT": "The held-out period held fewer days of prices than the plan asked for.",
    "UNMEASURABLE": "The deciding figure could not be worked out on this period.",
    "NOT_PROFITABLE_AFTER_COSTS": "After costs the strategy did not make money on the held-out data.",
    "BASELINE_STRONGER": "The baseline did at least as well on the deciding figure.",
    "COST_FRAGILE": "The result turns into a loss when costs are doubled.",
}  # fmt: skip
_MET: Final = "Every criterion fixed beforehand was met on the held-out data. A second person has yet to confirm, and this is not a forecast of future results."  # fmt: skip


def judge(
    protocol: models.ExperimentProtocol, figures: models.BacktestMetrics, days: int
) -> tuple[list[str], Decimal | None, Decimal | None]:
    """The criteria that were not met, the strategy's figure and the baseline's."""
    against_market = protocol.baseline.value == "BUY_AND_HOLD"
    if protocol.primary_metric == "SHARPE":
        value = figures.sharpe
        baseline = (figures.benchmark_sharpe or _ZERO) if against_market else _ZERO
    else:
        value = figures.return_pct
        baseline = (figures.benchmark_return_pct or _ZERO) if against_market else _ZERO
    reasons = []
    if days < protocol.min_days:
        reasons.append("TOO_SHORT")
    if value is None:
        reasons.append("UNMEASURABLE")
    if figures.net_pnl.amount <= 0:
        reasons.append("NOT_PROFITABLE_AFTER_COSTS")
    if value is not None and value <= baseline:
        reasons.append("BASELINE_STRONGER")
    if figures.stressed_net_pnl is None or figures.stressed_net_pnl.amount <= 0:
        reasons.append("COST_FRAGILE")
    return reasons, value, baseline


class EvaluationService:
    def __init__(
        self,
        store: ResearchStore,
        strategies: StrategyService,
        backtests: BacktestService,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._strategies = strategies
        self._backtests = backtests
        self._clock = clock

    async def create(
        self, principal: Principal, body: models.ExperimentProtocol, key: str
    ) -> tuple[models.ExperimentResult, bool]:
        """Register the plan and lock the period. The flag is False for a repeated key."""
        require_write(principal)
        tenant = principal.tenant_id
        wire = body.to_wire()
        digest = request_hash("createEvaluation", wire)
        try:
            existing = await self._store.seen(tenant, key, digest)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        if existing:
            return await self.get(principal, existing), False

        strategy, version, spec = await self._strategies.version(principal, body.strategy_version_id)  # fmt: skip
        if spec.kind is models.StrategyKind.ARBITRAGE:
            raise ApiError.validation(NOT_ON_CANDLES)
        if body.primary_metric not in METRICS:
            raise ApiError.validation(f"primary_metric must be one of: {', '.join(METRICS)}.")
        start, end = body.holdout_from.astimezone(UTC), body.holdout_to.astimezone(UTC)
        now = self._clock()
        if end <= start:
            raise ApiError.validation("holdout_to must be after holdout_from.")
        if end > now:
            raise ApiError.validation("holdout_to is in the future. An evaluation reads history only.")  # fmt: skip
        if end - start < timedelta(days=body.min_days):
            raise ApiError.validation("The held-out period is shorter than min_days.")

        runs = await self._store.list_backtests(tenant, strategy.strategy_id)
        for run in runs:
            if run.effective_to is not None and run.effective_to.astimezone(UTC) > start:
                raise ApiError.conflict(
                    f"Backtest {run.backtest_id} of this strategy already read prices from this "
                    "period, so it is not held-out data. Choose a period after every backtest."
                )
        settings = next(
            (
                run for run in runs
                if run.request.strategy_version_id == body.strategy_version_id
                and run.status.value == "SUCCEEDED"
            ),
            None,
        )  # fmt: skip
        if settings is None:
            raise ApiError.conflict(
                "Backtest this strategy version first. The evaluation reuses the instruments, "
                "capital and cost model of its newest successful backtest."
            )
        earlier = await self._store.list_evaluations(tenant, strategy.strategy_id)
        for other in earlier:
            if (
                other.protocol.strategy_version_id != body.strategy_version_id
                and other.protocol.holdout_from.astimezone(UTC) < end
                and other.protocol.holdout_to.astimezone(UTC) > start
            ):
                raise ApiError.conflict(
                    f"Evaluation {other.evaluation_id} already judged another version of this "
                    "strategy on this period. Choosing between versions on held-out data makes "
                    "it tuning data. Choose a later period."
                )

        # From here on no backtest of the strategy reads the period.
        await self._strategies.lock_holdout(tenant, strategy.strategy_id, start)
        evaluation = models.ExperimentResult(
            evaluation_id=new_id("evaluation"),
            protocol=body,
            protocol_hash=sha256_hex(wire),
            status="REGISTERED",
            strategy_id=strategy.strategy_id,
            spec_hash=version.spec_hash,
            registered_by=principal.subject,
            registered_at=now,
            rules_version=RULES_VERSION,
            settings_from_backtest_id=settings.backtest_id,
            instrument_ids=list(settings.request.instrument_ids),
            initial_capital=settings.request.initial_capital,
            cost_model_version=settings.request.cost_model_version,
            earlier_evaluations=len(earlier),
            reasons=[],
            sharing_notice=marks.line(settings),
            engine_version=ENGINE_VERSION,
            simulated=True,
        )
        await self._store.put_evaluation(tenant, evaluation)
        await self._store.remember(tenant, key, digest, evaluation.evaluation_id)
        return evaluation, True

    async def run_job(self, principal: Principal, token: str, evaluation_id: str) -> None:
        tenant = principal.tenant_id
        evaluation = await self._store.get_evaluation(tenant, evaluation_id)
        if evaluation is None or evaluation.status.value != "REGISTERED":
            return
        status = type(evaluation.status)
        evaluation.status = status("RUNNING")
        await self._store.put_evaluation(tenant, evaluation)
        try:
            await self._run(principal, token, evaluation)
        except (BacktestError, ApiError) as error:
            reason = (error.detail or error.title) if isinstance(error, ApiError) else str(error)
            evaluation.status, evaluation.reasons = status("FAILED"), ["COULD_NOT_RUN"]
            evaluation.plain_reason = reason
        except Exception:
            log.exception("evaluation failed", extra={"fields": {"evaluation_id": evaluation_id}})
            evaluation.status, evaluation.reasons = status("FAILED"), ["COULD_NOT_RUN"]
            evaluation.plain_reason = "The evaluation stopped on an internal error, which was logged."  # fmt: skip
        evaluation.finished_at = self._clock()
        await self._store.put_evaluation(tenant, evaluation)

    async def _run(self, principal: Principal, token: str, evaluation: models.ExperimentResult) -> None:  # fmt: skip
        protocol = evaluation.protocol
        _, version, spec = await self._strategies.version(principal, protocol.strategy_version_id)
        await self._strategies.require_signed(principal.tenant_id, version)
        assert evaluation.initial_capital is not None and evaluation.instrument_ids is not None
        cost = get_cost_model(evaluation.cost_model_version or "")
        if cost is None or version.spec_hash != evaluation.spec_hash:
            raise BacktestError("The settings this evaluation was registered with no longer exist.")
        start, end = protocol.holdout_from.astimezone(UTC), protocol.holdout_to.astimezone(UTC)
        # Enough earlier history for the slowest indicator, with room for closed days.
        slowest = max(
            (s.period for s in build_strategy(spec, evaluation.instrument_ids).indicators.values()),
            default=1,
        )
        candle = timedelta(seconds=_SECONDS[spec.interval.value])
        history = start - candle * (slowest * 3 + 10) * 2 - timedelta(days=7)
        rules, bars, sources, adjusted = await self._backtests.load(
            token, evaluation.instrument_ids, spec.interval, history, end
        )
        contracts = await self._backtests.contract_market(token, spec, bars, history, end)
        inputs = Inputs(
            spec=spec, rules=rules, bars=bars, currency=evaluation.initial_capital.currency,
            initial_capital=evaluation.initial_capital.amount, cost=cost, mode="SINGLE",
            folds=None, seed=0, start=history, end=end, contracts=contracts,
        )  # fmt: skip
        against_market = protocol.baseline.value == "BUY_AND_HOLD"
        figures = await self._backtests.in_pool(
            lambda: run_evaluation(inputs, start, buy_and_hold=against_market)
        )
        dates = {b.start.date() for series in bars.values() for b in series if b.start >= start}
        days = (max(dates) - min(dates)).days + 1 if dates else 0
        reasons, value, baseline = judge(protocol, figures, days)
        seen = sorted(set(sources.values()))
        evaluation.metrics = figures
        evaluation.days_tested = days
        evaluation.primary_value, evaluation.baseline_value = value, baseline
        evaluation.reasons = reasons
        evaluation.plain_reason = " ".join(_TEXT[r] for r in reasons) if reasons else _MET
        evaluation.dataset_hash = dataset_hash(bars, spec.interval.value, sources, adjusted.hashes)
        evaluation.price_adjustment = models.PriceAdjustmentMode.SPLITS
        evaluation.corporate_action_ids = adjusted.action_ids
        evaluation.data_source = models.DataSource(
            "SYNTHETIC" if "SYNTHETIC" in seen or contracts is not None else seen[0]
        )
        evaluation.result_hash = sha256_hex(
            {
                "protocol_hash": evaluation.protocol_hash,
                "spec_hash": evaluation.spec_hash,
                "dataset_hash": evaluation.dataset_hash,
                "metrics": figures,
                "reasons": reasons,
                "rules_version": RULES_VERSION,
                "engine_version": ENGINE_VERSION,
                **({"contracts": contracts.terms()} if contracts is not None else {}),
            }
        )
        evaluation.status = type(evaluation.status)("FAILED" if reasons else "AWAITING_SIGN_OFF")

    async def get(self, principal: Principal, evaluation_id: str) -> models.ExperimentResult:
        require_read(principal)
        found = await self._store.get_evaluation(principal.tenant_id, evaluation_id)
        if found is None:
            raise ApiError.not_found("Evaluation")
        found.sharing_notice = marks.line(found)
        return found

    async def list(
        self, principal: Principal, strategy_id: str | None, cursor: str | None, limit: int
    ) -> models.ExperimentResultPage:
        require_read(principal)
        found = await self._store.list_evaluations(principal.tenant_id, strategy_id)
        for evaluation in found:
            evaluation.sharing_notice = marks.line(evaluation)
        items, following = page(found, [e.evaluation_id for e in found], cursor, limit)
        return models.ExperimentResultPage(items=items, next_cursor=following, simulated=True)
