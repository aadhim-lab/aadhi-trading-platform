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
from typing import Final

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from aadhi_research.backtest.service import BacktestService
from aadhi_research.guided import rules
from aadhi_research.guided.ports import GuidedStore, InstrumentFinder
from aadhi_research.strategy.access import request_hash, require_read, require_write
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.spec import parse_spec, spec_hash
from aadhi_research.strategy.store import IdempotencyMismatch, ResearchStore

__all__ = ["STALE_AFTER", "GuidedStartService", "judged"]

log = logging.getLogger("aadhi.research.guided")

# The tests of a plan take a minute or two. A plan still testing after this long was cut off, for
# example by a restart, and is shown as failed.
STALE_AFTER: Final = timedelta(minutes=30)
NEWEST: Final = 10
_CUT_OFF: Final = "The tests were cut off before they finished. Start the guided start again."
_NONE: Final = (
    "No strategy passed. {tried} were tested with your amount on past prices, after costs, and "
    "none passed every check, so none is suggested. The result of each is shown."
)
_SUGGESTED: Final = (
    "{tried} strategies were tested with your amount on past prices, after costs. '{title}' on "
    "{symbol} passed the research check, also when it is counted how many were tried, and of those that did it "
    "fell least in its test, within the loss you accept. "
    "It is suggested for a run with simulated money. That is not a forecast of profit."
)
_NOTHING_TESTED: Final = "No strategy could be tested, so none is suggested."


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _provider(code: str) -> str:
    return sharing.PROVIDER_NAMES.get(code, code)


def _sub_key(key: str, *parts: str) -> str:
    """A key of its own for each step a plan takes, so that a repeat repeats nothing."""
    return "guided-" + sha256_hex({"key": key, "parts": list(parts)})[:48]


def _with(plan: models.GuidedStartPlan, **changes: object) -> models.GuidedStartPlan:
    return models.GuidedStartPlan.model_validate({**plan.model_dump(by_alias=True), **changes})


def judged(
    plan: models.GuidedStartPlan, candidate: models.GuidedStartCandidate, **changes: object
) -> models.GuidedStartCandidate:
    """The candidate of ``plan`` with new figures, and every check made again on them."""
    updated = models.GuidedStartCandidate.model_validate(
        {**candidate.model_dump(by_alias=True), **changes}
    )
    updated.checks = rules.checks(
        updated,
        plan.request.max_loss_pct,
        rules.tried_together(plan),
        rules.tried_before(plan.rules_version),
    )
    updated.suitable = all(check.passed for check in updated.checks)
    return updated


def _summary(plan: models.GuidedStartPlan) -> models.GuidedStartSummary:
    pilot = plan.autopilot
    return models.GuidedStartSummary.model_validate(
        {
            "guided_start_id": plan.guided_start_id,
            "status": plan.status.value,
            "outcome": plan.model_dump(mode="json", include={"outcome"})["outcome"],
            "created_at": plan.created_at,
            "finished_at": plan.finished_at,
            "strategy_version_ids": [c.strategy_version_id for c in plan.candidates if c.backtest_id],
            "autopilot_status": pilot.status.value if pilot is not None else None,
            "autopilot_ends_at": pilot.ends_at if pilot is not None else None,
            "autopilot_may_buy": pilot.selected_candidate_id is not None if pilot is not None else None,
            "simulated": True,
        }
    )  # fmt: skip


class GuidedStartService:
    def __init__(
        self,
        plans: GuidedStore,
        requests: ResearchStore,
        strategies: StrategyService,
        backtests: BacktestService,
        instruments: InstrumentFinder,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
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
        offered = await self._offered(token, body)
        if not offered:
            raise ApiError.unsupported("No market of the guided start is available to you now.")
        candidates = [
            await self._candidate(principal, key, market, instruments, template_id, limits)
            for market, instruments in offered
            for template_id in rules.TEMPLATE_IDS
        ]
        restricted = [
            sharing.restricted_source(i.data_source.value, i.venue)
            for _, instruments in offered
            for i in instruments
        ]
        real = [rules.REAL_PRICES.format(provider=_provider(code)) for code in sharing.sources(restricted)]  # fmt: skip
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
                "notes": [*real, *rules.NOTES],
                "sharing_notice": sharing.notice(restricted),
                "created_by": principal.subject,
                "created_at": self._clock(),
                "simulated": True,
            }
        )
        await self._plans.put(tenant, plan)
        await self._requests.remember(tenant, key, digest, plan.guided_start_id)
        return plan, True

    async def _offered(
        self, token: str, body: models.GuidedStartRequest
    ) -> list[tuple[rules.MarketRule, list[models.Instrument]]]:
        """The markets this person can start in, each with the instruments a strategy trades
        together there."""
        offered: list[tuple[rules.MarketRule, list[models.Instrument]]] = []
        for market in rules.MARKETS:
            if body.market is not None and body.market is not market.market:
                continue
            found: list[models.Instrument] = []
            for places in market.instruments:
                for venue, symbol in places:
                    instrument = await self._instruments.find(token, venue, symbol)
                    if instrument is not None and instrument.quote_currency == body.amount.currency:  # fmt: skip
                        found.append(instrument)
                        break
            if found:
                offered.append((market, found))
        # A strategy tested on real prices is never held against one tested on generated
        # prices, and never trades both kinds together. Whoever names the market gets it,
        # whatever its prices, but never both kinds.
        real = [
            (market, [i for i in found if i.data_source is not models.DataSource.SYNTHETIC])
            for market, found in offered
        ]
        real = [(market, found) for market, found in real if found]
        return real or offered

    async def _candidate(
        self,
        principal: Principal,
        key: str,
        market: rules.MarketRule,
        instruments: list[models.Instrument],
        template_id: str,
        limits: models.GuidedStartLimits,
    ) -> models.GuidedStartCandidate:
        """Save the candidate's rules as a strategy version through the registry.

        A person's guided starts share one strategy per template and set of instruments. Rules
        that differ from its latest version are a new version; equal rules are that version, so
        every test of the same rules counts as a further attempt at them.
        """
        template = rules.template(template_id)
        raw = rules.candidate_spec(template_id, limits)
        digest = spec_hash(parse_spec(raw, kind=template.kind))
        symbols = ", ".join(i.symbol for i in instruments)
        # Rules tried on real prices and on generated ones are counted as different attempts.
        source = sharing.restricted_source(instruments[0].data_source.value, instruments[0].venue)
        where = f"{symbols}, {_provider(source)}" if source else symbols
        name = f"Guided start: {template.title.split(':')[0]} on {where}"[:80]
        candidate_id = f"{market.market.value}:{'+'.join(i.symbol for i in instruments)}:{template_id}"  # fmt: skip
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
                models.StrategyVersionCreate(spec=raw, change_note=f"Guided start, {limits.in_use_pct}% in use, stop {limits.stop_loss_pct}%"),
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
                "instrument_id": instruments[0].instrument_id,
                "symbol": symbols,
                "instrument_ids": [i.instrument_id for i in instruments],
                "largest_order": rules.largest_order(limits, len(instruments)),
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
                "instrument_ids": candidate.instrument_ids or [candidate.instrument_id],
                "from": end - timedelta(days=rules.LOOKBACK_DAYS),
                "to": end,
                "initial_capital": plan.request.amount,
                "cost_model_version": market.cost_model,
                "mode": "WALK_FORWARD",
                "walk_forward_folds": rules.FOLDS,
                "seed": 0,
            }
        )
        try:
            backtest, queued = await self._backtests.create(
                principal, token, request, _sub_key(key, candidate.candidate_id, "backtest")
            )
            if queued:
                await self._backtests.run_job(principal, token, backtest.backtest_id)
            backtest = await self._backtests.get(principal, backtest.backtest_id)
        except ApiError as error:
            reason = "Other tests of this workspace are running. Try again when they have finished." if error.status == 429 else (error.detail or error.title)  # fmt: skip
            return judged(plan, candidate, status="NOT_TESTED", not_tested_reason=reason)
        tested = backtest.out_of_sample
        if backtest.status.value != "SUCCEEDED" or tested is None or backtest.assessment is None:
            return judged(
                plan, candidate, status="NOT_TESTED", backtest_id=backtest.backtest_id,
                not_tested_reason=backtest.failure_reason or "The test did not finish.",
            )  # fmt: skip
        amount = plan.request.amount
        fall = tested.max_drawdown_pct
        return judged(
            plan, candidate, status="TESTED", backtest_id=backtest.backtest_id,
            verdict=backtest.assessment.verdict, gate_reason=backtest.assessment.plain_reason,
            tested_from=tested.from_, tested_to=tested.to, result_after_costs=tested.net_pnl,
            costs=tested.total_costs, return_pct=tested.return_pct, return_low_pct=tested.return_low_pct,
            return_high_pct=tested.return_high_pct, buy_and_hold_return_pct=tested.benchmark_return_pct,
            worst_fall_pct=fall, worst_fall=rules.share_of(amount, fall), trades=tested.trades,
            attempts_before_this=backtest.attempts_before_this, data_source=backtest.data_source,
        )  # fmt: skip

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
        return self._as_it_is(plan)

    def _as_it_is(self, plan: models.GuidedStartPlan) -> models.GuidedStartPlan:
        if plan.status.value == "TESTING" and self._clock() - plan.created_at > STALE_AFTER:
            return _with(plan, status="FAILED", plain_reason=_CUT_OFF)
        return plan

    async def mine(self, principal: Principal) -> models.GuidedStartList:
        """The caller's own newest plans, so that one left half way is found again."""
        require_read(principal)
        plans = await self._plans.newest(principal.tenant_id, principal.subject, NEWEST)
        return models.GuidedStartList(items=[_summary(self._as_it_is(plan)) for plan in plans])
