"""Bots of a guided start's autopilot: only the named strategy buys, and only once every
other bot of the plan has sold. Buying can be taken away from a bot, selling never."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots import core
from aadhi_sdk import testing
from aadhi_sdk.ids import new_id

from .test_bots import DCA, TREND, BotWorld, spec_of
from .test_bots import world as _world

pytestmark = [pytest.mark.req("V3-01.10", "V3-09.25"), pytest.mark.at("AT-05", "AT-06")]

world = _world
EXIT = spec_of("DCA", {"amount": "5000", "every_bars": 1, "max_buys": 3, "take_profit_pct": "5"})


class Plan:
    """Two strategies of one guided start, each with its bot, under one mandate."""

    def __init__(self, world: BotWorld, first: dict[str, Any] = DCA, second: dict[str, Any] = TREND) -> None:  # fmt: skip
        self.w, self.id = world, new_id("guided_start")
        self.versions = [world.registry.add(first), world.registry.add(second)]
        self.owner = _subject(world)
        self.name(None)
        self.mandate = world.mandate(self.versions[0], strategy_version_ids=self.versions)
        self.bots = [self.add(version)["bot_id"] for version in self.versions]
        for bot in self.bots:
            world.act(bot, "start")

    def add(self, version: str, *, expect: int = 201, **changes: Any) -> dict[str, Any]:
        fields = {"version_id": version, "mandate_id": self.mandate, "guided_start_id": self.id}
        return self.w.create({}, expect=expect, **(fields | changes))

    def name(self, index: int | None, **changes: Any) -> None:
        """What research answers from now on."""
        base: dict[str, Any] = {
            "guided_start_id": self.id, "status": "ON", "created_by": self.owner,
            "strategy_version_ids": self.versions,
            "strategy_version_id": None if index is None else self.versions[index],
            "practice": False, "valid_until": self.w.h.clock() + timedelta(days=3),
            "plain": "", "simulated": True,
        }  # fmt: skip
        self.w.registry.autopilot = models.GuidedSelection.model_validate(base | changes)


def _subject(world: BotWorld) -> str:
    verifier = world.h.oms.verifier
    assert verifier is not None
    claims = asyncio.run(verifier.verify(world.trader["Authorization"].split()[1]))
    return str(claims.sub)


@pytest.fixture
def plan(world: BotWorld) -> Iterator[Plan]:
    world.history("100", "100", "100", "100", "100")
    yield Plan(world)


def sides(world: BotWorld, bot: str) -> list[str]:
    return [order["intent"]["side"] for order in world.orders(bot)]


def test_only_the_named_strategy_buys(world: BotWorld, plan: Plan) -> None:
    dca, _ = plan.bots
    assert world.tick(dca) == "NO_ACTION"
    waiting = world.get(dca)
    assert waiting["state"] == "RUNNING" and waiting["guided_start_id"] == plan.id
    assert "buys nothing" in waiting["stand_by_reason"] and world.orders(dca) == []
    plan.name(1)
    assert world.step(dca, "100") == "NO_ACTION"
    assert "another strategy" in world.get(dca)["stand_by_reason"]
    plan.name(0)
    assert world.step(dca, "100") == "ORDERED"
    assert world.get(dca)["stand_by_reason"] is None and sides(world, dca) == ["BUY"]


@pytest.mark.parametrize("why", ["lapsed", "off", "gone", "no answer"])
def test_silence_or_an_end_takes_buying_away(world: BotWorld, plan: Plan, why: str) -> None:
    dca, _ = plan.bots
    plan.name(0)
    if why == "lapsed":
        plan.name(0, valid_until=world.h.clock())
    elif why == "off":
        plan.name(0, status="OFF")
    elif why == "gone":
        world.registry.autopilot = None
    else:
        world.registry.autopilot_down = True
    world.tick(dca)
    assert world.orders(dca) == [] and world.get(dca)["stand_by_reason"]
    assert world.get(dca)["state"] == "RUNNING"


def test_a_bot_no_longer_named_still_sells_and_only_then_may_the_next_one_buy(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100", "100", "100", "100")
    plan = Plan(world, EXIT, DCA)
    old, new = plan.bots
    plan.name(0)
    assert world.tick(old) == "ORDERED"
    plan.name(1)
    assert world.step(old, "100") == "NO_ACTION", "it buys no more"
    assert world.tick(new) == "NO_ACTION"
    assert "still holds" in world.get(new)["stand_by_reason"] and world.orders(new) == []
    # The old bot reaches the exit of its own rules and sells everything.
    assert world.step(old, "120") == "ORDERED"
    assert sides(world, old) == ["BUY", "SELL"] and world.get(old)["holdings"] == []
    assert world.tick(new) in {"ORDERED", "IDLE"}
    world.step(new, "120")
    assert "BUY" in sides(world, new) and world.get(new)["stand_by_reason"] is None


def test_a_stored_plan_is_finished_without_its_buys_once_the_bot_stands_by(
    world: BotWorld, plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service stopped after planning a buy. Meanwhile another strategy was named."""
    dca, _ = plan.bots
    plan.name(0)
    real = world.h.oms.process

    async def dies(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the process stopped here")

    monkeypatch.setattr(world.h.oms, "process", dies)
    assert world.tick(dca) == "FAILED"
    monkeypatch.setattr(world.h.oms, "process", real)
    plan.name(1)
    world.tick(dca)
    world.tick(dca)
    (order,) = world.orders(dca)
    # It never reached risk or the venue; it ends at its expiry and is never sent.
    assert order["state"] in ("CREATED", "EXPIRED") and order["cancel_requested"] is True
    assert Decimal(order["filled_quantity"]) == 0
    assert world.get(dca)["holdings"] == []


@pytest.mark.parametrize("then", ["another is named", "it goes on", "a person pauses it"])
def test_a_buy_sent_by_a_pass_that_was_cut_off_is_in_the_book_once(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """The service stopped after the venue filled the buy and before the book was saved."""
    world.history("100", "100", "100", "100", "100")
    plan = Plan(world, EXIT, DCA)
    old, new = plan.bots
    plan.name(0)
    real = world.h.oms.process

    async def dies_after(*args: Any, **kwargs: Any) -> Any:
        await real(*args, **kwargs)
        raise RuntimeError("the process stopped here")

    monkeypatch.setattr(world.h.oms, "process", dies_after)
    assert world.tick(old) == "FAILED"
    monkeypatch.setattr(world.h.oms, "process", real)
    (order,) = world.orders(old)
    bought = Decimal(order["filled_quantity"])
    assert bought > 0 and world.get(old)["holdings"] == []
    if then != "it goes on":
        plan.name(1)
        # The other bot sees it before the first one has looked again.
        world.tick(new)
        assert world.orders(new) == [] and "still holds" in world.get(new)["stand_by_reason"]
    if then == "a person pauses it":
        world.act(old, "pause")
        world.tick(old)
        assert [Decimal(h["quantity"]) for h in world.get(old)["holdings"]] == [bought]
        world.act(old, "resume")
    world.tick(old)
    world.tick(old)
    assert [Decimal(h["quantity"]) for h in world.get(old)["holdings"]] == [bought]
    assert len(world.orders(old)) == 1
    if then == "it goes on":
        return
    world.tick(new)
    assert world.orders(new) == []
    assert world.step(old, "120") == "ORDERED"
    assert sides(world, old) == ["BUY", "SELL"] and world.get(old)["holdings"] == []


def test_a_resting_buy_leaves_the_market_when_the_bot_stands_by(world: BotWorld) -> None:
    grid = spec_of("GRID", {"lower": "80", "upper": "120", "levels": 5, "order_amount": "2000"})
    world.history("100", "100", "100")
    plan = Plan(world, grid, DCA)
    bot = plan.bots[0]
    plan.name(0)
    assert world.tick(bot) == "ORDERED"
    assert [o["state"] for o in world.orders(bot) if o["intent"]["side"] == "BUY"].count("WORKING") > 0  # fmt: skip
    plan.name(1)
    world.tick(bot)
    world.tick(bot)
    assert all(o["state"] != "WORKING" for o in world.orders(bot) if o["intent"]["side"] == "BUY")


def test_the_autopilot_never_starts_a_bot_a_person_or_a_halt_stopped(world: BotWorld, plan: Plan) -> None:  # fmt: skip
    dca, _ = plan.bots
    world.act(dca, "pause")
    plan.name(0)
    world.bar("100")
    assert world.tick(dca) == "SETTLED"
    assert world.get(dca)["state"] == "PAUSED" and world.orders(dca) == []


def test_the_bots_of_a_plan_share_one_permission_and_belong_to_its_maker(world: BotWorld, plan: Plan) -> None:  # fmt: skip
    third = world.registry.add(EXIT)
    plan.add(third, expect=422)  # not a strategy of the plan
    plan.add(plan.versions[0], expect=409)  # it has its bot already
    plan.versions.append(third)
    plan.name(None)
    own = world.mandate(third)
    plan.add(third, expect=409, mandate_id=own)
    plan.name(None, status="OFF")
    plan.add(third, expect=409)
    plan.name(None, created_by=new_id("user"))
    plan.add(third, expect=404)
    world.registry.autopilot_down = True
    plan.add(third, expect=503)


@pytest.mark.req("V3-09.07")
def test_a_bot_of_a_plan_trades_exactly_the_instruments_its_strategy_was_tested_on(world: BotWorld) -> None:  # fmt: skip
    """A test on four coins says nothing about one of them alone. An older app that names only
    the first instrument is refused by the server, whatever its screen showed."""
    other = world.h.market.add("OTHER")
    both = [world.instrument, other]
    plan = Plan.__new__(Plan)
    plan.w, plan.id, plan.owner = world, new_id("guided_start"), _subject(world)
    plan.versions = [world.registry.add(TREND)]
    tested = [{"strategy_version_id": plan.versions[0], "instrument_ids": both}]
    plan.name(None, tested=tested)
    plan.mandate = world.mandate(plan.versions[0], *both)
    fewer = plan.add(plan.versions[0], expect=422)
    assert "exactly the instruments" in fewer["detail"]
    plan.add(plan.versions[0], expect=422, instrument_ids=[other])
    made = plan.add(plan.versions[0], instrument_ids=[other, world.instrument])
    assert sorted(made["instrument_ids"]) == sorted(both) and made["guided_start_id"] == plan.id


def test_the_bots_of_a_plan_count_as_one_towards_what_an_account_can_have(world: BotWorld, plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """They take turns, so a plan with many strategies does not use up the account's bots, and
    a plan that has begun can always finish its set."""
    monkeypatch.setattr(core, "MAX_BOTS_PER_ACCOUNT", 2)
    alone = {"version_id": world.registry.add(DCA)}
    alone["mandate_id"] = world.mandate(alone["version_id"])
    world.create({}, **alone)
    world.create({}, expect=409, **alone)
    third = world.registry.add(EXIT)
    plan.versions.append(third)
    plan.name(None)
    made = plan.add(third)
    assert made["guided_start_id"] == plan.id


def test_a_change_is_told_once_and_other_bots_are_not_touched(world: BotWorld, plan: Plan, database: testing.TestDatabase) -> None:  # fmt: skip
    dca, _ = plan.bots
    for _ in range(3):
        world.tick(dca)
    told = [r for r in world.runs(dca) if "buys nothing" in r["summary"]]
    assert len(told) == 1
    alone = world.started(DCA)
    assert alone["guided_start_id"] is None and alone["stand_by_reason"] is None
    world.bar("100")
    assert world.tick(alone["bot_id"]) == "ORDERED"
