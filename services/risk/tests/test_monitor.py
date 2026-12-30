"""Loss limits watched after the trade: a limit reached between orders is noticed, told
once, and the orders that would add exposure are named for cancelling."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aadhi_risk import monitor
from aadhi_risk.ports import HttpMarketView
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

from .conftest import World

D = Decimal
pytestmark = pytest.mark.req("V3-06.10", "V3-11.07")


def check(world: World, headers: dict[str, str] | None = None) -> Any:
    return world.client.post(
        "/internal/v1/risk/limit-checks", headers=(headers or world.oms) | world.key()
    )


def reached(world: World) -> list[dict[str, Any]]:
    # Every connector and rule is in force here, so the short question names nothing.
    short = world.client.post(
        "/internal/v1/risk/limit-checks", params={"not_in_force_only": "true"},
        headers=world.oms | world.key(),
    )  # fmt: skip
    assert short.status_code == 200 and short.json() == {"items": [], "simulated": True}
    response = check(world)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["simulated"] is True
    items: list[dict[str, Any]] = body["items"]
    return items


def told(world: World) -> list[dict[str, Any]]:
    """What was published about loss limits, oldest first."""
    rows = world.sql(
        "SELECT envelope FROM outbox WHERE tenant_id = %s AND topic = %s ORDER BY outbox_id",
        [world.tenant, monitor.TOPIC],
    )
    return [row[0]["payload"] for row in rows]


def working(world: World, **fields: Any) -> dict[str, Any]:
    """An approved order that is resting at the venue."""
    decision = world.reserve(**fields)
    assert decision["outcome"] == "APPROVED", decision
    rid = decision["reservation"]["reservation_id"]
    assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code == 200
    return decision


def test_a_limit_reached_between_orders_is_told_once_and_names_what_adds_exposure(
    world: World,
) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="5")
    resting = working(world, quantity="1")
    assert reached(world) == [] and told(world) == []

    world.h.portfolio.set(world.account, "990000")  # prices alone: nobody sent an order
    [account] = reached(world)
    assert account["account_id"] == world.account and account["limits"] == ["MAX_DAILY_LOSS"]
    assert account["intent_ids"] == [resting["intent_id"]]
    [breach] = told(world)
    assert breach["state"] == "REACHED" and breach["sequence"] == 1
    assert (breach["limit"], breach["limit_value"], breach["observed"]) == ("MAX_DAILY_LOSS", "10000", "10000")  # fmt: skip
    assert breach["currency"] == "INR" and breach["simulated"] is True
    assert breach["account_id"] == world.account and breach["cleared_at"] is None

    # Looking again, and prices moving further, tells nobody a second time.
    world.h.portfolio.set(world.account, "985000")
    for _ in range(3):
        assert reached(world)[0]["limits"] == ["MAX_DAILY_LOSS"]
    assert told(world) == [breach]


def test_both_limits_are_told_apart_and_a_recovery_clears_each_once(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="2")
    working(world, quantity="1")
    world.h.portfolio.set(world.account, "975000")
    assert reached(world)[0]["limits"] == ["MAX_DAILY_LOSS", "MAX_DRAWDOWN_PCT"]
    first = told(world)
    assert [(b["limit"], b["state"], b["currency"]) for b in first] == [
        ("MAX_DAILY_LOSS", "REACHED", "INR"),
        ("MAX_DRAWDOWN_PCT", "REACHED", None),
    ]
    assert first[1]["limit_value"] == "2" and D(first[1]["observed"]) == D("2.5")

    world.h.portfolio.set(world.account, "999000")
    assert reached(world) == [] and reached(world) == []
    after = told(world)[2:]
    assert [(b["breach_id"], b["state"], b["sequence"], b["cleared_reason"]) for b in after] == [
        (first[0]["breach_id"], "CLEARED", 2, "RECOVERED"),
        (first[1]["breach_id"], "CLEARED", 2, "RECOVERED"),
    ]
    assert all(b["cleared_at"] for b in after)

    # Reached again is a new breach with a new ID.
    world.h.portfolio.set(world.account, "989000")
    assert reached(world)[0]["limits"] == ["MAX_DAILY_LOSS"]
    again = told(world)[-1]
    assert again["state"] == "REACHED" and again["breach_id"] != first[0]["breach_id"]


def test_a_new_day_and_a_changed_limit_end_a_breach_and_say_why(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    working(world, quantity="1")
    world.h.portfolio.set(world.account, "990000")
    assert reached(world)[0]["limits"] == ["MAX_DAILY_LOSS"]

    assert world.set_policy(version=1, max_daily_loss="20000", max_drawdown_pct="50").status_code == 200  # fmt: skip
    assert reached(world) == []
    assert told(world)[-1]["cleared_reason"] == "LIMIT_CHANGED"

    world.h.portfolio.set(world.account, "975000")
    assert reached(world)[0]["limits"] == ["MAX_DAILY_LOSS"]
    world.reserve(quantity="1")  # a decision notes the equity the next day starts from
    world.h.clock.advance(days=1)
    assert reached(world) == []
    assert told(world)[-1]["cleared_reason"] == "NEW_DAY"


def test_an_order_that_only_reduces_a_position_is_never_named(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    bought = world.reserve(quantity="10")
    rid = bought["reservation"]["reservation_id"]
    world.step(rid, "confirm", intent_hash=bought["intent_hash"])
    filled = world.step(rid, "release", reason="FILLED", fill_quantity="10", fill_price="100.00",
                        venue_execution_id="exec-1",
                        release_notional={"amount": "1000.00", "currency": "INR"})  # fmt: skip
    assert filled.status_code == 200, filled.text
    way_out = working(world, side="SELL", quantity="4", limit_price="100.05")
    more = working(world, quantity="1", limit_price="99.00")

    world.h.portfolio.set(world.account, "990000")
    [account] = reached(world)
    assert account["intent_ids"] == [more["intent_id"]]
    assert way_out["intent_id"] not in account["intent_ids"]


def test_an_unknown_account_value_opens_nothing_and_clears_nothing(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    working(world, quantity="1")
    world.h.portfolio.down = True
    assert reached(world) == [] and told(world) == []
    world.h.portfolio.down = False
    world.h.portfolio.set(world.account, "990000")
    assert len(reached(world)) == 1
    world.h.portfolio.down = True
    assert reached(world) == []  # nothing can be said now
    assert [b["state"] for b in told(world)] == ["REACHED"], "and nothing was cleared on a guess"


def test_one_account_without_an_answer_does_not_hide_the_others(world: World) -> None:
    """Values are asked for twenty accounts at a time. If that fails, each is asked for alone."""
    other = new_id("account")
    world.h.portfolio.set(other, "1000000")
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    working(world, quantity="1")
    assert reached(world) == []
    world.h.portfolio.set(world.account, "990000")

    world.h.portfolio.refuses = {world.account}
    assert len(reached(world)) == 1
    assert world.h.portfolio.asked[-1] == [world.account], "with one question, before alone"
    world.h.portfolio.down = True
    assert reached(world) == [] and [b["state"] for b in told(world)] == ["REACHED"]


def test_accounts_are_valued_twenty_at_a_time_and_none_is_left_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = [new_id("account") for _ in range(45)]
    seen: list[tuple[str, Any]] = []

    async def accounts(*_: Any) -> list[str]:
        return many

    async def account(_: Any, __: str, account_id: str, value: Any, ___: Any) -> None:
        seen.append((account_id, value.equity))

    monkeypatch.setattr(monitor, "_accounts", accounts)
    monkeypatch.setattr(monitor, "_account", account)
    for number, account_id in enumerate(many):
        world.h.portfolio.set(account_id, str(number))
    world.h.portfolio.asked.clear()
    assert asyncio.run(monitor.check(world.h.risk, world.tenant)) == []
    assert seen == [(account_id, D(n)) for n, account_id in enumerate(many)]
    assert [len(asked) for asked in world.h.portfolio.asked] == [20, 20, 5]

    # No joint answer: every account is still valued, each by itself.
    seen.clear()
    world.h.portfolio.refuses = set(many)
    asyncio.run(monitor.check(world.h.risk, world.tenant))
    assert seen == [(account_id, D(n)) for n, account_id in enumerate(many)]


def test_no_account_is_judged_on_a_value_that_waited_long(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prices of contracts can take two seconds for each account. The accounts still to come
    are then valued again, and what changed meanwhile counts."""
    many = [new_id("account") for _ in range(5)]
    seconds = 0.0
    seen: list[Any] = []

    async def accounts(*_: Any) -> list[str]:
        return many

    async def slow(*_: Any) -> dict[str, Any]:
        nonlocal seconds
        seconds += 1.5
        for account_id in many:
            world.h.portfolio.set(account_id, str(int(seconds * 10)))
        return {}

    async def account(_: Any, __: str, ___: str, value: Any, ____: Any) -> None:
        seen.append(value.equity)

    monkeypatch.setattr(monitor, "_accounts", accounts)
    monkeypatch.setattr(monitor, "_contract_quotes", slow)
    monkeypatch.setattr(monitor, "_account", account)
    monkeypatch.setattr(monitor, "time", SimpleNamespace(monotonic=lambda: seconds))
    for account_id in many:
        world.h.portfolio.set(account_id, "0")
    world.h.portfolio.asked.clear()
    asyncio.run(monitor.check(world.h.risk, world.tenant))
    assert world.h.portfolio.asked == [many, many[2:], many[4:]]
    assert seen == [D(0), D(0), D(30), D(30), D(60)]


def test_an_instrument_that_is_gone_does_not_hide_the_prices_of_the_others() -> None:
    """The data service answers 404 for all of a question with one instrument in it that is
    not the workspace's to see. Each is then asked for by itself."""
    asked: list[list[str]] = []
    gone, other = new_id("instrument"), new_id("instrument")

    class Tokens:
        async def token_for(self, _: str) -> str:
            return "token"

    def answer(request: httpx.Request) -> httpx.Response:
        ids = request.url.params["instrument_ids"].split(",")
        asked.append(ids)
        return httpx.Response(404 if gone in ids else 200, json={"items": []})

    view = HttpMarketView("http://data", Tokens(), transport=httpx.MockTransport(answer))  # type: ignore[arg-type]
    assert asyncio.run(view.quotes("ten_1", [gone])) == {}
    asked.clear()
    asyncio.run(monitor._quotes(view, "ten_1", [gone, other]))
    assert asked == [[gone, other], [gone], [other]]


def test_only_the_order_manager_asks_and_only_about_its_own_tenant(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    working(world, quantity="1")
    world.h.portfolio.set(world.account, "990000")
    assert check(world, world.trader).status_code == 403
    assert check(world, world.officer).status_code == 403
    assert check(world, world.h.service(world.tenant, "research")).status_code == 403
    elsewhere = world.client.post(
        "/internal/v1/risk/limit-checks",
        headers=world.h.service("ten_01hzzzzzzzzzzzzzzzzzzzzzzz") | world.key(),
    )
    assert elsewhere.status_code == 200 and elsewhere.json()["items"] == []
    assert told(world) == []
    assert len(reached(world)) == 1


def test_the_timer_finds_every_tenant_with_an_account_to_watch(world: World) -> None:
    world.set_policy(max_daily_loss="10000", max_drawdown_pct="50")
    working(world, quantity="1")
    world.h.portfolio.set(world.account, "990000")
    assert asyncio.run(monitor.check_all(world.h.risk)) >= 1
    assert [b["state"] for b in told(world)] == ["REACHED"]


@given(
    side=st.sampled_from(["BUY", "SELL"]),
    quantity=st.decimals(min_value="0.0001", max_value="1000", places=4),
    held=st.decimals(min_value="-1000", max_value="1000", places=4),
)
def test_an_order_adds_exposure_exactly_when_it_can_leave_the_position_larger(
    side: str, quantity: Decimal, held: Decimal
) -> None:
    after = held + (quantity if side == "BUY" else -quantity)
    if (side == "BUY") == (held >= 0):
        assert monitor.adds_exposure(side, quantity, held), "away from flat always adds"
    if (side == "BUY") != (held > 0) and held != 0 and quantity <= abs(held):
        assert not monitor.adds_exposure(side, quantity, held), "getting out never adds"
    assert monitor.adds_exposure(side, quantity, held) == (abs(after) > abs(held))
