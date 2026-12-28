"""The autopilot of a guided start: which approved strategy may buy, decided again each day.

A person turns it on once for a finished plan. From then on, with nobody signed in, the
plan's own tests are repeated once a day on newer prices and the fixed rules name the one
strategy whose bot may buy, or none. Research approves nothing, creates no bot and has no way
to an order: the order manager asks for the name and lets every other bot of the plan only
sell. The name lapses by itself when the checks stop, so silence never keeps a bot buying.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Final, Protocol

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import service_scope

from aadhi_research.guided import rules
from aadhi_research.guided.ports import GuidedStore
from aadhi_research.guided.service import GuidedStartService, judged
from aadhi_research.strategy.access import require_write

__all__ = [
    "CHECK_EVERY",
    "RETRY_AFTER",
    "VALID_FOR",
    "Autopilot",
    "Monitor",
    "Repeat",
    "next_check",
]

log = logging.getLogger("aadhi.research.guided")

CHECK_EVERY: Final = timedelta(days=1)
RETRY_AFTER: Final = timedelta(hours=6)
"""How soon a check that could not be completed is tried again."""
VALID_FOR: Final = timedelta(days=3)
"""How long a name stands without another completed check."""
KEPT_CHANGES: Final = 60

_OFF_BY_PERSON: Final = "You turned the autopilot off. Its bots buy nothing more; each still sells what it holds by its own rules."  # fmt: skip
_OVER: Final = "The permission you gave has run its time. Its bots buy nothing more; each still sells what it holds by its own rules. Going on needs a new guided start."  # fmt: skip
_WAITING: Final = "No strategy passes its test now, so nothing is bought. The tests are repeated every day, and a strategy that passes may then buy."  # fmt: skip
_NO_PRACTICE: Final = "No strategy could be named, also not for practice, so nothing is bought."

A = models.GuidedAutopilot
Candidate = models.GuidedStartCandidate


class Repeat(Protocol):
    """What a check reads of ``aadhi_research.backtest.service.MonitoringRun``."""

    @property
    def strategy_version_id(self) -> str: ...
    @property
    def spec_hash(self) -> str: ...
    @property
    def tested_to(self) -> datetime: ...
    @property
    def assessment(self) -> models.BacktestAssessment: ...
    @property
    def out_of_sample(self) -> models.BacktestMetrics | None: ...
    @property
    def result_hash(self) -> str: ...


class Monitor(Protocol):
    """Repeats a finished backtest on the newest prices, with nobody signed in. The repeat
    is stored nowhere, so it is no attempt at the strategy and no evidence for an approval.
    Raises ``ApiError`` when it cannot be run, which is neither a pass nor a failure."""

    async def monitor(self, tenant_id: str, backtest_id: str) -> Repeat: ...


def next_check(plan: models.GuidedStartPlan) -> datetime | None:
    """When the plan's tests are due again. None while no autopilot is on."""
    pilot = plan.autopilot
    if pilot is None or pilot.status.value != "ON":
        return None
    if pilot.last_tried_at is not None and pilot.last_tried_at != pilot.last_checked_at:
        due = pilot.last_tried_at + RETRY_AFTER
    else:
        due = (pilot.last_checked_at or plan.finished_at or pilot.turned_on_at) + CHECK_EVERY
    return min(due, pilot.ends_at)


def _with(pilot: A, **changes: object) -> A:
    return A.model_validate({**pilot.model_dump(by_alias=True), **changes})


def _planned(plan: models.GuidedStartPlan, pilot: A) -> models.GuidedStartPlan:
    return models.GuidedStartPlan.model_validate(
        {**plan.model_dump(by_alias=True), "autopilot": pilot}
    )


def _title(plan: models.GuidedStartPlan, candidate_id: str) -> str:
    found = next(c for c in plan.candidates if c.candidate_id == candidate_id)
    return f"'{found.title}' on {found.symbol}"


def _named(plan: models.GuidedStartPlan, pilot: A, tested: Sequence[Candidate], now: datetime) -> A:
    """The autopilot after a completed check that judged ``tested``."""
    before = (pilot.selected_candidate_id, pilot.practice)
    candidate_id, practice = rules.keep_or_choose(
        tested, pilot.selected_candidate_id, practice=pilot.practice,
        allow_practice=pilot.allow_practice,
    )  # fmt: skip
    if candidate_id is None:
        plain = _NO_PRACTICE if pilot.allow_practice else _WAITING
    elif practice:
        plain = (
            f"No strategy passes its test now. {_title(plan, candidate_id)} trades simulated money "
            "as practice, as you allowed. It did not pass its test."
        )
    else:
        plain = (
            f"{_title(plan, candidate_id)} passes its test and may trade. That is not a forecast "
            "of profit. The test is repeated every day."
        )
    changes = list(pilot.changes)
    if (candidate_id, practice) != before or not changes:
        why = plain
        if before[0] is not None and candidate_id != before[0]:
            old = next((c for c in tested if c.candidate_id == before[0]), None)
            failed = [k.plain for k in old.checks if not k.passed] if old is not None else []
            if failed and not before[1]:
                why = f"{_title(plan, before[0])} no longer passes: {failed[0]} {plain}"
        changes.insert(
            0,
            models.GuidedAutopilotChange(
                at=now, candidate_id=candidate_id, practice=practice, plain=why, simulated=True
            ),
        )
    return _with(
        pilot, selected_candidate_id=candidate_id, practice=practice, plain=plain,
        changes=changes[:KEPT_CHANGES],
    )  # fmt: skip


def _off(pilot: A, now: datetime, plain: str) -> A:
    change = models.GuidedAutopilotChange(
        at=now, candidate_id=None, practice=False, plain=plain, simulated=True
    )
    return _with(
        pilot, status="OFF", selected_candidate_id=None, practice=False, plain=plain,
        turned_off_at=now, changes=[change, *pilot.changes][:KEPT_CHANGES],
    )  # fmt: skip


class Autopilot:
    def __init__(
        self, plans: GuidedStore, guided: GuidedStartService, monitor: Monitor,
        *, clock: Callable[[], datetime],
    ) -> None:  # fmt: skip
        self._plans, self._guided, self._monitor, self._clock = plans, guided, monitor, clock

    # -- the person ---------------------------------------------------------------------

    async def turn_on(
        self, principal: Principal, guided_start_id: str, body: models.GuidedAutopilotRequest
    ) -> models.GuidedStartPlan:
        require_write(principal)
        plan = await self._guided.get(principal, guided_start_id)
        if plan.created_by != principal.subject:
            raise ApiError.forbidden("Only the person who made this guided start lets it run by itself.")  # fmt: skip
        now = self._clock()

        def change(kept: models.GuidedStartPlan) -> models.GuidedStartPlan | None:
            if kept.autopilot is not None:
                same = kept.autopilot.allow_practice is body.allow_practice
                if kept.autopilot.status.value == "ON" and same:
                    return None  # asked again: nothing changes
                raise ApiError.conflict("This guided start already has its autopilot. Make a new guided start.")  # fmt: skip
            if kept.status.value != "DONE" or kept.finished_at is None:
                raise ApiError.conflict("The tests of this guided start have not finished.")
            if all(c.backtest_id is None for c in kept.candidates):
                raise ApiError.conflict("No strategy of this guided start could be tested, so none can be named.")  # fmt: skip
            pilot = A(
                status="ON", allow_practice=body.allow_practice, practice=False, plain="",
                turned_on_at=now, ends_at=now + timedelta(days=kept.limits.permission_days),
                # The plan's own tests are the first check. Old ones have lapsed already.
                valid_until=kept.finished_at + VALID_FOR,
                checks_made=0, results=[], changes=[], simulated=True,
            )  # fmt: skip
            return _planned(kept, _named(kept, pilot, kept.candidates, now))

        return await self._changed(principal.tenant_id, guided_start_id, change)

    async def turn_off(self, principal: Principal, guided_start_id: str) -> models.GuidedStartPlan:
        """Always allowed to whoever may see the plan, like revoking a mandate."""
        await self._guided.get(principal, guided_start_id)
        now = self._clock()

        def change(kept: models.GuidedStartPlan) -> models.GuidedStartPlan | None:
            if kept.autopilot is None:
                raise ApiError.conflict("This guided start has no autopilot.")
            if kept.autopilot.status.value == "OFF":
                return None
            return _planned(kept, _off(kept.autopilot, now, _OFF_BY_PERSON))

        return await self._changed(principal.tenant_id, guided_start_id, change)

    async def _changed(
        self, tenant_id: str, guided_start_id: str,
        change: Callable[[models.GuidedStartPlan], models.GuidedStartPlan | None],
    ) -> models.GuidedStartPlan:  # fmt: skip
        plan = await self._plans.change(tenant_id, guided_start_id, change)
        if plan is None:
            raise ApiError.not_found("Guided start")
        return plan

    # -- the order manager --------------------------------------------------------------

    async def selection(self, principal: Principal, guided_start_id: str) -> models.GuidedSelection:
        if principal.actor_type != "SERVICE" or service_scope("oms") not in principal.scopes:
            raise ApiError.forbidden("Only the order manager reads this.")
        plan = await self._plans.get(principal.tenant_id, guided_start_id)
        if plan is None or plan.autopilot is None:
            raise ApiError.not_found("Autopilot")
        pilot = plan.autopilot
        chosen = next((c for c in plan.candidates if c.candidate_id == pilot.selected_candidate_id), None)  # fmt: skip
        return models.GuidedSelection(
            guided_start_id=guided_start_id,
            status=pilot.status.value,
            created_by=plan.created_by,
            strategy_version_ids=[c.strategy_version_id for c in plan.candidates],
            strategy_version_id=chosen.strategy_version_id if chosen is not None else None,
            # A bot of the plan trades what was tested and nothing less: one coin of a test on
            # four is a strategy nobody tested.
            tested=[
                models.GuidedSelectionTested(
                    strategy_version_id=c.strategy_version_id,
                    instrument_ids=c.instrument_ids or [c.instrument_id],
                )
                for c in plan.candidates
            ],
            practice=pilot.practice,
            # The permission's own end is an end as well, also if no check comes to say so.
            valid_until=min(pilot.valid_until, pilot.ends_at),
            plain=pilot.plain,
            simulated=True,
        )

    # -- the daily check ----------------------------------------------------------------

    async def due(self, limit: int = 50) -> list[tuple[str, str]]:
        return await self._plans.due(self._clock(), limit)

    async def check(self, tenant_id: str, guided_start_id: str) -> str:
        """Repeat every test of one plan and name a strategy again. Returns CHECKED,
        COULD_NOT_CHECK, ENDED or SKIPPED."""
        plan = await self._plans.get(tenant_id, guided_start_id)
        if plan is None or plan.autopilot is None or plan.autopilot.status.value != "ON":
            return "SKIPPED"
        now = self._clock()
        if now >= plan.autopilot.ends_at:
            await self._apply(tenant_id, guided_start_id, lambda _, pilot: _off(pilot, now, _OVER))
            return "ENDED"
        tested: list[Candidate] = []
        results: list[models.GuidedAutopilotResult] = []
        # One after another: the runs share the workers of people's own backtests.
        for candidate in plan.candidates:
            again, result = await self._repeat(tenant_id, plan, candidate)
            results.append(result)
            if again is not None:
                tested.append(again)

        done = "SKIPPED"

        def decide(kept: models.GuidedStartPlan, pilot: A) -> A:
            nonlocal done
            judged_ids = {c.candidate_id for c in tested}
            pilot = _with(pilot, last_tried_at=now, results=results)
            current = pilot.selected_candidate_id
            if not tested or (current is not None and current not in judged_ids):
                # Nothing is known about the strategy that may buy. The name stands as it
                # was and is not made to last longer.
                done = "COULD_NOT_CHECK"
                return pilot
            done = "CHECKED"
            return _with(
                _named(kept, pilot, tested, now), last_checked_at=now,
                valid_until=now + VALID_FOR, checks_made=pilot.checks_made + 1,
            )  # fmt: skip

        await self._apply(tenant_id, guided_start_id, decide)
        return done

    async def _apply(
        self, tenant_id: str, guided_start_id: str,
        decide: Callable[[models.GuidedStartPlan, A], A],
    ) -> None:  # fmt: skip
        """Store a decision on the plan as it is now. One turned off meanwhile stays off."""

        def change(kept: models.GuidedStartPlan) -> models.GuidedStartPlan | None:
            if kept.autopilot is None or kept.autopilot.status.value != "ON":
                return None
            return _planned(kept, decide(kept, kept.autopilot))

        await self._plans.change(tenant_id, guided_start_id, change)

    async def _repeat(
        self, tenant_id: str, plan: models.GuidedStartPlan, candidate: Candidate
    ) -> tuple[Candidate | None, models.GuidedAutopilotResult]:
        def unknown(why: str) -> tuple[None, models.GuidedAutopilotResult]:
            return None, models.GuidedAutopilotResult(
                candidate_id=candidate.candidate_id, suitable=None,
                plain=f"The test could not be repeated: {why}", simulated=True,
            )  # fmt: skip

        if candidate.backtest_id is None:
            return unknown("the plan holds no test of it.")
        try:
            run = await self._monitor.monitor(tenant_id, candidate.backtest_id)
        except ApiError as error:
            return unknown(error.detail or error.title)
        except Exception:
            log.exception("a guided test could not be repeated", extra={"fields": {"backtest_id": candidate.backtest_id}})  # fmt: skip
            return unknown("an internal error, which was logged.")
        if (run.strategy_version_id, run.spec_hash) != (candidate.strategy_version_id, candidate.spec_hash):  # fmt: skip
            return unknown("other rules were tested than the bot runs.")
        figures = run.out_of_sample
        if figures is None:
            return unknown("it has no part the rules were not tuned on.")
        again = judged(
            plan, candidate, status="TESTED", not_tested_reason=None,
            verdict=run.assessment.verdict, gate_reason=run.assessment.plain_reason,
            return_pct=figures.return_pct, return_low_pct=figures.return_low_pct,
            worst_fall_pct=figures.max_drawdown_pct, trades=figures.trades,
        )  # fmt: skip
        failed = [check.plain for check in again.checks if not check.passed]
        return again, models.GuidedAutopilotResult(
            candidate_id=candidate.candidate_id,
            suitable=again.suitable,
            plain=" ".join(failed) or "It passed every check again.",
            worst_fall_pct=figures.max_drawdown_pct,
            trades=figures.trades,
            tested_to=run.tested_to,
            result_hash=run.result_hash,
            simulated=True,
        )
