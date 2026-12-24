"""A split or bonus issue changes the number of shares risk counts, by the ledger's rules."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_ledger import book as ledger
from aadhi_risk import shares
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import World
from .test_external import deliver as deliver_trades
from .test_external import envelope as trade_event
from .test_external import position, trade

D = Decimal
URL = "/internal/v1/risk/events"
pytestmark = pytest.mark.req("V3-01.12")
START = datetime(2026, 1, 1, tzinfo=UTC)


# -- the arithmetic ---------------------------------------------------------------------

_movement = st.tuples(st.integers(0, 400), st.integers(-30, 30).filter(bool), st.integers(1, 500))
_change = st.tuples(st.integers(0, 16), st.integers(1, 7), st.integers(1, 7))


@given(st.lists(_movement, max_size=12), st.lists(_change, max_size=4))
@settings(max_examples=300, deadline=None)
def test_risk_and_the_ledger_hold_the_same_number_of_shares(
    movements: list[tuple[int, int, int]], changes: list[tuple[int, int, int]]
) -> None:
    """Any trades, long or short, before, on and after any splits, bonus issues and reverse
    splits: the two services count the same whole shares."""
    trades = [
        ledger.Trade(
            trade_id=f"t{n:02}", instrument_id="ins", side=ledger.Side.BUY if q > 0 else ledger.Side.SELL,
            quantity=D(abs(q)), price=D(price), currency="INR", multiplier=D(1),
            executed_at=START + timedelta(hours=hour), funding=ledger.Funding.BROKER, ordinal=n,
        )
        for n, (hour, q, price) in enumerate(movements)
    ]  # fmt: skip
    actions = [
        ledger.Action(f"a{n}", ledger.ActionType.SPLIT, START + timedelta(days=day), numerator=num, denominator=den)
        for n, (day, num, den) in enumerate(changes)
    ]  # fmt: skip
    booked = ledger.replay(trades, ledger.CostBasis.AVERAGE, actions)
    quantity, cost = shares.replay(
        (shares.Movement(START + timedelta(hours=h), D(q), D(p)) for h, q, p in movements),
        (shares.Change(START + timedelta(days=d), D(num), D(den)) for d, num, den in changes),
    )
    assert quantity == booked.quantity
    assert cost >= 0 and (quantity != 0 or cost == 0)


@given(st.integers(1, 10_000), st.integers(1, 5_000), st.integers(1, 9), st.integers(1, 9))
def test_a_split_changes_the_number_of_shares_and_not_what_they_cost(
    held: int, price: int, numerator: int, denominator: int
) -> None:
    change = shares.Change(START, D(numerator), D(denominator))
    for sign in (1, -1):
        quantity, cost = shares.replay(
            [shares.Movement(START - timedelta(days=1), D(sign * held), D(price))], [change]
        )
        assert quantity == sign * (D(held) * numerator // denominator)
        if quantity:
            assert abs(abs(quantity) * cost - D(held) * price) <= abs(quantity) * D("1e-12")
        else:
            assert cost == 0


def test_an_action_applies_before_the_trades_of_its_own_day() -> None:
    two_for_one = shares.Change(START, D(2), D(1))
    before = shares.Movement(START - timedelta(seconds=1), D(10), D(100))
    on_the_day = shares.Movement(START, D(10), D(50))
    assert shares.replay([before, on_the_day], [two_for_one]) == (D(30), D(50))
    # Three for two on one share and then one more is not the same as on two shares.
    bonus = shares.Change(START, D(3), D(2))
    one = shares.Movement(START - timedelta(days=2), D(1), D(90))
    assert shares.replay([one, one], [bonus])[0] == 3
    assert shares.replay([one, shares.Movement(START, D(1), D(60))], [bonus])[0] == 2


# -- the service ------------------------------------------------------------------------


def action(world: World, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "corporate_action_id": new_id("corporate_action"),
        "instrument_id": world.instrument,
        "type": "SPLIT",
        "ex_date": world.h.clock().date().isoformat(),
        "ratio_new": 2, "ratio_old": 1, "factor_numerator": 2, "factor_denominator": 1,
        "cash_per_share": None, "currency": "INR", "note": None, "origin": "USER_RECORDED",
        "data_source": "USER_HISTORY", "simulated": False,
        "recorded_at": world.h.clock().isoformat(),
    }  # fmt: skip
    return base | fields


def event(world: World, payload: dict[str, Any], *, removed: bool = False, **changes: Any) -> dict[str, Any]:  # fmt: skip
    topic = shares.REMOVED if removed else shares.RECORDED
    made = new_event(
        topic, models.CorporateAction.model_validate(payload), producer="data",
        correlation_id="corporate-action", sequence=0, tenant_id=world.tenant,
        event_time=world.h.clock(), simulated=False,
    )  # fmt: skip
    wire: dict[str, Any] = made.to_wire()
    return wire | changes


def deliver(world: World, *events: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    sender = headers or world.h.service(world.tenant, "data")
    return world.client.post(URL, headers=sender | world.key(), json={"events": list(events)})


def told(world: World, *events: dict[str, Any]) -> dict[str, Any]:
    response = deliver(world, *events)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


def imported(world: World, quantity: str, price: str, *, days_ago: int = 5, **fields: Any) -> None:
    at = (world.h.clock() - timedelta(days=days_ago)).isoformat()
    made = trade(world, quantity=quantity, price={"amount": price, "currency": "INR"}, executed_at=at, **fields)  # fmt: skip
    answer = deliver_trades(world, trade_event(world, made))
    assert answer.status_code == 200 and answer.json()["applied"] == 1, answer.text


def test_a_split_that_has_taken_effect_doubles_the_shares_risk_counts(world: World) -> None:
    assert world.set_policy(
        max_order_notional="10000", max_position_notional="15000"
    ).status_code in (200, 201)
    imported(world, "100", "100.00")
    assert position(world) == (D(100), D(100))
    split = action(world)
    assert told(world, event(world, split)) == {"received": 1, "applied": 1, "duplicates": 0, "parked": 0}  # fmt: skip
    assert position(world) == (D(200), D(50))
    # The limit is checked on 200 shares at today's price, not on 100.
    world.h.market.set_price(world.instrument, "49.95", "50.05")
    assert world.reserve(quantity="90", limit_price="50.00")["outcome"] == "APPROVED"
    refused = world.reserve(quantity="110", limit_price="50.00", client_order_id="more")
    assert refused["outcome"] == "REJECTED" and refused["reason_codes"] == ["RISK_LIMIT"]


def test_nothing_is_converted_before_the_ex_date_and_it_is_without_being_told_again(
    world: World,
) -> None:
    world.set_policy()
    imported(world, "100", "100.00")
    ahead = (world.h.clock() + timedelta(days=2)).date().isoformat()
    told(world, event(world, action(world, ex_date=ahead)))
    assert position(world) == (D(100), D(100))
    assert world.reserve(quantity="1")["outcome"] == "APPROVED"
    assert position(world) == (D(100), D(100))
    world.h.clock.advance(days=2)
    world.h.market.set_price(world.instrument, "49.95", "50.05")
    # The next decision on the account already counts the new shares.
    after = world.reserve(quantity="1", limit_price="50.00", client_order_id="after")
    assert after["outcome"] == "APPROVED", after["checks"]
    assert position(world) == (D(200), D(50))


def test_a_removed_action_no_longer_applies_and_a_late_recording_does_not_bring_it_back(
    world: World,
) -> None:
    world.set_policy()
    imported(world, "100", "100.00")
    split = action(world)
    recorded = event(world, split)
    told(world, recorded)
    assert position(world) == (D(200), D(50))
    assert told(world, recorded)["duplicates"] == 1  # the same delivery again
    assert position(world) == (D(200), D(50))
    told(world, event(world, split, removed=True))
    assert position(world) == (D(100), D(100))
    told(world, event(world, split))  # recorded again after its removal: nothing
    assert position(world) == (D(100), D(100))
    # The same action recorded again with other terms applies with the new terms.
    bonus = action(world, type="BONUS", factor_numerator=3, factor_denominator=2)
    told(world, event(world, bonus))
    assert position(world)[0] == D(150)  # type: ignore[index]
    told(world, event(world, bonus | {"factor_numerator": 5, "factor_denominator": 4}))
    assert position(world)[0] == D(125)  # type: ignore[index]


def test_a_fraction_is_dropped_at_the_action_whatever_order_the_trades_arrive_in(
    world: World,
) -> None:
    world.set_policy()
    imported(world, "1", "90.00", days_ago=5)
    told(world, event(world, action(world, type="BONUS", factor_numerator=3, factor_denominator=2)))  # fmt: skip
    assert position(world)[0] == D(1)  # type: ignore[index]
    imported(world, "1", "90.00", days_ago=4)  # a trade from before the bonus, delivered late
    assert position(world)[0] == D(3), "two shares became three"  # type: ignore[index]
    imported(world, "1", "60.00", days_ago=0)  # bought after it: one share, as it is
    assert position(world)[0] == D(4)  # type: ignore[index]


def test_a_dividend_changes_no_share_count_and_other_instruments_are_untouched(
    world: World,
) -> None:
    world.set_policy()
    imported(world, "100", "100.00")
    dividend = action(world, type="DIVIDEND", factor_numerator=1, factor_denominator=1, cash_per_share="5.00")  # fmt: skip
    assert told(world, event(world, dividend))["applied"] == 1
    told(world, event(world, action(world, instrument_id=new_id("instrument"))))
    assert position(world) == (D(100), D(100))
    assert world.sql("SELECT count(*) FROM share_changes WHERE tenant_id = %s", [world.tenant]) == [(1,)]  # fmt: skip


def test_only_the_data_service_delivers_actions_and_only_for_its_own_tenant(world: World) -> None:
    world.set_policy()
    imported(world, "100", "100.00")
    recorded = event(world, action(world))
    ingress, ledger_service = (world.h.service(world.tenant, n) for n in ("ingress", "ledger"))
    for sender in (world.trader, world.officer, world.oms, ingress, ledger_service):
        assert deliver(world, recorded, headers=sender).status_code == 403
    other = new_id("tenant")
    assert deliver(world, recorded, headers=world.h.service(other, "data")).status_code == 403
    assert deliver(world, recorded | {"tenant_id": other}).status_code == 403
    assert deliver(world, recorded | {"producer": "ledger"}).status_code == 403
    assert deliver(world, recorded | {"payload": {"corporate_action_id": "x"}}).status_code == 422
    assert position(world) == (D(100), D(100))
