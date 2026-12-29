"""Budgets for parts of an account's exposure: one venue, one kind of market, one currency,
one strategy, and the positions that move together (V3-11.04)."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk import budgets, engine
from aadhi_risk.budgets import Budgets, Exposure, Facts, Member, moves_with
from aadhi_risk.limits import effective, validate
from aadhi_risk.testing import limits as limit_wire
from aadhi_risk.testing import migrations_directory
from aadhi_risk.triggers import Day
from aadhi_sdk import testing
from aadhi_sdk.db import migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import World
from .test_engine import INSTRUMENT, LIMITS, failed, inputs, intent

pytestmark = pytest.mark.req("V3-11.04")

D = Decimal
START = date(2026, 11, 2)
# Daily moves in parts of a thousand. The second is unlike the first.
MOVES = [4, -3, 5, -2, 3, -5, 2, 4, -4, 1, -2, 5, -3, 2, -1, 3, -4, 2, 1, -3, 4, -2]
OTHER = [1, 2, -1, -2, 1, 2, -1, -2, 1, 2, -1, -2, 1, 2, -1, -2, 1, 2, -1, -2, 1, 2]


def days(moves: list[int], *, sign: int = 1, start: date = START, dated: bool = True) -> list[Day]:
    """A month of days around 100 that ends at 100, so today's price is no jump."""
    closes, price = [], D(100)
    for move in moves:
        price = price * (1 + D(sign * move) / 1000)
        closes.append(price)
    scale = D(100) / closes[-1]
    return [
        Day(high=c * scale * D("1.004"), low=c * scale * D("0.996"), close=c * scale,
            on=start + timedelta(days=n) if dated else None)
        for n, c in enumerate(closes)
    ]  # fmt: skip


# -- which instruments move together ---------------------------------------------------------


def test_instruments_are_compared_on_the_days_both_traded() -> None:
    assert moves_with(days(MOVES), days(MOVES)) == 1
    assert moves_with(days(MOVES), days(MOVES, sign=-1)) == -1
    assert moves_with(days(MOVES), days(OTHER)) == 0
    # The same movements a week apart are not the same days.
    assert moves_with(days(MOVES), days(MOVES, start=START + timedelta(days=7))) != 1


@pytest.mark.parametrize(
    "other",
    [
        None,
        [],
        days(MOVES)[:10],  # too few days in common
        days(MOVES, dated=False),  # days that cannot be matched
        [Day(D(100), D(100), D(100), on=START + timedelta(days=n)) for n in range(22)],  # never moved
        days(MOVES, start=START + timedelta(days=60)),  # no day in common
    ],
)  # fmt: skip
def test_what_cannot_be_compared_is_not_called_unrelated(other: list[Day] | None) -> None:
    assert moves_with(days(MOVES), other) is None
    assert moves_with(other, days(MOVES)) is None


@settings(max_examples=60, deadline=None)
@given(
    st.lists(st.integers(-40, 40), min_size=16, max_size=30),
    st.lists(st.integers(-40, 40), min_size=16, max_size=30),
)
def test_the_comparison_is_the_same_both_ways_and_every_time(a: list[int], b: list[int]) -> None:
    first, second = days(a), days(b)
    assert moves_with(first, second) == moves_with(second, first) == moves_with(first, second)
    if len(set(a[1:])) > 1:
        assert moves_with(first, first) == 1


# -- the arithmetic --------------------------------------------------------------------------


def run(**given_: Any) -> dict[str, tuple[bool, str | None, str | None]]:
    seen: dict[str, tuple[bool, str | None, str | None]] = {}

    def add(name: str, passed: bool, reason: Any, *, limit: Any = None, observed: Any = None) -> bool:  # fmt: skip
        assert reason is models.ReasonCode.RISK_LIMIT
        seen[name] = (passed, str(limit), str(observed))
        return passed

    base: dict[str, Any] = {
        "budgets": Budgets(),
        "gross_limit": D(1000),
        "instrument_id": "a",
        "member": Member("SIM", "EQUITY", "INR"),
        "strategy_id": None,
        "before": {},
        "after": Exposure(pending_buys=D(100)),
        "adds_exposure": True,
        "only_reduces": False,
        "facts": None,
    }
    budgets.check(add, **(base | given_))
    return seen


def refused(**given_: Any) -> set[str]:
    return {name for name, (passed, _, _) in run(**given_).items() if not passed}


def test_left_out_a_budget_is_the_gross_limit_itself_and_is_not_checked_twice() -> None:
    assert run(before={"b": Exposure(position=D(901))}, strategy_id="s") == {}
    # Set just below it, each one is checked. Nothing is known about "b", so it counts in
    # every part.
    near = Budgets(D("99.9"), D("99.9"), D("99.9"), D("99.9"), D("99.9"))
    assert refused(budgets=near, before={"b": Exposure(position=D(899))}, strategy_id="s") == set()
    assert refused(budgets=near, before={"b": Exposure(position=D(900))}, strategy_id="s") == {
        "venue_budget", "asset_class_budget", "currency_budget", "strategy_budget", "correlated_budget",
    }  # fmt: skip


def test_a_venue_takes_no_more_than_its_share_and_pending_orders_count() -> None:
    facts = Facts(members={"b": Member("SIM", "EQUITY", "INR"), "c": Member("OTHER", "CRYPTO_SPOT", "INR")})  # fmt: skip
    held = {"b": Exposure(position=D(100), pending_buys=D(150)), "c": Exposure(position=D(600))}
    seen = run(budgets=Budgets(venue_pct=D(40)), before=held, facts=facts)
    assert seen["venue_budget"] == (True, "400", "SIM 350")  # 250 held and pending, 100 new
    seen = run(budgets=Budgets(venue_pct=D(30)), before=held, facts=facts)
    assert seen["venue_budget"] == (False, "300", "SIM 350")
    # A venue's own share stands in place of the general one, for that venue only.
    own = Budgets(venue_pct=D(30), venues={"SIM": D(35)})
    assert run(budgets=own, before=held, facts=facts)["venue_budget"][0] is True
    other = Budgets(venue_pct=D(40), venues={"OTHER": D(1)})
    assert run(budgets=other, before=held, facts=facts)["venue_budget"][0] is True
    # The kind of market and the currency are counted the same way.
    seen = run(budgets=Budgets(asset_class_pct=D(30), currency_pct=D(90)), before=held, facts=facts)
    assert seen["asset_class_budget"] == (False, "300", "EQUITY 350")
    assert seen["currency_budget"] == (False, "900", "INR 950")


def test_a_position_risk_cannot_place_counts_in_every_part() -> None:
    held = {"b": Exposure(position=D(250)), "c": Exposure(position=D(-100))}
    facts = Facts(members={"b": Member(None, None, None)})  # "c" is not listed at all
    seen = run(budgets=Budgets(venue_pct=D(40), asset_class_pct=D(50)), before=held, facts=facts)
    assert seen["venue_budget"] == (False, "400", "SIM 450")
    assert seen["asset_class_budget"] == (True, "500", "EQUITY 450")
    # An order whose own venue is not known is held against everything.
    seen = run(budgets=Budgets(venue_pct=D(40)), before=held, member=Member(None, "EQUITY", "INR"),
               facts=Facts(members={"b": Member("X", "EQUITY", "INR"), "c": Member("Y", "EQUITY", "INR")}))  # fmt: skip
    assert seen["venue_budget"] == (False, "400", "UNKNOWN 450")


def test_an_order_that_only_reduces_passes_every_budget() -> None:
    held = {"a": Exposure(position=D(5000)), "b": Exposure(position=D(5000))}
    tight = Budgets(D(1), D(1), D(1), D(1), D(1))
    selling = Exposure(position=D(5000), pending_sells=D(100))
    out: dict[str, Any] = {"budgets": tight, "before": held, "after": selling, "strategy_id": "s"}
    assert refused(**out, adds_exposure=False, only_reduces=True) == set()
    assert len(run(**out, adds_exposure=False, only_reduces=True)) == 5


def test_an_order_that_turns_a_position_round_is_held_to_the_budgets_like_a_new_one() -> None:
    """As large after as before, on the other side: the account's size has not grown, the
    strategy's part and the group's net have."""
    half = Budgets(strategy_pct=D(35), correlated_pct=D(35))
    held = {"a": Exposure(position=D(300)), "b": Exposure(position=D(-300))}
    turned = Exposure(position=D(300), pending_sells=D(600))
    facts = Facts(together={"b": 1}, strategy={})
    round_: dict[str, Any] = {"budgets": half, "before": held, "after": turned, "strategy_id": "s"}
    seen = run(**round_, adds_exposure=False, facts=facts)
    assert seen["correlated_budget"] == (False, "350", "600")  # from nothing, net, to 600
    assert seen["strategy_budget"] == (False, "350", "600")  # the 300 long were not its own
    # Two orders that each fit, but not together, turn it round as well.
    waiting = {**held, "a": Exposure(position=D(300), pending_sells=D(300))}
    seen = run(**(round_ | {"before": waiting}), adds_exposure=False, facts=facts)
    assert seen["correlated_budget"] == (False, "350", "600")


def test_a_strategy_over_its_share_may_close_what_it_holds_and_not_turn_it_round() -> None:
    """The account is flat: by hand it is short what the strategy is long. The strategy's sale
    adds exposure to the account and takes the strategy's own away."""
    own = {"a": Exposure(position=D(500))}
    sale: dict[str, Any] = {"budgets": Budgets(strategy_pct=D(20)), "strategy_id": "s",
                            "before": {}, "after": Exposure(pending_sells=D(500))}  # fmt: skip
    assert refused(**sale, facts=Facts(strategy=own, strategy_reduces=True)) == set()
    assert refused(**sale, facts=Facts(strategy=own)) == {"strategy_budget"}
    turn = sale | {"after": Exposure(pending_sells=D(1000))}
    assert refused(**turn, facts=Facts(strategy=own)) == {"strategy_budget"}


def test_a_strategy_takes_no_more_than_its_share() -> None:
    held = {"a": Exposure(position=D(300)), "b": Exposure(position=D(400))}
    own = {"a": Exposure(position=D(100)), "b": Exposure(position=D(50), pending_buys=D(20))}
    after = Exposure(position=D(300), pending_buys=D(100))
    ten, thirty = Budgets(strategy_pct=D(10)), Budgets(strategy_pct=D(30))
    facts = Facts(strategy=own)
    assert "strategy_budget" not in run(
        budgets=ten, before=held, after=after, facts=facts
    )  # by hand
    seen = run(budgets=thirty, before=held, after=after, facts=facts, strategy_id="s")
    assert seen["strategy_budget"] == (True, "300", "270")  # 100 + 100 new, and 70
    seen = run(budgets=ten, before=held, after=after, facts=facts, strategy_id="s")
    assert seen["strategy_budget"] == (False, "100", "270")
    named = Budgets(strategy_pct=D(10), strategies={"s": D(27)})
    assert run(budgets=named, before=held, after=after, facts=facts, strategy_id="s")["strategy_budget"][0]  # fmt: skip
    assert not run(budgets=named, before=held, after=after, facts=facts, strategy_id="t")["strategy_budget"][0]  # fmt: skip
    # What the strategy holds is not known: everything the account has counts as its own.
    seen = run(budgets=thirty, before=held, after=after, facts=Facts(), strategy_id="s")
    assert seen["strategy_budget"] == (False, "300", "800")


def test_positions_that_move_together_share_one_budget() -> None:
    held = {"b": Exposure(position=D(300)), "c": Exposure(position=D(300)), "d": Exposure(position=D(-200))}  # fmt: skip
    half = Budgets(correlated_pct=D(35))
    # With "b" only: 300 and the 100 of the order.
    seen = run(budgets=half, before=held, facts=Facts(together={"b": 1, "c": 0, "d": 0}))
    assert seen["correlated_budget"] == (False, "350", "400")
    assert run(budgets=half, before=held, facts=Facts(together={"b": 0, "c": 0, "d": 0}))["correlated_budget"] == (True, "350", "100")  # fmt: skip
    # Short what moves with it, or long what moves against it: the two offset each other.
    assert run(budgets=half, before=held, facts=Facts(together={"b": 0, "c": 0, "d": 1}))["correlated_budget"] == (True, "350", "200")  # fmt: skip
    assert run(budgets=half, before=held, facts=Facts(together={"b": -1, "c": 0, "d": 0}))["correlated_budget"] == (True, "350", "300")  # fmt: skip
    # Short what moves against it adds to it.
    assert run(budgets=half, before=held, facts=Facts(together={"b": 1, "c": 0, "d": -1}))["correlated_budget"] == (False, "350", "600")  # fmt: skip
    # What cannot be compared counts with it, whichever way is worse.
    seen = run(budgets=half, before=held, facts=Facts(together={"b": 0, "c": None, "d": 0}))
    assert seen["correlated_budget"] == (False, "350", "400")
    assert run(budgets=half, before=held, facts=None)["correlated_budget"] == (False, "350", "900")


def test_a_hedge_is_never_refused_for_the_group_it_makes_smaller() -> None:
    held = {"b": Exposure(position=D(-900))}
    tight = Budgets(correlated_pct=D(10))
    seen = run(budgets=tight, before=held, facts=Facts(together={"b": 1}))
    assert seen["correlated_budget"] == (True, "100", "900")  # was 900 short, is 800 to 900 net
    seen = run(budgets=tight, before={"b": Exposure(position=D(900))}, facts=Facts(together={"b": 1}))  # fmt: skip
    assert seen["correlated_budget"] == (False, "100", "1000")


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.tuples(st.sampled_from("abcd"), st.booleans(), st.integers(1, 400), st.booleans()),
        min_size=1, max_size=25,
    ),
    st.integers(1, 100), st.integers(1, 100), st.integers(1, 100),
)  # fmt: skip
def test_no_stream_of_approved_orders_takes_a_part_past_its_budget(
    orders: list[tuple[str, bool, int, bool]], venue_pct: int, strategy_pct: int, together_pct: int
) -> None:
    """Whatever is asked in whatever order, with every approved order left pending or
    filled: no venue, no strategy and no group of positions that move together is ever
    larger than its share, unless the order made it no larger. That holds for an order that
    turns a position round too; only one that fits within the position may raise a group's net."""
    members = {"a": Member("X", "EQUITY", "INR"), "b": Member("X", "EQUITY", "INR"),
               "c": Member("Y", "CRYPTO_SPOT", "INR"), "d": Member(None, None, None)}  # fmt: skip
    together = {"a": {"b": 1, "c": -1, "d": None}, "b": {"a": 1, "c": 0, "d": None},
                "c": {"a": -1, "b": 0, "d": None}, "d": {"a": None, "b": None, "c": None}}  # fmt: skip
    set_ = Budgets(venue_pct=D(venue_pct), strategy_pct=D(strategy_pct), correlated_pct=D(together_pct))  # fmt: skip
    gross = D(1000)
    book: dict[str, Exposure] = {}
    own: dict[str, Exposure] = {}
    for instrument_id, buying, size, fills in orders:
        before = book.get(instrument_id, Exposure())
        after = replace(before, pending_buys=before.pending_buys + size) if buying else replace(before, pending_sells=before.pending_sells + size)  # fmt: skip
        adds = budgets.worst_case(after) > budgets.worst_case(before)
        side = "BUY" if buying else "SELL"
        waiting = before.pending_buys if buying else before.pending_sells
        reduces = engine.only_reduces(side, D(size), before.position, waiting)
        closes = engine.only_reduces(
            side, D(size), own.get(instrument_id, Exposure()).position, D(0)
        )
        facts = Facts(members=members, together=together[instrument_id], strategy=own,
                      strategy_reduces=closes)  # fmt: skip
        venue = members[instrument_id].venue
        venue_was = budgets._part(book, members, "venue", venue)
        mine_was = sum((budgets.worst_case(e) for e in own.values()), D(0))
        seen = run(budgets=set_, gross_limit=gross, instrument_id=instrument_id,
                   member=members[instrument_id], strategy_id="s", before=book, after=after,
                   adds_exposure=adds, only_reduces=reduces, facts=facts)  # fmt: skip
        if not all(passed for passed, _, _ in seen.values()):
            continue
        was = budgets._together(book, instrument_id, together[instrument_id])
        signed = D(size if buying else -size)
        mine = own.get(instrument_id, Exposure())
        if fills:
            book[instrument_id] = replace(before, position=before.position + signed)
            own[instrument_id] = replace(mine, position=mine.position + signed)
        else:
            book[instrument_id] = after
            own[instrument_id] = replace(mine, pending_buys=mine.pending_buys + size) if buying else replace(mine, pending_sells=mine.pending_sells + size)  # fmt: skip
        # A share of 100 is the gross limit itself, which the engine checks and not this module.
        mine_now = sum((budgets.worst_case(e) for e in own.values()), D(0))
        now = budgets._together(book, instrument_id, together[instrument_id])
        venue_now = budgets._part(book, members, "venue", venue)
        assert venue_pct == 100 or venue_now <= max(gross * venue_pct / 100, venue_was)
        assert strategy_pct == 100 or mine_now <= max(gross * strategy_pct / 100, mine_was)
        assert together_pct == 100 or reduces or now <= max(gross * together_pct / 100, was)


# -- in the engine ---------------------------------------------------------------------------


def test_the_engine_records_every_budget_and_refuses_on_any() -> None:
    clean = engine.evaluate(inputs())
    names = {check.name for check in clean.checks}
    assert clean.approved
    assert not {n for n in names if n.endswith("_budget")}  # none is set, none is recorded
    every = replace(LIMITS, budgets=Budgets(D(90), D(90), D(90), D(90), D(90)))
    names = {check.name for check in engine.evaluate(inputs(limits=every)).checks}
    assert {"venue_budget", "asset_class_budget", "currency_budget", "correlated_budget"} <= names
    assert "strategy_budget" not in names  # an order by hand belongs to no strategy
    other = new_id("instrument")
    held = {other: Exposure(position=D("200000"))}
    tight = replace(LIMITS, budgets=Budgets(venue_pct=D(40)))  # 200,000 of 500,000
    facts = Facts(members={other: Member("SIM", "EQUITY", "INR")}, together={other: 0})
    verdict = engine.evaluate(inputs(limits=tight, exposures=held, groups=facts))
    assert not verdict.approved and failed(verdict) == {"venue_budget"}
    assert list(verdict.reason_codes) == [models.ReasonCode.RISK_LIMIT]
    elsewhere = Facts(members={other: Member("OTHER", "EQUITY", "INR")}, together={other: 0})
    assert engine.evaluate(inputs(limits=tight, exposures=held, groups=elsewhere)).approved
    # Nothing known about the other position: it counts, and the order is refused.
    assert failed(engine.evaluate(inputs(limits=tight, exposures=held))) == {"venue_budget"}
    # Selling what is held is never refused by a budget.
    own = {INSTRUMENT: Exposure(position=D("200000")), **held}
    sale = engine.evaluate(
        inputs(intent(side="SELL", quantity="100"), limits=replace(LIMITS, budgets=Budgets(D(1), D(1), D(1), D(1), D(1))),
               exposures=own, held=D(2000))
    )  # fmt: skip
    assert sale.approved, failed(sale)


# -- setting them ----------------------------------------------------------------------------


def wire(**set_: Any) -> models.RiskLimits:
    return models.RiskLimits.model_validate(limit_wire(budgets=set_))


def test_a_budget_is_a_share_of_the_gross_limit_and_never_more() -> None:
    assert effective(models.RiskLimits.model_validate(limit_wire())).budgets == Budgets()
    strategy = new_id("strategy_version")
    set_ = wire(
        max_venue_exposure_pct="40", max_correlated_exposure_pct="35.5",
        venue_budgets=[{"venue": "SIM", "max_exposure_pct": "25"}],
        strategy_budgets=[{"strategy_version_id": strategy, "max_exposure_pct": "10"}],
    )  # fmt: skip
    validate(set_)
    assert effective(set_).budgets == Budgets(
        venue_pct=D(40), correlated_pct=D("35.5"), venues={"SIM": D(25)}, strategies={strategy: D(10)}
    )  # fmt: skip
    for bad in (
        {"max_venue_exposure_pct": "100.01"},
        {"max_strategy_exposure_pct": "0"},
        {"max_correlated_exposure_pct": "-5"},
        {"venue_budgets": [{"venue": "SIM", "max_exposure_pct": "101"}]},
        {"venue_budgets": [{"venue": "SIM", "max_exposure_pct": "10"}, {"venue": "SIM", "max_exposure_pct": "20"}]},
        {"strategy_budgets": [{"strategy_version_id": strategy, "max_exposure_pct": "0"}]},
    ):  # fmt: skip
        with pytest.raises(ApiError):
            validate(wire(**bad))
    # A stored share above 100 could only come from outside the service: it is still capped.
    stored = wire(max_venue_exposure_pct="250")
    assert effective(stored).budgets.venue_pct == D(100)


# -- through the service ---------------------------------------------------------------------


def fill(world: World, decision: dict[str, Any], price: str = "100.00") -> None:
    assert decision["outcome"] == "APPROVED", failed_checks(decision)
    reservation = decision["reservation"]
    rid = reservation["reservation_id"]
    assert world.step(rid, "confirm", intent_hash=decision["intent_hash"]).status_code == 200
    done = world.step(rid, "release", reason="FILLED", fill_quantity=reservation["reserved_quantity"],
                      fill_price=price, venue_execution_id=new_id("fill"))  # fmt: skip
    assert done.status_code == 200, done.text


def failed_checks(decision: dict[str, Any]) -> set[str]:
    return {check["check"] for check in decision["checks"] if not check["passed"]}


def test_a_venue_budget_is_set_answered_and_enforced(world: World) -> None:
    answer = world.set_policy(budgets={"max_venue_exposure_pct": "40"})
    assert answer.status_code in (200, 201), answer.text
    assert {k: v for k, v in answer.json()["budgets"].items() if v is not None} == {"max_venue_exposure_pct": "40"}  # fmt: skip
    assert "budgets" not in answer.json()["limits"]
    read = world.client.get(f"/v1/risk/policies/{world.account}", headers=world.trader).json()
    assert read == answer.json()
    second = world.h.market.add("SECOND")
    # 40 percent of 500,000 is 200,000 on the one venue, pending orders included.
    fill(world, world.reserve(quantity="1000", limit_price="100.00"))
    assert world.reserve(quantity="900", limit_price="100.00", client_order_id="rests")["outcome"] == "APPROVED"  # fmt: skip
    refused = world.reserve(instrument_id=second, quantity="200", limit_price="100.00")
    assert refused["outcome"] == "REJECTED" and failed_checks(refused) == {"venue_budget"}
    assert refused["reason_codes"] == ["RISK_LIMIT"]
    shown = next(c for c in refused["checks"] if c["check"] == "venue_budget")
    venue, total = shown["observed"].split()
    assert (D(shown["limit"]), venue, D(total)) == (D(200000), "SIM", D(210000))
    assert world.reserve(instrument_id=second, quantity="100", limit_price="100.00", client_order_id="fits")["outcome"] == "APPROVED"  # fmt: skip
    # Selling is never refused by a budget.
    assert world.reserve(side="SELL", quantity="500", limit_price="100.10", client_order_id="out")["outcome"] == "APPROVED"  # fmt: skip
    # The position knows where it belongs.
    assert world.sql("SELECT venue, asset_class FROM risk.positions WHERE account_id = %s", [world.account]) == [("SIM", "EQUITY")]  # fmt: skip


def test_a_share_above_the_gross_limit_is_refused_when_it_is_set(world: World) -> None:
    answer = world.set_policy(budgets={"max_strategy_exposure_pct": "120"})
    assert answer.status_code == 422, answer.text
    assert world.set_policy(budgets={"no_such_budget": "10"}).status_code == 422


def mandate(world: World, strategy: str, instruments: list[str]) -> str:
    terms = {
        "account_id": world.account, "strategy_version_ids": [strategy],
        "instrument_ids": instruments, "mode": "PAPER",
        "max_capital": {"amount": "400000", "currency": "INR"},
        "max_loss": {"amount": "50000", "currency": "INR"},
        "expires_at": (world.h.clock() + timedelta(days=30)).isoformat(),
    }  # fmt: skip
    proposed = world.client.post("/v1/mandates", headers=world.trader | world.key(), json=terms)
    assert proposed.status_code == 201, proposed.text
    mandate_id: str = proposed.json()["mandate_id"]
    approved = world.client.post(f"/v1/mandates/{mandate_id}/approve", headers=world.officer | world.key())  # fmt: skip
    assert approved.status_code == 200, approved.text
    return mandate_id


def test_a_strategy_is_held_to_its_own_share_of_the_account(world: World) -> None:
    first, second = new_id("strategy_version"), new_id("strategy_version")
    answer = world.set_policy(budgets={
        "max_strategy_exposure_pct": "10",
        "strategy_budgets": [{"strategy_version_id": second, "max_exposure_pct": "20"}],
    })  # fmt: skip
    assert answer.status_code in (200, 201), answer.text
    other = world.h.market.add("SECOND")

    def bot(strategy: str, **fields: Any) -> dict[str, Any]:
        return world.reserve(source="BOT", bot_id=bots[strategy], strategy_version_id=strategy,
                             mandate_id=mandates[strategy], limit_price="100.00", **fields)  # fmt: skip

    bots = {first: new_id("bot"), second: new_id("bot")}
    mandates = {s: mandate(world, s, [world.instrument, other]) for s in (first, second)}
    # 10 percent of 500,000 is 50,000 for the first strategy: 30,000 filled, 15,000 resting.
    fill(world, bot(first, quantity="300"))
    assert bot(first, instrument_id=other, quantity="150", client_order_id="rests")["outcome"] == "APPROVED"  # fmt: skip
    refused = bot(first, quantity="100", client_order_id="more")
    assert failed_checks(refused) == {"strategy_budget"}
    shown = next(c for c in refused["checks"] if c["check"] == "strategy_budget")
    assert (D(shown["limit"]), D(shown["observed"])) == (D(50000), D(55000))
    assert bot(first, quantity="50", client_order_id="fits")["outcome"] == "APPROVED"
    # The second strategy has its own, larger share, and the first one's positions are not its own.
    fill(world, bot(second, quantity="900", client_order_id="s1"))
    assert failed_checks(bot(second, quantity="200", client_order_id="s2")) == {"strategy_budget"}
    # An order by hand belongs to no strategy.
    by_hand = world.reserve(quantity="500", limit_price="100.00", client_order_id="hand")
    assert by_hand["outcome"] == "APPROVED"
    assert "strategy_budget" not in {c["check"] for c in by_hand["checks"]}
    held = dict(world.sql(
        "SELECT strategy_version_id, quantity FROM risk.strategy_positions "
        "WHERE account_id = %s AND instrument_id = %s", [world.account, world.instrument],
    ))  # fmt: skip
    assert held == {first: D(300), second: D(900)}


def test_a_turn_in_two_orders_is_held_to_the_budget_as_well(world: World) -> None:
    """Short 490 by hand. A strategy may buy that much, which only reduces the position. A
    second purchase as large would turn it round, whether the first one still waits or not."""
    strategy = new_id("strategy_version")
    set_ = world.set_policy(budgets={"max_strategy_exposure_pct": "5"})  # 25,000
    assert set_.status_code in (200, 201), set_.text
    who = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy,
           "mandate_id": mandate(world, strategy, [world.instrument]),
           "quantity": "490", "limit_price": "100.00"}  # fmt: skip
    fill(world, world.reserve(side="SELL", quantity="490", limit_price="100.00", client_order_id="hand"))  # fmt: skip
    first = world.reserve(client_order_id="first", **who)
    assert first["outcome"] == "APPROVED", failed_checks(first)
    assert failed_checks(world.reserve(client_order_id="waits", **who)) == {"strategy_budget"}
    fill(world, first)
    assert failed_checks(world.reserve(client_order_id="filled", **who)) == {"strategy_budget"}


def test_what_a_strategy_holds_is_never_more_than_the_account_does(world: World) -> None:
    strategy, bot_id = new_id("strategy_version"), new_id("bot")
    assert world.set_policy(budgets={"max_strategy_exposure_pct": "10"}).status_code in (200, 201)
    mandate_id = mandate(world, strategy, [world.instrument])
    order = {"source": "BOT", "bot_id": bot_id, "strategy_version_id": strategy, "mandate_id": mandate_id, "limit_price": "100.00"}  # fmt: skip
    fill(world, world.reserve(**order, quantity="500"))
    assert failed_checks(world.reserve(**order, quantity="100", client_order_id="full")) == {"strategy_budget"}  # fmt: skip
    # The person sells 300 of them by hand. The strategy's 500 are now at most the 200 left.
    fill(world, world.reserve(side="SELL", quantity="300", limit_price="100.00", client_order_id="hand"))  # fmt: skip
    again = world.reserve(**order, quantity="100", client_order_id="room")
    assert again["outcome"] == "APPROVED", failed_checks(again)
    shown = next(c for c in again["checks"] if c["check"] == "strategy_budget")
    assert D(shown["observed"]) == D(30000)


def test_positions_that_move_together_are_held_to_one_share(world: World) -> None:
    assert world.set_policy(budgets={"max_correlated_exposure_pct": "30"}).status_code in (200, 201)
    market = world.h.market
    twin, apart, unknown = market.add("TWIN"), market.add("APART"), market.add("NEW")
    market.history[world.instrument] = days(MOVES)
    market.history[twin] = days(MOVES)
    market.history[apart] = days(OTHER)
    fill(world, world.reserve(quantity="1000", limit_price="100.00"))
    # 30 percent of 500,000 is 150,000 for what moves together: 100,000 are held.
    refused = world.reserve(instrument_id=twin, quantity="600", limit_price="100.00")
    assert failed_checks(refused) == {"correlated_budget"}
    shown = next(c for c in refused["checks"] if c["check"] == "correlated_budget")
    assert (D(shown["limit"]), D(shown["observed"])) == (D(150000), D(160000))
    assert world.reserve(instrument_id=twin, quantity="400", limit_price="100.00", client_order_id="fits")["outcome"] == "APPROVED"  # fmt: skip
    # An instrument that goes its own way has the whole share to itself.
    assert world.reserve(instrument_id=apart, quantity="900", limit_price="100.00", client_order_id="own")["outcome"] == "APPROVED"  # fmt: skip
    # One with no history cannot be compared, so it is counted with everything held.
    new = world.reserve(instrument_id=unknown, quantity="600", limit_price="100.00", client_order_id="new")  # fmt: skip
    assert failed_checks(new) == {"correlated_budget"}


def test_a_split_moves_what_a_strategy_holds_with_the_position(world: World) -> None:
    from .test_shares import action, event, told

    strategy, bot_id = new_id("strategy_version"), new_id("bot")
    assert world.set_policy(budgets={"max_strategy_exposure_pct": "10"}).status_code in (200, 201)
    mandate_id = mandate(world, strategy, [world.instrument])
    order = {"source": "BOT", "bot_id": bot_id, "strategy_version_id": strategy, "mandate_id": mandate_id}  # fmt: skip
    fill(world, world.reserve(**order, quantity="300", limit_price="100.00"))
    world.h.clock.advance(days=1)
    assert told(world, event(world, action(world)))["applied"] == 1
    world.h.market.set_price(world.instrument, "49.95", "50.05")
    # 600 new shares at 50 are the same 30,000; 20,000 more is the strategy's whole share.
    again = world.reserve(**order, quantity="400", limit_price="50.00", client_order_id="after")
    assert again["outcome"] == "APPROVED", failed_checks(again)
    shown = next(c for c in again["checks"] if c["check"] == "strategy_budget")
    assert D(shown["observed"]) == D(50000)
    held = world.sql("SELECT quantity FROM risk.strategy_positions WHERE account_id = %s", [world.account])  # fmt: skip
    assert held == [(D(600),)]


def test_budgets_stay_when_an_app_that_does_not_know_them_saves_the_limits(world: World) -> None:
    set_ = {"max_venue_exposure_pct": "40", "venue_budgets": [{"venue": "SIM", "max_exposure_pct": "10"}]}  # fmt: skip
    first = world.set_policy(budgets=set_).json()
    kept = world.set_policy(version=1, max_orders_per_minute=7).json()
    assert kept["version"] == 2 and kept["limits"]["max_orders_per_minute"] == 7
    assert kept["budgets"] == first["budgets"]
    refused = world.reserve(quantity="600", limit_price="100.00")  # 60,000 of 50,000
    assert failed_checks(refused) == {"venue_budget"}
    # A budget that is sent replaces them all, and an empty object clears them.
    changed = world.set_policy(version=2, budgets={"max_currency_exposure_pct": "90"}).json()
    assert {k: v for k, v in changed["budgets"].items() if v} == {"max_currency_exposure_pct": "90"}
    cleared = world.set_policy(version=3, budgets={}).json()
    assert not any((cleared.get("budgets") or {}).values())
    still = world.set_policy(version=4).json()
    assert still["version"] == 5 and not any((still.get("budgets") or {}).values())
    assert world.reserve(quantity="600", limit_price="100.00", client_order_id="free")["outcome"] == "APPROVED"  # fmt: skip


def test_daily_prices_are_asked_for_only_when_a_budget_compares_them(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    real = world.h.market.days

    async def days_(tenant_id: str, instrument_id: str, now: Any) -> list[Day]:
        asked.append(instrument_id)
        return await real(tenant_id, instrument_id, now)

    monkeypatch.setattr(world.h.market, "days", days_)
    other = world.h.market.add("SECOND")
    world.set_policy(budgets={"max_venue_exposure_pct": "90"})
    fill(world, world.reserve(quantity="100", limit_price="100.00"))
    asked.clear()
    order = {"instrument_id": other, "quantity": "100", "limit_price": "100.00"}
    assert world.reserve(**order)["outcome"] == "APPROVED"
    assert world.instrument not in asked
    world.set_policy(version=1, budgets={"max_correlated_exposure_pct": "90"})
    assert world.reserve(**order, client_order_id="compared")["outcome"] == "APPROVED"
    assert world.instrument in asked


# -- the change to a database that is in use -------------------------------------------------


def test_what_strategies_held_before_the_budgets_is_counted(tmp_path: Path) -> None:
    """The migration runs as the service's own role, which row-level security shows no rows of
    any tenant. It must fill in what every tenant's strategies hold all the same, and leave the
    security as strict as it was."""
    database = testing.postgres().create_database()
    dsn = database.service_dsn("risk")
    files = sorted(migrations_directory().glob("*.sql"))
    for file in files:
        if file.name < "0011":
            shutil.copy(file, tmp_path)
    asyncio.run(migrate(dsn, service="risk", directory=tmp_path))

    tenants = [new_id("tenant"), new_id("tenant")]
    plain, split, undone = new_id("instrument"), new_id("instrument"), new_id("instrument")
    bot, other = new_id("strategy_version"), new_id("strategy_version")
    account = {tenant: new_id("account") for tenant in tenants}
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        conn.execute("SET search_path = risk, shared")

        def filled(tenant: str, strategy: str | None, instrument: str, side: str, *sizes: int) -> None:  # fmt: skip
            rid = new_id("reservation")
            total = sum(sizes)
            conn.execute(
                "INSERT INTO reservations (tenant_id, reservation_id, account_id, instrument_id, "
                "intent_id, intent_hash, side, currency, unit_price, multiplier, reserved_quantity, "
                "remaining_quantity, reserved_notional, remaining_notional, status, "
                "strategy_version_id, expires_at, created_at, updated_at) VALUES "
                "(%s, %s, %s, %s, %s, 'h', %s, 'INR', 100, 1, %s, 0, %s, 0, 'CONSUMED', %s, now(), now(), now())",
                [tenant, rid, account[tenant], instrument, new_id("intent"), side, total, total * 100, strategy],
            )  # fmt: skip
            for size in sizes:
                conn.execute(
                    "INSERT INTO reservation_fills VALUES (%s, %s, %s, %s, 100, now())",
                    [tenant, rid, new_id("fill"), size],
                )

        def position(tenant: str, instrument: str, quantity: int) -> None:
            conn.execute(
                "INSERT INTO positions (tenant_id, account_id, instrument_id, currency, quantity, mark_price) "
                "VALUES (%s, %s, %s, 'INR', %s, 100)", [tenant, account[tenant], instrument, quantity],
            )  # fmt: skip

        for tenant, size in zip(tenants, (300, 50), strict=True):
            filled(tenant, bot, plain, "BUY", size, size)
            filled(tenant, bot, plain, "SELL", size // 2)
            filled(tenant, None, plain, "BUY", 1000)  # by hand
            position(tenant, plain, size * 3 // 2 + 1000)
        filled(tenants[0], other, split, "BUY", 100)
        filled(tenants[0], other, split, "SELL", 150)  # new shares, after a ten-for-one split
        position(tenants[0], split, 850)
        filled(tenants[0], other, undone, "BUY", 70)
        position(tenants[0], undone, 70)
        for instrument, removed in ((split, False), (undone, True)):
            conn.execute(
                "INSERT INTO share_changes VALUES (%s, %s, %s, now() - interval '1 day', 10, 1, %s, now(), now())",
                [tenants[0], new_id("event"), instrument, removed],
            )

    assert asyncio.run(migrate(dsn, service="risk", directory=migrations_directory()))
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT tenant_id, account_id, strategy_version_id, instrument_id, quantity "
            "FROM risk.strategy_positions"
        ).fetchall()
        open_ = conn.execute(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'risk' AND relrowsecurity AND NOT relforcerowsecurity"
        ).fetchall()
    first, second = tenants
    assert set(rows) == {
        (first, account[first], bot, plain, D(450)), (second, account[second], bot, plain, D(75)),
        (first, account[first], other, split, D(850)), (first, account[first], other, undone, D(70)),
    }  # fmt: skip
    assert open_ == []
