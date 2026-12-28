"""The autopilot of a guided start: the plan's tests are repeated every day, and the fixed
rules name the one approved strategy that may buy, or none. It has no way to an order."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research import cli
from aadhi_research.guided import rules, worker
from aadhi_research.guided.autopilot import VALID_FOR, Autopilot, next_check
from aadhi_research.guided.ports import PostgresGuidedStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

from .test_guided_start import Guided, candidate

D = Decimal
R = models.Role
pytestmark = [pytest.mark.req("V3-01.10", "V3-09.25"), pytest.mark.at("AT-04", "AT-14")]


@dataclass
class Run:
    """The part of a monitoring run a check reads."""

    strategy_version_id: str
    spec_hash: str
    tested_to: datetime
    assessment: models.BacktestAssessment
    out_of_sample: models.BacktestMetrics | None
    result_hash: str = "a" * 64


class Repeats:
    """Stands in for the monitoring run: the plan's own test with the result this test wants
    newer prices to give. How a run is made is proved in the backtest service's tests."""

    def __init__(self) -> None:
        self.guided: Guided | None = None
        self.passes: dict[str, str] = {}
        """Strategy version -> its largest fall. A version not listed fails the gate."""
        self.down: set[str] = set()
        self.other_rules = False
        self.result, self.low = "80", "45"
        self.meanwhile: Any = None

    async def monitor(self, tenant_id: str, backtest_id: str) -> Run:
        assert self.guided is not None
        first = await self.guided.store.get_backtest(tenant_id, backtest_id)
        assert first is not None and first.out_of_sample is not None and first.assessment is not None  # fmt: skip
        version = first.request.strategy_version_id
        if self.meanwhile is not None:
            await self.meanwhile()
        if version in self.down or "*" in self.down:
            raise ApiError.dependency_unavailable("The market data service")
        verdict = "PASSES_RESEARCH_GATE" if version in self.passes else "BASELINE_STRONGER"
        return Run(
            strategy_version_id=version,
            spec_hash="f" * 64 if self.other_rules else str(first.spec_hash),
            tested_to=self.guided.now,
            assessment=models.BacktestAssessment.model_validate({**first.assessment.model_dump(by_alias=True), "verdict": verdict}),
            out_of_sample=models.BacktestMetrics.model_validate({**first.out_of_sample.model_dump(by_alias=True), "max_drawdown_pct": self.passes.get(version, "40"), "trades": 30, "return_pct": self.result, "return_low_pct": self.low}),
        )  # fmt: skip


class Piloted:
    """A finished plan on which nothing passed, as generated prices give."""

    def __init__(self) -> None:
        self.repeats = Repeats()
        self.guided = Guided(monitor=self.repeats)
        self.repeats.guided = self.guided
        self.autopilot: Autopilot = self.guided.app.state.autopilot
        plan = self.guided.plan(market="SHARES")
        assert plan["outcome"] == "NONE_SUITABLE" and plan["autopilot"] is None
        self.id = plan["guided_start_id"]
        self.candidates = plan["candidates"]

    def ask(self, path: str = "", *, practice: bool = False, **kwargs: Any) -> Any:
        json = {"allow_practice": practice} if not path else None
        return self.guided.client.post(f"/v1/guided-start/plans/{self.id}/autopilot{path}", json=json, headers=self.guided.headers(**kwargs))  # fmt: skip

    def on(self, *, practice: bool = False) -> dict[str, Any]:
        done = self.ask(practice=practice)
        assert done.status_code == 200, done.text
        return done.json()["autopilot"]  # type: ignore[no-any-return]

    def day(self, **delta: float) -> list[str]:
        self.guided.now += timedelta(**(delta or {"days": 1}))
        return list(asyncio.run(worker.pump(self.autopilot)).values())

    def state(self) -> dict[str, Any]:
        return self.guided.read(self.id)["autopilot"]  # type: ignore[no-any-return]

    def version(self, index: int) -> str:
        return str(self.candidates[index]["strategy_version_id"])

    def selection(self, *, service: str = "oms", tenant: str | None = None) -> Any:
        token = self.guided.tokens.token(
            tenant_id=tenant or self.guided.tenant, roles=[], subject=new_id("service"),
            actor_type="SERVICE", scopes=[f"service:{service}"],
        )  # fmt: skip
        return self.guided.client.get(f"/internal/v1/guided-start/plans/{self.id}/selection", headers={"Authorization": f"Bearer {token}"})  # fmt: skip


@pytest.fixture
def piloted() -> Piloted:
    return Piloted()


def test_with_nothing_passing_it_waits_in_cash_and_names_a_strategy_the_day_one_passes(piloted: Piloted) -> None:  # fmt: skip
    first = piloted.on()
    assert first["status"] == "ON" and first["selected_candidate_id"] is None
    assert first["simulated"] is True and "nothing is bought" in first["plain"]
    assert piloted.day(hours=1) == [], "not due before a day has passed"
    assert piloted.day() == ["CHECKED"]
    waiting = piloted.state()
    assert waiting["selected_candidate_id"] is None and waiting["checks_made"] == 1
    assert [r["suitable"] for r in waiting["results"]] == [False] * 2
    assert len(waiting["changes"]) == 1, "a day without a change is no change"

    piloted.repeats.passes = {piloted.version(1): "4"}
    assert piloted.day() == ["CHECKED"]
    named = piloted.state()
    assert named["selected_candidate_id"] == piloted.candidates[1]["candidate_id"]
    assert named["practice"] is False and "not a forecast of profit" in named["plain"]
    assert piloted.selection().json()["strategy_version_id"] == piloted.version(1)


def test_a_strategy_that_still_passes_stays_and_one_that_fails_is_replaced_with_the_reason(piloted: Piloted) -> None:  # fmt: skip
    piloted.on()
    piloted.repeats.passes = {piloted.version(1): "6"}
    piloted.day()
    piloted.repeats.passes = {piloted.version(0): "2", piloted.version(1): "6"}
    piloted.day()
    assert piloted.state()["selected_candidate_id"] == piloted.candidates[1]["candidate_id"], "no swap for a smaller fall"  # fmt: skip
    # It still passes the gate, but fell further than the person accepts.
    piloted.repeats.passes = {piloted.version(0): "2", piloted.version(1): "11"}
    piloted.day()
    after = piloted.state()
    assert after["selected_candidate_id"] == piloted.candidates[0]["candidate_id"]
    assert "no longer passes" in after["changes"][0]["plain"]
    assert "more than you accept" in after["changes"][0]["plain"]
    piloted.repeats.passes = {}
    piloted.day()
    assert piloted.state()["selected_candidate_id"] is None
    assert piloted.selection().json()["strategy_version_id"] is None


def test_practice_runs_only_when_allowed_is_labelled_and_gives_way_to_one_that_passes(piloted: Piloted) -> None:  # fmt: skip
    first = piloted.on(practice=True)
    assert first["practice"] is True and "did not pass" in first["plain"]
    piloted.day()
    assert piloted.state()["selected_candidate_id"] == first["selected_candidate_id"]
    other = next(n for n, c in enumerate(piloted.candidates) if c["candidate_id"] != first["selected_candidate_id"])  # fmt: skip
    piloted.repeats.passes = {piloted.version(other): "3"}
    piloted.day()
    after = piloted.state()
    assert after["practice"] is False
    assert after["selected_candidate_id"] == piloted.candidates[other]["candidate_id"]


def test_a_check_that_cannot_be_made_is_no_verdict_and_the_name_lapses(piloted: Piloted) -> None:
    piloted.on()
    piloted.repeats.passes = {piloted.version(1): "4"}
    piloted.day()
    checked = piloted.guided.now
    piloted.repeats.down = {piloted.version(1)}
    assert piloted.day() == ["COULD_NOT_CHECK"]
    state = piloted.state()
    assert state["selected_candidate_id"] == piloted.candidates[1]["candidate_id"]
    assert state["results"][1]["suitable"] is None and state["checks_made"] == 1
    until = datetime.fromisoformat(piloted.selection().json()["valid_until"])
    assert until == checked + VALID_FOR, "a failed check does not make the name last longer"
    assert piloted.day(hours=6) == ["COULD_NOT_CHECK"], "tried again the same day"
    piloted.repeats.down = set()
    assert piloted.day(hours=6) == ["CHECKED"]
    assert datetime.fromisoformat(piloted.state()["valid_until"]) == piloted.guided.now + VALID_FOR


def test_a_repeat_of_other_rules_than_the_bot_runs_counts_for_nothing(piloted: Piloted) -> None:
    piloted.on()
    piloted.repeats.passes = {piloted.version(1): "4"}
    piloted.repeats.other_rules = True
    assert piloted.day() == ["COULD_NOT_CHECK"]
    assert piloted.state()["selected_candidate_id"] is None


@pytest.mark.parametrize(
    ("version", "named", "counted"),
    [
        ("guided-start@2", True, ""),
        ("guided-start@3", False, "2 strategies were tried and"),
        ("guided-start@4", False, "22 strategies were tried, 20 of them before this list was made"),
        ("guided-start@5", False, "60 strategies were tried, 58 of them before this list was made"),
    ],
)
def test_a_plan_is_checked_by_the_rules_it_was_made_with(piloted: Piloted, version: str, named: bool, counted: str) -> None:  # fmt: skip
    """An autopilot from before the number of strategies was counted goes on as the person
    approved it. A newer one names nothing that only just passed."""

    def made_with(plan: models.GuidedStartPlan) -> models.GuidedStartPlan:
        return models.GuidedStartPlan.model_validate({**plan.model_dump(by_alias=True), "rules_version": version})  # fmt: skip

    plans = piloted.guided.app.state.guided_plans
    asyncio.run(plans.change(piloted.guided.tenant, piloted.id, made_with))
    piloted.on()
    piloted.repeats.passes = {piloted.version(1): "4"}
    piloted.repeats.result, piloted.repeats.low = "40", "5"
    assert piloted.day() == ["CHECKED"]
    state = piloted.state()
    assert (state["selected_candidate_id"] is not None) is named
    assert state["results"][1]["suitable"] is named
    assert named or counted in state["results"][1]["plain"]


def test_turning_it_off_is_final_and_wins_over_a_check_under_way(piloted: Piloted) -> None:
    piloted.on()
    piloted.repeats.passes = {piloted.version(1): "4"}

    async def off() -> None:
        assert (await asyncio.to_thread(piloted.ask, "/off")).status_code == 200

    piloted.repeats.meanwhile = off
    piloted.day()
    state = piloted.state()
    assert state["status"] == "OFF" and state["selected_candidate_id"] is None
    assert piloted.day() == [], "never checked again"
    assert piloted.ask("/off").status_code == 200, "safe to repeat"
    assert piloted.ask().status_code == 409, "going on needs a new guided start"


def test_the_permission_ends_by_itself(piloted: Piloted) -> None:
    piloted.on(practice=True)
    assert piloted.day(days=31) == ["ENDED"]
    state = piloted.state()
    assert state["status"] == "OFF" and "run its time" in state["plain"]


def test_only_the_author_turns_it_on_and_only_the_order_manager_reads_the_choice(piloted: Piloted) -> None:  # fmt: skip
    assert piloted.selection().status_code == 404, "no autopilot yet"
    assert piloted.ask("/off").status_code == 409
    assert piloted.ask(subject=new_id("user"), role=R.TENANT_ADMIN).status_code == 403
    assert piloted.ask(role=R.RISK_OFFICER).status_code == 403
    assert piloted.ask(tenant=new_id("tenant")).status_code == 404
    piloted.on()
    assert piloted.on()["changes"] == piloted.state()["changes"], "asking again changes nothing"
    assert piloted.ask(practice=True).status_code == 409, "a wider permission is a new one"
    assert piloted.selection(service="ledger").status_code == 403
    assert piloted.selection(tenant=new_id("tenant")).status_code == 404
    path = f"/internal/v1/guided-start/plans/{piloted.id}/selection"
    assert piloted.guided.client.get(path, headers=piloted.guided.headers()).status_code == 403
    found = piloted.selection().json()
    assert found["created_by"] == piloted.guided.user and len(found["strategy_version_ids"]) == 2
    # An overseer may always stop it.
    assert piloted.ask("/off", subject=new_id("user"), role=R.TENANT_ADMIN).status_code == 200


@given(
    figures=st.lists(st.tuples(st.booleans(), st.decimals(min_value=0, max_value=60, places=1), st.integers(0, 40)), min_size=1, max_size=6),
    current=st.integers(0, 6), practice=st.booleans(), allow=st.booleans(),
)  # fmt: skip
def test_nothing_that_failed_is_ever_named_except_as_allowed_practice(
    figures: list[tuple[bool, Decimal, int]], current: int, practice: bool, allow: bool
) -> None:
    found = [
        candidate(candidate_id=f"c{n}", verdict="PASSES_RESEARCH_GATE" if ok else "BASELINE_STRONGER", worst_fall_pct=str(fall), trades=trades)
        for n, (ok, fall, trades) in enumerate(figures)
    ]  # fmt: skip
    now = f"c{current}" if current < len(found) else None
    named, as_practice = rules.keep_or_choose(found, now, practice=practice, allow_practice=allow)
    suitable = {c.candidate_id for c in found if c.suitable}
    if named is None:
        assert not suitable and as_practice is False
    elif as_practice:
        assert allow and not suitable
    else:
        assert named in suitable
        assert now not in suitable or practice or named == now


async def test_the_checker_reads_only_which_plans_are_due_and_changes_a_plan_one_at_a_time() -> None:  # fmt: skip
    piloted = await asyncio.to_thread(Piloted)
    await asyncio.to_thread(piloted.on)
    plan = models.GuidedStartPlan.model_validate(await asyncio.to_thread(piloted.guided.read, piloted.id))  # fmt: skip
    database = testing.postgres().create_database()
    await migrate(database.service_dsn("research"), service="research", directory=cli.migrations_directory())  # fmt: skip
    db = Database(database.service_dsn("research"), service="research")
    store, tenant = PostgresGuidedStore(db, next_check), new_id("tenant")
    try:
        await store.put(tenant, plan)
        due = next_check(plan)
        assert due is not None
        assert await store.due(due - timedelta(seconds=1), 10) == []
        assert await store.due(due, 10) == [(tenant, plan.guided_start_id)]
        async with db.no_tenant() as conn:
            rows = await (await conn.execute("SELECT 1 FROM guided_starts")).fetchall()
            assert rows == [], "without the checker's mark nothing is visible"
        assert await store.change(new_id("tenant"), plan.guided_start_id, lambda p: p) is None

        def count(kept: models.GuidedStartPlan) -> models.GuidedStartPlan:
            assert kept.autopilot is not None
            kept.autopilot.checks_made += 1
            return kept

        await asyncio.gather(*(store.change(tenant, plan.guided_start_id, count) for _ in range(5)))
        after = await store.get(tenant, plan.guided_start_id)
        assert after is not None and after.autopilot is not None
        assert after.autopilot.checks_made == 5
    finally:
        await db.close()
