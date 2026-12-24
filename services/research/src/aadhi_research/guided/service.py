"""A guided start from request to outcome.

Accepting a plan sets the limits, saves one strategy version per candidate through the
strategy registry and stores the plan. The tests then run one after another through the
backtest service, each a walk-forward test with the person's amount, and the plan is
decided once by the fixed rules. Nothing here approves a version, proposes a mandate or
creates a bot: those stay the person's own steps.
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
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from aadhi_research.backtest.service import BacktestService
from aadhi_research.guided import rules
from aadhi_research.guided.ports import (
    CannotMonitor,
    GuidedStore,
    InstrumentFinder,
    Monitor,
)
from aadhi_research.strategy.access import request_hash, require_read, require_write
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.spec import parse_spec, spec_hash
from aadhi_research.strategy.store import IdempotencyMismatch, ResearchStore

__all__ = ["STALE_AFTER", "GuidedStartService"]

log = logging.getLogger("aadhi.research.guided")

# The tests of a plan take seconds. A plan still testing after this long was cut off, for
# example by a restart, and is shown as failed.
STALE_AFTER: Final = timedelta(minutes=30)
_CUT_OFF: Final = "The tests were cut off before they finished. Start the guided start again."
_NONE: Final = (
    "No strategy passed. {tried} were tested with your amount on past prices, after costs, and "
    "none passed every check, so none is suggested. The result of each is shown."
)
_SUGGESTED: Final = (
    "{tried} strategies were tested with your amount on past prices, after costs. '{title}' on "
    "{symbol} passed the research check and fell least in its test, within the loss you accept. "
    "It is suggested for a run with simulated money. That is not a forecast of profit."
)
_NOTHING_TESTED: Final = "No strategy could be tested, so none is suggested."
_ADVICE: Final = (
    " This check is advice on top of the bot's loss limit and the risk checks, which stop it "
    "in any case. It can be late."
)
_WATCHING: Final = (
    "The test that made this strategy the suggestion is repeated on newer prices once a day. "
    "If it no longer passes, the bot is stopped, its open orders are cancelled and what it "
    "holds is kept; only you can start it again." + _ADVICE
)
_NOT_WATCHED: Final = (
    "This is a practice run. Its rules did not pass their test, so there is no reason to "
    "watch for. The bot's loss limit and the risk checks are what stop it."
)
_ENDED: Final = (
    " The bot is being stopped: its open orders are cancelled and what it holds is kept. "
    "Only you can start it again."
)
SERVICE: Final = "research"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _sub_key(key: str, *parts: str) -> str:
    """A key of its own for each step a plan takes, so that a repeat repeats nothing."""
    return "guided-" + sha256_hex({"key": key, "parts": list(parts)})[:48]


def _with(plan: models.GuidedStartPlan, **changes: object) -> models.GuidedStartPlan:
    return models.GuidedStartPlan.model_validate({**plan.model_dump(by_alias=True), **changes})


def _watch_with(watch: models.GuidedStartWatch, **changes: object) -> models.GuidedStartWatch:
    return models.GuidedStartWatch.model_validate({**watch.model_dump(by_alias=True), **changes})


class GuidedStartService:
    def __init__(
        self,
        plans: GuidedStore,
        requests: ResearchStore,
        strategies: StrategyService,
        backtests: BacktestService,
        instruments: InstrumentFinder,
        *,
        monitor: Monitor | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        # The backtest service repeats a test with its own identity; a test may stand in.
        self._monitor: Monitor = monitor or backtests
        self._plans = plans
        self._requests = requests
        self._strategies = strategies
        self._backtests = backtests
        self._instruments = instruments
        self._clock = clock

    # -- accept -------------------------------------------------------------------------

    def _check(self, body: models.GuidedStartRequest) -> None:
        amount, pct = body.amount, body.max_loss_pct
        if amount.currency != rules.CURRENCY:
            raise ApiError.validation(f"A guided start works in {rules.CURRENCY}.")
        if not 0 < amount.amount <= rules.MAX_AMOUNT:
            raise ApiError.validation(f"The amount must be above zero and at most {rules.MAX_AMOUNT}.")  # fmt: skip
        if not rules.MIN_LOSS_PCT <= pct <= rules.MAX_LOSS_PCT or pct != round(pct, 2):
            raise ApiError.validation(
                f"The loss you accept must be {rules.MIN_LOSS_PCT} to {rules.MAX_LOSS_PCT} percent, "
                "with at most two decimals."
            )

    async def create(
        self, principal: Principal, token: str, body: models.GuidedStartRequest, key: str
    ) -> tuple[models.GuidedStartPlan, bool]:
        """Accept a plan. The flag is False when the key was seen before."""
        require_write(principal)
        tenant = principal.tenant_id
        digest = request_hash("planGuidedStart", body.to_wire())
        try:
            existing = await self._requests.seen(tenant, key, digest)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        if existing:
            return await self.get(principal, existing), False
        self._check(body)
        limits = rules.limits(body.amount, body.max_loss_pct)
        if limits.loss_limit.amount <= 0 or limits.bot_capital.amount <= 0:
            # Risk refuses a permission whose loss limit is zero, so nothing could be started.
            raise ApiError.validation(
                "The amount is too small for this loss: the loss limit would be zero. "
                "Enter a larger amount or accept a larger loss."
            )
        candidates: list[models.GuidedStartCandidate] = []
        for market in rules.MARKETS:
            if body.market is not None and body.market is not market.market:
                continue
            instrument = await self._instruments.find(token, market.venue, market.symbol)
            if instrument is None or instrument.quote_currency != body.amount.currency:
                continue  # not offered to this caller
            for template_id in rules.TEMPLATE_IDS:
                candidates.append(
                    await self._candidate(principal, key, market, instrument, template_id, limits)
                )
        if not candidates:
            raise ApiError.unsupported("No market of the guided start is available to you now.")
        plan = models.GuidedStartPlan.model_validate(
            {
                "guided_start_id": new_id("guided_start"),
                "status": "TESTING",
                "request": body,
                "limits": limits,
                "rules_version": rules.RULES_VERSION,
                "candidates": candidates,
                "candidates_tried": len(candidates),
                "plain_reason": f"{len(candidates)} strategies are being tested with your amount.",
                "notes": list(rules.NOTES),
                "created_by": principal.subject,
                "created_at": self._clock(),
                "simulated": True,
            }
        )
        await self._plans.put(tenant, plan)
        await self._requests.remember(tenant, key, digest, plan.guided_start_id)
        return plan, True

    async def _candidate(
        self,
        principal: Principal,
        key: str,
        market: rules.MarketRule,
        instrument: models.Instrument,
        template_id: str,
        limits: models.GuidedStartLimits,
    ) -> models.GuidedStartCandidate:
        """Save the candidate's rules as a strategy version through the registry.

        A person's guided starts share one strategy per template and instrument. Rules that
        differ from its latest version are a new version; equal rules are that version, so
        every test of the same rules counts as a further attempt at them.
        """
        template = rules.template(template_id)
        raw = rules.candidate_spec(template_id, limits.stop_loss_pct)
        digest = spec_hash(parse_spec(raw, kind=template.kind))
        name = f"Guided start: {template.title.split(':')[0]} on {instrument.symbol}"[:80]
        candidate_id = f"{market.market.value}:{template_id}"
        mine = [
            s for s in await self._all_strategies(principal)
            if s.name == name and s.created_by == principal.subject and s.kind is template.kind
            and s.status.value not in ("SUSPENDED", "RETIRED")
        ]  # fmt: skip
        if mine:
            strategy = mine[0]
        else:
            strategy = await self._strategies.create(
                principal,
                models.StrategyCreate(
                    name=name, kind=template.kind, spec=raw,
                    description="Made by the guided start from a template. " + template.description,
                ),
                _sub_key(key, candidate_id, "strategy"),
            )  # fmt: skip
        if strategy.versions and strategy.versions[-1].spec_hash == digest:
            version = strategy.versions[-1]
        else:
            version = await self._strategies.create_version(
                principal, strategy.strategy_id,
                models.StrategyVersionCreate(spec=raw, change_note=f"Guided start, stop {limits.stop_loss_pct}%"),
                _sub_key(key, candidate_id, "version"),
            )  # fmt: skip
        return models.GuidedStartCandidate.model_validate(
            {
                "candidate_id": candidate_id,
                "market": market.market,
                "template_id": template_id,
                "title": template.title,
                "description": template.description,
                "risks": list(template.risks),
                "instrument_id": instrument.instrument_id,
                "symbol": instrument.symbol,
                "strategy_id": strategy.strategy_id,
                "strategy_version_id": version.strategy_version_id,
                "spec_hash": version.spec_hash,
                "status": "WAITING",
                "checks": [],
                "simulated": True,
            }
        )

    async def _all_strategies(self, principal: Principal) -> list[models.Strategy]:
        found: list[models.Strategy] = []
        cursor: str | None = None
        while True:
            page = await self._strategies.list(principal, cursor, 500)
            found.extend(page.items)
            cursor = page.next_cursor
            if not cursor:
                return found

    # -- test and decide ----------------------------------------------------------------

    async def run(self, principal: Principal, token: str, key: str, guided_start_id: str) -> None:
        """Test every waiting candidate, one after another, then decide the plan once."""
        tenant = principal.tenant_id
        plan = await self._plans.get(tenant, guided_start_id)
        if plan is None or plan.status.value != "TESTING":
            return
        try:
            for index, candidate in enumerate(plan.candidates):
                if candidate.status.value != "WAITING":
                    continue
                plan.candidates[index] = await self._test(principal, token, key, plan, candidate)
                await self._plans.put(tenant, plan)
            plan = self._decide(plan)
        except Exception:
            log.exception("guided start failed", extra={"fields": {"guided_start_id": guided_start_id}})  # fmt: skip
            plan = _with(
                plan, status="FAILED",
                plain_reason="The guided start stopped on an internal error, which was logged. Nothing is suggested.",
            )  # fmt: skip
        await self._plans.put(tenant, _with(plan, finished_at=self._clock()))

    async def _test(
        self, principal: Principal, token: str, key: str, plan: models.GuidedStartPlan,
        candidate: models.GuidedStartCandidate,
    ) -> models.GuidedStartCandidate:  # fmt: skip
        market = next(m for m in rules.MARKETS if m.market is candidate.market)
        end = plan.created_at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        request = models.BacktestRequest.model_validate(
            {
                "strategy_version_id": candidate.strategy_version_id,
                "instrument_ids": [candidate.instrument_id],
                "from": end - timedelta(days=rules.LOOKBACK_DAYS),
                "to": end,
                "initial_capital": plan.request.amount,
                "cost_model_version": market.cost_model,
                "mode": "WALK_FORWARD",
                "walk_forward_folds": rules.FOLDS,
                "seed": 0,
            }
        )
        pct = plan.request.max_loss_pct
        try:
            backtest, queued = await self._backtests.create(
                principal, token, request, _sub_key(key, candidate.candidate_id, "backtest")
            )
            if queued:
                await self._backtests.run_job(principal, token, backtest.backtest_id)
            backtest = await self._backtests.get(principal, backtest.backtest_id)
        except ApiError as error:
            reason = "Other tests of this workspace are running. Try again when they have finished." if error.status == 429 else (error.detail or error.title)  # fmt: skip
            return self._judged(candidate, pct, status="NOT_TESTED", not_tested_reason=reason)
        tested = backtest.out_of_sample
        if backtest.status.value != "SUCCEEDED" or tested is None or backtest.assessment is None:
            return self._judged(
                candidate, pct, status="NOT_TESTED", backtest_id=backtest.backtest_id,
                not_tested_reason=backtest.failure_reason or "The test did not finish.",
            )  # fmt: skip
        amount = plan.request.amount
        fall = tested.max_drawdown_pct
        return self._judged(
            candidate, pct, status="TESTED", backtest_id=backtest.backtest_id,
            verdict=backtest.assessment.verdict, gate_reason=backtest.assessment.plain_reason,
            tested_from=tested.from_, tested_to=tested.to, result_after_costs=tested.net_pnl,
            costs=tested.total_costs, return_pct=tested.return_pct, return_low_pct=tested.return_low_pct,
            return_high_pct=tested.return_high_pct, buy_and_hold_return_pct=tested.benchmark_return_pct,
            worst_fall_pct=fall, worst_fall=rules.share_of(amount, fall), trades=tested.trades,
            attempts_before_this=backtest.attempts_before_this, data_source=backtest.data_source,
        )  # fmt: skip

    @staticmethod
    def _judged(
        candidate: models.GuidedStartCandidate, max_loss_pct: Decimal, **changes: object
    ) -> models.GuidedStartCandidate:
        updated = models.GuidedStartCandidate.model_validate(
            {**candidate.model_dump(by_alias=True), **changes}
        )
        updated.checks = rules.checks(updated, max_loss_pct)
        updated.suitable = all(check.passed for check in updated.checks)
        return updated

    def _decide(self, plan: models.GuidedStartPlan) -> models.GuidedStartPlan:
        outcome, suggested, practice = rules.choose(plan.candidates)
        tried = len(plan.candidates)
        if suggested is not None:
            chosen = next(c for c in plan.candidates if c.candidate_id == suggested)
            reason = _SUGGESTED.format(tried=tried, title=chosen.title, symbol=chosen.symbol)
        elif any(c.status.value == "TESTED" for c in plan.candidates):
            reason = _NONE.format(tried=tried)
        else:
            reason = _NOTHING_TESTED
        return _with(
            plan, status="DONE", outcome=outcome, suggested_candidate_id=suggested,
            practice_candidate_id=practice, plain_reason=reason,
        )  # fmt: skip

    # -- watch --------------------------------------------------------------------------

    async def watch(
        self, principal: Principal, guided_start_id: str,
        body: models.GuidedStartWatchRequest, key: str,
    ) -> models.GuidedStartPlan:  # fmt: skip
        """Note the bot the person started from this plan. Research controls no bot: it only
        learns which one to name when the reasons for the suggestion end."""
        require_write(principal)
        tenant = principal.tenant_id
        digest = request_hash("watchGuidedStartBot", {"plan": guided_start_id, **body.to_wire()})
        try:
            existing = await self._requests.seen(tenant, key, digest)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        plan = await self.get(principal, guided_start_id)
        if existing:
            return plan
        if plan.created_by != principal.subject:
            raise ApiError.forbidden()
        if plan.status.value != "DONE":
            raise ApiError.conflict("The tests of this guided start have not finished.")
        chosen = {plan.suggested_candidate_id: False, plan.practice_candidate_id: True}
        chosen.pop(None, None)
        if body.candidate_id not in chosen:
            raise ApiError.validation(
                "A bot can be watched only for the suggested candidate of this plan or its practice candidate."
            )  # fmt: skip
        if plan.watch is not None:
            if (plan.watch.bot_id, plan.watch.candidate_id) != (body.bot_id, body.candidate_id):
                raise ApiError.conflict(
                    "This guided start already has its bot. Start a new guided start for another."
                )
            return plan
        practice = chosen[body.candidate_id]
        candidate = next(c for c in plan.candidates if c.candidate_id == body.candidate_id)
        watch = models.GuidedStartWatch(
            bot_id=body.bot_id,
            candidate_id=candidate.candidate_id,
            strategy_version_id=candidate.strategy_version_id,
            spec_hash=candidate.spec_hash,
            practice=practice,
            status="NOT_WATCHED" if practice else "WATCHING",
            plain=_NOT_WATCHED if practice else _WATCHING,
            started_at=self._clock(),
            simulated=True,
        )
        plan = _with(plan, watch=watch)
        await self._plans.put(tenant, plan)
        await self._requests.remember(tenant, key, digest, guided_start_id)
        return plan

    async def check(self, tenant_id: str, guided_start_id: str) -> str:
        """One daily check of a watched plan, run by the checker with nobody signed in.

        Returns what it found: HOLDS, ENDED, COULD_NOT_CHECK or SKIPPED. When the reasons
        ended the plan and the event are stored together, once; the plan is not checked again.
        """
        plan = await self._plans.get(tenant_id, guided_start_id)
        watch = plan.watch if plan is not None else None
        if plan is None or watch is None or watch.status.value != "WATCHING":
            return "SKIPPED"
        now = self._clock()
        candidate = next(c for c in plan.candidates if c.candidate_id == watch.candidate_id)
        found: tuple[models.GuidedStartReasonCode, str] | None = None
        try:
            if candidate.backtest_id is None:
                raise CannotMonitor("The plan holds no test to repeat.")
            try:
                repeat = await self._monitor.monitor(tenant_id, candidate.backtest_id)
            except ApiError as error:
                raise CannotMonitor(error.detail or error.title) from None
            if repeat.out_of_sample is None:
                raise CannotMonitor("The repeat of the test has no part it was not tuned on.")
            if (repeat.strategy_version_id, repeat.spec_hash) != (watch.strategy_version_id, watch.spec_hash):  # fmt: skip
                raise CannotMonitor("The repeat tested other rules than the bot runs.")
            found = rules.review(repeat.assessment, repeat.out_of_sample, plan.request.max_loss_pct)  # fmt: skip
        except CannotMonitor as error:
            # No verdict either way: nothing is said to have ended, and the next day tries again.
            log.warning("guided start could not be checked: %s", error, extra={"fields": {"guided_start_id": guided_start_id}})  # fmt: skip
            changed = _watch_with(watch, last_checked_at=now, last_check="COULD_NOT_CHECK")  # fmt: skip
            await self._plans.put(tenant_id, _with(plan, watch=changed))
            return "COULD_NOT_CHECK"
        if found is None:
            changed = _watch_with(watch, last_checked_at=now, last_check="HOLDS", last_tested_to=repeat.tested_to, last_result_hash=repeat.result_hash)  # fmt: skip
            await self._plans.put(tenant_id, _with(plan, watch=changed))
            return "HOLDS"
        code, sentence = found
        changed = _watch_with(
            watch, status="REASONS_ENDED", reason_code=code, plain=sentence + _ENDED + _ADVICE,
            last_checked_at=now, last_check="ENDED", last_tested_to=repeat.tested_to,
            last_result_hash=repeat.result_hash, ended_at=now,
        )  # fmt: skip
        payload = models.GuidedStartReasonsEnded(
            guided_start_id=guided_start_id, bot_id=watch.bot_id,
            strategy_version_id=watch.strategy_version_id, spec_hash=watch.spec_hash,
            reason_code=code, plain=sentence, ended_at=now, simulated=True,
        )  # fmt: skip
        event = new_event(
            "guided.reasons_ended/v1", payload, producer=SERVICE, correlation_id=guided_start_id,
            sequence=1, tenant_id=tenant_id, event_time=now,
        )  # fmt: skip
        await self._plans.put(tenant_id, _with(plan, watch=changed), event)
        return "ENDED"

    async def due(self, limit: int = 50) -> list[tuple[str, str]]:
        return await self._plans.due(self._clock(), limit)

    # -- read ---------------------------------------------------------------------------

    async def get(self, principal: Principal, guided_start_id: str) -> models.GuidedStartPlan:
        require_read(principal)
        plan = await self._plans.get(principal.tenant_id, guided_start_id)
        # A plan is its author's. Whoever oversees the workspace may read it too.
        overseers = {models.Role.TENANT_ADMIN, models.Role.RISK_OFFICER, models.Role.COMPLIANCE_OFFICER}  # fmt: skip
        if plan is None or not (
            plan.created_by == principal.subject or principal.has_any_role(overseers)
        ):
            raise ApiError.not_found("Guided start")
        if plan.status.value == "TESTING" and self._clock() - plan.created_at > STALE_AFTER:
            return _with(plan, status="FAILED", plain_reason=_CUT_OFF)
        return plan
