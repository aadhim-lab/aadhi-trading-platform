"""Guided start, the daily check: the test behind a suggestion is repeated on newer
prices, and when its reasons end one event says so. Research controls no bot."""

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
from aadhi_research.guided.ports import (
    InMemoryGuidedStore,
    PostgresGuidedStore,
)
from aadhi_research.guided.service import GuidedStartService
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from .test_guided_start import Guided

D = Decimal
R = models.Role
pytestmark = [pytest.mark.req("V3-08.10", "V3-25.01"), pytest.mark.at("AT-04", "AT-14")]


@dataclass
class Run:
    """The part of a monitoring run a check reads."""

    strategy_version_id: str
    spec_hash: str
    tested_to: datetime
    assessment: models.BacktestAssessment
    out_of_sample: models.BacktestMetrics | None
    result_hash: str


class Repeat:
    """Stands in for the monitoring run of the backtest service: the plan's own test, with
    the result this test wants the newer prices to give."""

    def __init__(self) -> None:
        self.guided: Guided | None = None
        self.verdict = "PASSES_RESEARCH_GATE"
        self.fall = "4"
        self.fails: ApiError | None = None
        self.other_rules = False
        self.no_fresh_part = False
        self.asked: list[tuple[str, str]] = []

    async def monitor(self, tenant_id: str, backtest_id: str) -> Run:
        assert self.guided is not None
        self.asked.append((tenant_id, backtest_id))
        if self.fails:
            raise self.fails
        first = await self.guided.store.get_backtest(tenant_id, backtest_id)
        assert first is not None and first.out_of_sample is not None and first.assessment is not None  # fmt: skip
        return Run(
            strategy_version_id=first.request.strategy_version_id,
            spec_hash="f" * 64 if self.other_rules else str(first.spec_hash),
            tested_to=self.guided.now,
            assessment=models.BacktestAssessment.model_validate({**first.assessment.model_dump(by_alias=True), "verdict": self.verdict}),
            out_of_sample=None if self.no_fresh_part else models.BacktestMetrics.model_validate({**first.out_of_sample.model_dump(by_alias=True), "max_drawdown_pct": self.fall}),
            result_hash="a" * 64,
        )  # fmt: skip


class Watched:
    """A finished plan in which one tested candidate passed, as real prices might give."""

    def __init__(self) -> None:
        self.repeat = Repeat()
        self.guided = Guided(monitor=self.repeat)
        self.repeat.guided = self.guided
        self.service: GuidedStartService = self.guided.app.state.guided
        self.plans: InMemoryGuidedStore = self.guided.app.state.guided_plans
        plan = models.GuidedStartPlan.model_validate(self.guided.plan(market="SHARES"))
        tested = [c for c in plan.candidates if c.status.value == "TESTED"]
        self.passed, self.practice = tested[0].candidate_id, plan.practice_candidate_id
        assert self.practice is not None
        plan = models.GuidedStartPlan.model_validate({**plan.model_dump(by_alias=True), "outcome": "SUGGESTED", "suggested_candidate_id": self.passed})  # fmt: skip
        asyncio.run(self.plans.put(self.guided.tenant, plan))
        self.id = plan.guided_start_id
        self.bot = new_id("bot")

    def watch(self, candidate: str | None = None, bot: str | None = None, **kwargs: Any) -> Any:
        return self.guided.client.post(
            f"/v1/guided-start/plans/{self.id}/watch",
            json={"candidate_id": candidate or self.passed, "bot_id": bot or self.bot},
            headers=kwargs.pop("headers", None) or self.guided.headers(**kwargs),
        )

    def later(self, **delta: float) -> None:
        self.guided.now += timedelta(**delta)

    def pump(self) -> dict[str, str]:
        return asyncio.run(worker.pump(self.service))

    def state(self) -> dict[str, Any]:
        return self.guided.read(self.id)["watch"]  # type: ignore[no-any-return]


@pytest.fixture
def watched() -> Watched:
    return Watched()


def test_the_bot_of_the_suggestion_is_watched_and_says_it_is_advice(watched: Watched) -> None:
    assert watched.guided.read(watched.id)["watch"] is None
    done = watched.watch()
    assert done.status_code == 200, done.text
    watch = done.json()["watch"]
    chosen = next(c for c in done.json()["candidates"] if c["candidate_id"] == watched.passed)
    assert watch["status"] == "WATCHING" and watch["practice"] is False and watch["simulated"] is True  # fmt: skip
    assert (watch["bot_id"], watch["strategy_version_id"], watch["spec_hash"]) == (watched.bot, chosen["strategy_version_id"], chosen["spec_hash"])  # fmt: skip
    assert "advice on top of the bot's loss limit and the risk checks" in watch["plain"]
    assert "It can be late" in watch["plain"]


def test_a_practice_bot_is_not_watched_because_it_never_had_reasons(watched: Watched) -> None:
    watch = watched.watch(candidate=watched.practice).json()["watch"]
    assert watch["status"] == "NOT_WATCHED" and watch["practice"] is True
    assert "did not pass" in watch["plain"] and "loss limit" in watch["plain"]
    watched.later(days=3)
    assert watched.pump() == {} and watched.repeat.asked == []


def test_only_the_author_registers_one_bot_for_a_candidate_the_plan_named(watched: Watched) -> None:
    other = next(c["candidate_id"] for c in watched.guided.read(watched.id)["candidates"] if c["candidate_id"] not in {watched.passed, watched.practice})  # fmt: skip
    assert watched.watch(candidate=other).status_code == 422
    assert watched.watch(subject=new_id("user"), role=R.TENANT_ADMIN).status_code == 403
    assert watched.watch(tenant=new_id("tenant")).status_code == 404
    assert watched.watch(role=R.RISK_OFFICER).status_code == 403
    assert watched.guided.read(watched.id)["watch"] is None
    headers = watched.guided.headers()
    first = watched.watch(headers=headers)
    assert first.status_code == 200 and watched.watch(headers=headers).json() == first.json()
    assert watched.watch().status_code == 200, "the same bot again changes nothing"
    assert watched.watch(bot=new_id("bot")).status_code == 409


def test_a_tenant_in_the_body_is_refused(watched: Watched) -> None:
    refused = watched.guided.client.post(
        f"/v1/guided-start/plans/{watched.id}/watch", headers=watched.guided.headers(),
        json={"candidate_id": watched.passed, "bot_id": watched.bot, "tenant_id": new_id("tenant")},
    )  # fmt: skip
    assert refused.status_code == 422


def test_the_test_is_repeated_once_a_day_and_nothing_happens_while_it_holds(watched: Watched) -> None:  # fmt: skip
    watched.watch()
    assert watched.pump() == {}, "not on the first day"
    watched.later(days=1, minutes=1)
    assert watched.pump() == {watched.id: "HOLDS"}
    [(tenant, backtest)] = watched.repeat.asked
    chosen = next(c for c in watched.guided.read(watched.id)["candidates"] if c["candidate_id"] == watched.passed)  # fmt: skip
    assert (tenant, backtest) == (watched.guided.tenant, chosen["backtest_id"])
    state = watched.state()
    assert (state["status"], state["last_check"]) == ("WATCHING", "HOLDS") and state["last_result_hash"] == "a" * 64 and state["last_tested_to"]  # fmt: skip
    assert watched.pump() == {}, "not twice on one day"
    watched.later(days=1)
    assert watched.pump() == {watched.id: "HOLDS"}
    assert watched.plans.events == []


@pytest.mark.parametrize(
    "verdict, fall, code, words",
    [
        ("NOT_PROFITABLE_AFTER_COSTS", "4", "NO_LONGER_PASSES_GATE", "no longer passes the research check"),
        ("PASSES_RESEARCH_GATE", "10.01", "FALL_ABOVE_ACCEPTED_LOSS", "fell by 10.01%, above the 10% you accept"),
    ],
)  # fmt: skip
def test_when_the_reasons_end_one_event_names_the_bot_and_the_plan_is_checked_no_more(
    watched: Watched, verdict: str, fall: str, code: str, words: str
) -> None:
    watched.watch()
    watched.repeat.verdict, watched.repeat.fall = verdict, fall
    watched.later(days=1, minutes=1)
    assert watched.pump() == {watched.id: "ENDED"}
    state = watched.state()
    assert (state["status"], state["reason_code"], state["last_check"]) == ("REASONS_ENDED", code, "ENDED")  # fmt: skip
    assert words in state["plain"] and "Only you can start it again" in state["plain"]
    assert "advice on top of" in state["plain"] and state["ended_at"]
    [event] = watched.plans.events
    assert event.event_type == "guided.reasons_ended/v1" and event.tenant_id == watched.guided.tenant  # fmt: skip
    assert event.simulated is True
    payload = event.payload
    assert payload == {
        "guided_start_id": watched.id, "bot_id": watched.bot,
        "strategy_version_id": state["strategy_version_id"], "spec_hash": state["spec_hash"],
        "reason_code": code, "plain": payload["plain"], "ended_at": payload["ended_at"],
        "simulated": True,
    }  # fmt: skip
    assert words in payload["plain"] and "tenant_id" not in payload
    # The event reaches the outbox the relay reads, and is never published a second time.
    assert [e.event_id for e in watched.guided.store._outbox if e.event_type == event.event_type] == [event.event_id]  # fmt: skip
    watched.repeat.verdict, watched.repeat.fall = "PASSES_RESEARCH_GATE", "4"
    for _ in range(3):
        watched.later(days=1)
        assert watched.pump() == {}
    assert asyncio.run(watched.service.check(watched.guided.tenant, watched.id)) == "SKIPPED"
    assert len(watched.plans.events) == 1 and watched.state()["status"] == "REASONS_ENDED"


def test_a_fall_exactly_at_the_accepted_loss_still_holds(watched: Watched) -> None:
    watched.watch()
    watched.repeat.fall = "10"
    watched.later(days=1, minutes=1)
    assert watched.pump() == {watched.id: "HOLDS"}


@pytest.mark.parametrize("why", ["prices", "rules", "no fresh part"])
def test_a_check_that_cannot_be_made_ends_nothing_and_is_tried_again(watched: Watched, why: str) -> None:  # fmt: skip
    """No verdict is no reason: a missing repeat never stops a bot."""
    watched.watch()
    watched.repeat.verdict = "NOT_PROFITABLE_AFTER_COSTS"
    if why == "prices":
        watched.repeat.fails = ApiError.forbidden()
    elif why == "rules":
        watched.repeat.other_rules = True
    else:
        watched.repeat.no_fresh_part = True
    watched.later(days=1, minutes=1)
    assert watched.pump() == {watched.id: "COULD_NOT_CHECK"}
    state = watched.state()
    assert (state["status"], state["last_check"], state["reason_code"]) == ("WATCHING", "COULD_NOT_CHECK", None)  # fmt: skip
    assert watched.plans.events == []
    watched.repeat.fails, watched.repeat.other_rules, watched.repeat.no_fresh_part = None, False, False  # fmt: skip
    watched.later(days=1)
    assert watched.pump() == {watched.id: "ENDED"}


def test_one_failing_plan_does_not_stop_the_round(watched: Watched) -> None:
    watched.watch()

    async def broken(tenant_id: str, backtest_id: str) -> Run:
        raise RuntimeError("boom")

    watched.repeat.monitor = broken  # type: ignore[method-assign]
    watched.later(days=1, minutes=1)
    assert watched.pump() == {watched.id: "FAILED"}
    assert watched.state()["status"] == "WATCHING" and watched.plans.events == []


def test_the_review_reads_only_the_gate_and_the_fall() -> None:
    """A repeat that passes and stays within the loss holds whatever its return is."""
    guided = Guided()
    plan = guided.plan(market="SHARES")
    tested = next(c for c in plan["candidates"] if c["status"] == "TESTED")
    first = asyncio.run(guided.store.get_backtest(guided.tenant, tested["backtest_id"]))
    assert first is not None and first.assessment is not None and first.out_of_sample is not None

    def review(verdict: str, fall: str, ret: str) -> Any:
        assessment = models.BacktestAssessment.model_validate({**first.assessment.model_dump(by_alias=True), "verdict": verdict})  # fmt: skip
        metrics = models.BacktestMetrics.model_validate({**first.out_of_sample.model_dump(by_alias=True), "max_drawdown_pct": fall, "return_pct": ret})  # fmt: skip
        return rules.review(assessment, metrics, D(10))

    assert review("PASSES_RESEARCH_GATE", "9", "-50") is None
    assert review("PASSES_RESEARCH_GATE", "9", "500") is None
    ended = review("BASELINE_STRONGER", "1", "500")
    assert ended is not None and ended[0].value == "NO_LONGER_PASSES_GATE"


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    asyncio.run(migrate(db.service_dsn("research"), service="research", directory=cli.migrations_directory()))  # fmt: skip
    return db


async def test_postgres_finds_due_plans_of_every_tenant_and_stores_the_event_with_the_change(
    database: testing.TestDatabase,
) -> None:
    guided = await asyncio.to_thread(Watched)
    await asyncio.to_thread(guided.watch)
    plan = await guided.plans.get(guided.guided.tenant, guided.id)
    assert plan is not None and plan.watch is not None
    pg = Database(database.service_dsn("research"), service="research")
    store = PostgresGuidedStore(pg)
    one, two = new_id("tenant"), new_id("tenant")
    try:
        unwatched = plan.model_copy(update={"guided_start_id": new_id("guided_start"), "watch": None})  # fmt: skip
        await store.put(one, plan)
        await store.put(two, plan)
        await store.put(two, unwatched)
        start = plan.watch.started_at
        assert await store.due(start + timedelta(hours=23), 10) == []
        due = await store.due(start + timedelta(days=1), 10)
        assert sorted(due) == sorted([(one, plan.guided_start_id), (two, plan.guided_start_id)])
        assert len(await store.due(start + timedelta(days=1), 1)) == 1
        # Without the checker's setting a session with no tenant sees nothing at all.
        async with pg.no_tenant() as conn:
            rows = await (await conn.execute("SELECT count(*) AS n FROM guided_starts")).fetchone()
        assert rows is not None and rows["n"] == 0

        service = guided.service
        service._plans = store  # the same service, on PostgreSQL
        guided.repeat.verdict = "NOT_PROFITABLE_AFTER_COSTS"
        # The repeat reads the plan's first test from the memory store under the plan's own tenant.
        real_monitor = guided.repeat.monitor

        async def as_first_tenant(tenant_id: str, backtest_id: str) -> Run:
            return await real_monitor(guided.guided.tenant, backtest_id)

        guided.repeat.monitor = as_first_tenant  # type: ignore[method-assign]
        guided.later(days=1, minutes=1)
        assert await service.check(one, plan.guided_start_id) == "ENDED"
        async with pg.tenant(one) as conn:
            sent = await (await conn.execute("SELECT topic, envelope FROM outbox WHERE tenant_id = %s", [one])).fetchall()  # fmt: skip
        assert [row["topic"] for row in sent] == ["guided.reasons_ended/v1"]
        assert sent[0]["envelope"]["payload"]["bot_id"] == plan.watch.bot_id
        async with pg.tenant(two) as conn:
            none = await (await conn.execute("SELECT count(*) AS n FROM outbox")).fetchone()
        assert none is not None and none["n"] == 0
        assert await store.due(guided.guided.now, 10) == [(two, plan.guided_start_id)]
    finally:
        await pg.close()
