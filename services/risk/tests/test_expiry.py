"""Futures and options that end: the position is closed at the data service's final
settlement price, once, and a contract's price jump is judged on what it is a contract on
(ADR 0071). Everything here is simulated."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk import engine
from aadhi_risk.triggers import Day

from .conftest import World
from .test_engine import INSTRUMENT, INSTRUMENT_FACTS, inputs, intent
from .test_external import deliver, envelope, trade
from .test_triggers import calm, reached, working

pytestmark = [pytest.mark.req("V3-11.09"), pytest.mark.at("AT-06")]

D = Decimal


def contract(world: World, *, kind: str = "FUTURE", ends_in: timedelta = timedelta(days=2), multiplier: str = "50") -> str:  # fmt: skip
    """Turn the world's instrument into a contract on a second instrument."""
    market = world.h.market
    underlying = market.add("UNDER")
    listed = market.instruments[world.instrument]
    market.instruments[world.instrument] = listed.model_copy(
        update={
            "asset_class": models.AssetClass(kind),
            "expiry": world.h.clock() + ends_in,
            "underlying_instrument_id": underlying,
            "contract_multiplier": D(multiplier),
        }
    )
    return underlying


def hold(world: World, quantity: str = "4", price: str = "100.00", side: str = "BUY") -> None:
    made = trade(world, quantity=quantity, side=side, price={"amount": price, "currency": "INR"})
    answer = deliver(world, envelope(world, made))
    assert answer.status_code == 200 and answer.json()["applied"] == 1, answer.text


def final(world: World, price: str, **changes: Any) -> None:
    listed = world.h.market.instruments[world.instrument]
    world.h.market.finals[world.instrument] = models.FinalSettlement.model_validate(
        {
            "instrument_id": world.instrument,
            "trading_date": listed.expiry.date().isoformat(),
            "settled_at": listed.expiry.isoformat(),
            "price": price, "currency": "INR", "underlying_price": price,
            "data_source": "SYNTHETIC", "simulated": True,
        } | changes
    )  # fmt: skip


def held(world: World) -> tuple[Decimal, Decimal]:
    [(quantity, realized)] = world.sql(
        "SELECT quantity, realized_pnl FROM risk.positions WHERE account_id = %s AND instrument_id = %s",
        [world.account, world.instrument],
    )  # fmt: skip
    return quantity, realized


def settle(world: World) -> int:
    """One round of the monitor, as the order manager asks for it. Returns how many
    positions it closed."""
    before = len(settlements(world, everyone=True))
    answer = world.client.post("/internal/v1/risk/limit-checks", headers=world.oms | world.key())
    assert answer.status_code == 200, answer.text
    return len(settlements(world, everyone=True)) - before


def settlements(world: World, *, everyone: bool = False) -> list[tuple[Any, ...]]:
    return world.sql(
        "SELECT quantity, price, realized, simulated FROM risk.contract_settlements "
        "WHERE account_id = %s OR %s",
        [world.account, everyone],
    )  # fmt: skip


def test_a_position_is_closed_at_the_final_settlement_price_and_only_once(world: World) -> None:
    contract(world)
    hold(world)  # 4 contracts of 50 at 100
    assert world.sql("SELECT expiry IS NOT NULL FROM risk.positions WHERE account_id = %s", [world.account]) == [(True,)]  # fmt: skip
    final(world, "103.50")
    assert settle(world) == 0 and held(world) == (D(4), D(0)), "the contract has not ended"

    world.h.clock.advance(days=3)
    assert settle(world) == 1
    assert held(world) == (D(0), D("700"))  # 3.50 on 4 contracts of 50
    assert settlements(world) == [(D(4), D("103.50"), D("700"), True)]
    assert settle(world) == 0 and held(world) == (D(0), D("700"))
    assert len(settlements(world)) == 1


def test_without_a_final_price_the_position_stays_as_it_is(world: World) -> None:
    contract(world)
    hold(world)
    world.h.clock.advance(days=3)
    assert settle(world) == 0 and held(world) == (D(4), D(0)), "no final price yet"
    world.h.market.down = True
    final(world, "90")
    assert settle(world) == 0 and held(world) == (D(4), D(0)), "the data service does not answer"
    world.h.market.down = False
    final(world, "90", currency="USD")
    assert settle(world) == 0 and held(world) == (D(4), D(0)), "another currency is not converted"
    listed = world.h.market.instruments[world.instrument]
    final(world, "90", settled_at=(world.h.clock() + timedelta(days=1)).isoformat())
    assert settle(world) == 0, "a price dated ahead of now is not a final price yet"
    final(world, "90", simulated=False)
    assert settle(world) == 0, "only the simulated market is settled here"
    assert listed.expiry is not None and settlements(world) == []
    final(world, "90")
    assert settle(world) == 1 and held(world) == (D(0), D("-2000"))


def test_an_option_that_ended_worthless_is_closed_at_zero(world: World) -> None:
    contract(world, kind="OPTION")
    hold(world, quantity="2", price="12.50")
    world.h.clock.advance(days=3)
    final(world, "0")
    assert settle(world) == 1
    assert held(world) == (D(0), D("-1250"))  # all that was paid: 12.50 on 2 contracts of 50
    assert settlements(world) == [(D(2), D(0), D("-1250"), True)]


def test_a_sold_contract_is_closed_the_other_way(world: World) -> None:
    contract(world)
    hold(world, quantity="3", price="100.00", side="SELL")
    world.h.clock.advance(days=3)
    final(world, "96")
    assert settle(world) == 1
    assert held(world) == (D(0), D("600"))
    assert settlements(world) == [(D(-3), D(96), D("600"), True)]


def test_one_contract_the_data_service_does_not_know_holds_back_no_other(world: World) -> None:
    contract(world)
    hold(world)
    # A second position, in a contract that is no longer listed.
    gone = world.h.market.add("GONE")
    world.h.market.instruments[gone] = world.h.market.instruments[gone].model_copy(
        update={"asset_class": models.AssetClass.FUTURE, "expiry": world.h.clock() + timedelta(days=1)}
    )  # fmt: skip
    made = trade(world, instrument_id=gone, quantity="1")
    assert deliver(world, envelope(world, made)).json()["applied"] == 1
    del world.h.market.instruments[gone]
    world.h.clock.advance(days=3)
    final(world, "101")
    assert settle(world) == 1 and held(world) == (D(0), D("200"))
    assert world.sql("SELECT quantity FROM risk.positions WHERE instrument_id = %s", [gone]) == [(D(1),)]  # fmt: skip


def test_a_position_that_is_not_a_contract_never_ends(world: World) -> None:
    hold(world)
    final_price = {
        "instrument_id": world.instrument, "trading_date": "2026-01-01", "settled_at": "2026-01-01T10:00:00Z",
        "price": "1", "currency": "INR", "data_source": "SYNTHETIC", "simulated": True,
    }  # fmt: skip
    world.h.market.finals[world.instrument] = models.FinalSettlement.model_validate(final_price)
    world.h.clock.advance(days=30)
    assert settle(world) == 0 and held(world) == (D(4), D(0))


# -- a price that jumps ----------------------------------------------------------------------

FUTURE = replace(INSTRUMENT_FACTS, asset_class=models.AssetClass.FUTURE, underlying_instrument_id="ins_under")  # fmt: skip
WILD = [*calm(), Day(high=D(140), low=D(60), close=D(100))]


def jump(verdict: engine.Verdict) -> engine.Check:
    return next(check for check in verdict.checks if check.name == "max_volatility_ratio")


@pytest.mark.req("V3-11.07")
def test_a_contract_is_judged_on_what_it_is_a_contract_on() -> None:
    steady = engine.Underlying(days=calm(), mark=D(100))
    # Its own days are wild, as a contract's are. They do not count.
    seen = jump(engine.evaluate(inputs(instrument=FUTURE, days=WILD, underlying=steady)))
    assert seen.passed and seen.observed is not None and D(seen.observed) < 4
    # The underlying jumps: nothing is added, whatever the contract's own days say.
    leaping = engine.Underlying(days=calm(), mark=D(115))
    seen = jump(engine.evaluate(inputs(instrument=FUTURE, days=calm(), underlying=leaping)))
    assert not seen.passed and seen.reason is models.ReasonCode.RISK_LIMIT


@pytest.mark.req("V3-11.07")
@pytest.mark.parametrize(
    "known",
    [
        None,
        engine.Underlying(),
        engine.Underlying(days=None, mark=D(100)),
        engine.Underlying(days=calm(), mark=None),
        engine.Underlying(days=calm(1), mark=D(100)),  # too few days to judge
        engine.Underlying(days=[], mark=D(100)),
    ],
)
def test_a_contract_whose_underlying_cannot_be_judged_adds_nothing(known: engine.Underlying | None) -> None:  # fmt: skip
    for kind in (models.AssetClass.FUTURE, models.AssetClass.OPTION):
        facts = replace(FUTURE, asset_class=kind)
        seen = jump(engine.evaluate(inputs(instrument=facts, days=calm(), underlying=known)))
        assert not seen.passed and seen.reason is models.ReasonCode.STALE_DATA
        assert seen.observed == "the underlying cannot be judged"
        # Getting out is never held back by it.
        sale = engine.evaluate(inputs(intent(side="SELL", quantity="10"), instrument=facts, held=D(10),
                                      exposures={INSTRUMENT: engine.Exposure(position=D(1000))}, underlying=known))  # fmt: skip
        assert jump(sale).passed


@pytest.mark.req("V3-11.07")
def test_anything_else_is_judged_on_its_own_days_as_before() -> None:
    leaping = engine.Underlying(days=calm(), mark=D(150))
    seen = jump(engine.evaluate(inputs(days=calm(), underlying=leaping)))
    assert seen.passed


@pytest.mark.req("V3-11.07")
def test_a_resting_order_in_a_contract_is_taken_out_when_its_underlying_jumps(world: World) -> None:
    world.set_policy()
    market = world.h.market
    underlying = market.add("UNDER")
    market.history[world.instrument] = calm()
    market.history[underlying] = calm()
    resting = working(world, limit_price="99.00")
    # The order is in a contract on the second instrument (no such order can be approved
    # yet, so the reservation is marked by hand).
    world.sql(
        "UPDATE risk.reservations SET asset_class = 'FUTURE', underlying_instrument_id = %s "
        "WHERE reservation_id = %s RETURNING 1",
        [underlying, resting["reservation"]["reservation_id"]],
    )  # fmt: skip
    assert reached(world) == []
    # The contract's own price jumps: that is not what it is judged on.
    market.set_price(world.instrument, "91.95", "92.05")
    assert reached(world) == []
    market.set_price(world.instrument, "99.95", "100.05")
    market.set_price(underlying, "91.95", "92.05")
    [account] = reached(world)
    assert account["intent_ids"] == [resting["intent_id"]]
    # A contract with no underlying on record cannot be judged: nothing is cancelled on a guess.
    world.sql("UPDATE risk.reservations SET underlying_instrument_id = NULL WHERE reservation_id = %s RETURNING 1", [resting["reservation"]["reservation_id"]])  # fmt: skip
    assert reached(world) == []


def test_a_position_from_before_risk_kept_an_end_is_placed_and_then_closed(world: World) -> None:
    contract(world)
    hold(world)
    world.sql("UPDATE risk.positions SET venue = NULL, asset_class = NULL, expiry = NULL")
    where = "SELECT venue, asset_class, expiry FROM risk.positions WHERE account_id = %s"
    listed = world.h.market.instruments[world.instrument]

    # Not while the data service is silent, and not for an instrument it does not know.
    world.h.market.down = True
    settle(world)
    world.h.market.down = False
    del world.h.market.instruments[world.instrument]
    settle(world)
    assert world.sql(where, [world.account]) == [(None, None, None)]

    world.h.market.instruments[world.instrument] = listed
    assert settle(world) == 0
    assert world.sql(where, [world.account]) == [(listed.venue, "FUTURE", listed.expiry)]
    world.h.clock.advance(days=3)
    final(world, "110.00")
    assert settle(world) == 1 and held(world)[0] == 0
