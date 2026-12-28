"""Futures and options through the ledger service, on both stores.

A future is not paid for: only the differences in its price move money, each day at the
day's settlement price. Every contract ends at its final settlement price. The ledger books
against the settlement prices the data service states and never against a quote. The figures
below are worked by hand: a lot is 500 units, the opening balance is 1,000,000.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_sdk.ids import new_id

from .conftest import (
    ACCOUNT,
    EXPIRY,
    OTHER_ACCOUNT,
    SIMBANK,
    SIMCALL,
    SIMFUT,
    SIMPUT,
    T0,
    TENANT_A,
    TENANT_B,
    World,
)  # fmt: skip
from .test_reconcile import checks, found
from .test_service import D, make_report, money, open_account, read_csv

OPENING = D(1000000)
DAY1, DAY2, LAST = date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 31)
AFTER_CLOSE = timedelta(minutes=45)  # from T0 (09:30) to after that day's close (10:00)


def cash(world: World) -> Decimal:
    return money(world.portfolio()["cash"][0])


def position(world: World, instrument: str) -> dict[str, Any]:
    (found_,) = [
        p for p in world.positions(include_closed=True) if p["instrument_id"] == instrument
    ]
    return found_


def settlement_entries(world: World) -> list[dict[str, Any]]:
    return [e for e in world.entries() if e["source_id"].startswith(("daily:", "final:"))]


@pytest.mark.req("V3-12.01", "V3-11.09")
def test_a_future_is_not_paid_for_and_settles_each_day_in_cash(world: World) -> None:
    """Bought 500 at 310. Settled at 312 that day: 500 x 2 = 1,000 comes in. Settled at 309
    the next day: 500 x 3 = 1,500 goes out."""
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    assert cash(world) == OPENING, "the contract value of 155,000 is not paid"

    world.market.settle(SIMFUT, DAY1, "312")
    world.clock.advance(minutes=45)
    held = position(world, SIMFUT)
    assert cash(world) == OPENING + 1000
    assert held["quantity"] == "500" and held["margined"] is True
    assert held["settled_through"] == "2026-12-23" and held["expiry"].startswith("2026-12-31T10:00")
    assert money(held["realized_pnl"]) == D(1000)
    assert money(held["average_cost"]) == D(312), "carried at the settlement price"
    assert money(held["cost_basis"]) == D(156000)
    entries = settlement_entries(world)
    assert {(e["ledger_account"], e["direction"], money(e["amount"])) for e in entries} == {
        ("cash:INR", "DEBIT", D(1000)), ("realized_pnl:INR", "CREDIT", D(1000)),
    }  # fmt: skip
    assert {e["source_id"] for e in entries} == {f"daily:{SIMFUT}:2026-12-23"}
    assert all(e["source_type"] == "ADJUSTMENT" and e["simulated"] for e in entries)
    posted = [e for e in world.outbox() if e.event_type == "ledger.posted/v1"]
    assert posted[-1].payload["reason"] == "Daily settlement of 2026-12-23, at 312 INR."
    assert posted[-1].simulated is True

    world.market.settle(SIMFUT, DAY2, "309")
    world.clock.advance(days=1)
    assert cash(world) == OPENING + 1000 - 1500
    assert position(world, SIMFUT)["settled_through"] == "2026-12-24"
    assert money(position(world, SIMFUT)["realized_pnl"]) == D(-500)

    # With a price of 309.50 the position is worth the 250 since the last settlement and
    # stands for its full contract value.
    world.market.set_price(SIMFUT, "309.50")
    held = position(world, SIMFUT)
    assert money(held["market_value"]) == money(held["unrealized_pnl"]) == D(250)
    assert money(held["notional_value"]) == D(154750)
    portfolio = world.portfolio()
    assert money(portfolio["equity"]) == OPENING - 500 + 250
    assert money(portfolio["gross_exposure"]) == money(portfolio["net_exposure"]) == D(154750)
    assert money(portfolio["positions_cost"]) == D(0) and portfolio["simulated"] is True


@pytest.mark.req("V3-12.01")
def test_reading_again_books_nothing_twice_and_does_not_ask_again_at_once(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, DAY1, "312")
    world.clock.advance(minutes=45)
    assert cash(world) == OPENING + 1000
    asked, entries = len(world.market.settlement_calls), len(world.entries())
    for _ in range(3):
        world.positions()
        world.portfolio()
    assert len(world.market.settlement_calls) == asked, "asked at most once a minute"
    world.clock.advance(minutes=2)
    assert cash(world) == OPENING + 1000 and len(world.entries()) == entries
    assert len(world.market.settlement_calls) == asked + 1
    instrument, first, last = world.market.settlement_calls[-1]
    assert instrument == SIMFUT and first <= DAY1 <= last


@pytest.mark.req("V3-12.01")
def test_a_future_closed_pays_the_whole_difference_whichever_days_were_settled(
    world: World,
) -> None:
    """Bought 500 at 310, sold at 311 two days later, 20 of fees each way: 500 less 40 in
    all, whether or not anyone read the account while the contract was held."""
    open_account(world)
    world.market.settle(SIMFUT, DAY1, "312")
    world.market.settle(SIMFUT, DAY2, "309")
    world.apply(world.fill(SIMFUT, "BUY", "500", "310", fees={"brokerage": "20"}))
    world.apply(
        world.fill(SIMFUT, "SELL", "500", "311", fees={"brokerage": "20"}, at=T0 + timedelta(days=2))
    )  # fmt: skip
    world.clock.advance(days=2, minutes=5)
    assert cash(world) == OPENING + 500 - 40
    closed = position(world, SIMFUT)
    assert closed["quantity"] == "0" and money(closed["realized_pnl"]) == D(500)
    assert money(closed["fees_paid"]) == D(40)
    # The days it was held are booked as they happened: +1,000, -1,500, then +1,000 at the sale.
    by_day = {
        e["source_id"]: money(e["amount"]) * (1 if e["direction"] == "DEBIT" else -1)
        for e in settlement_entries(world)
        if e["ledger_account"] == "cash:INR"
    }
    assert by_day == {
        f"daily:{SIMFUT}:2026-12-23": D(1000), f"daily:{SIMFUT}:2026-12-24": D(-1500),
    }  # fmt: skip
    world.clock.advance(days=1)
    asked = len(world.market.settlement_calls)
    world.positions()
    assert len(world.market.settlement_calls) == asked, "nothing is held: no later day matters"


@pytest.mark.req("V3-12.01", "V3-11.09")
def test_a_future_held_to_expiry_is_closed_at_the_final_settlement_price(world: World) -> None:
    """Bought 500 at 310, settled at 312 on the first day, ends at 313.37 (the close of
    what it is written on, not a price on the contract's own tick): 500 x 3.37 = 1,685.
    The simulated exchange's charge on a bought contract that ends with a value is 0.05% of
    the 156,685 it is settled at: 78.34 (78.3425 rounded)."""
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, DAY1, "312")
    world.market.settle(SIMFUT, LAST, "313.37", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    assert world.positions() == [], "a contract that has ended is not an open position"
    ended = position(world, SIMFUT)
    assert ended["quantity"] == "0" and money(ended["realized_pnl"]) == D("1685.00")
    assert money(ended["final_settlement_price"]) == D("313.37")
    assert money(ended["fees_paid"]) == D("78.34")
    assert cash(world) == OPENING + D("1685.00") - D("78.34")
    charged = [e for e in world.entries() if e["source_type"] == "FEE"]
    # The charge is its own line; the cash line of the settlement is the net of both.
    assert [(e["ledger_account"], e["direction"], money(e["amount"])) for e in charged] == [
        ("fees:taxes:INR", "DEBIT", D("78.34"))
    ]
    assert all(e["source_id"] == f"final:{SIMFUT}:2026-12-31" for e in charged)
    portfolio = world.portfolio()
    assert portfolio["open_positions"] == 0 and portfolio["valuation_complete"] is True
    assert money(portfolio["equity"]) == OPENING + D("1685.00") - D("78.34")
    assert money(portfolio["net_pnl"]) == D("1685.00") - D("78.34")
    posted = [e for e in world.outbox() if e.event_type == "ledger.posted/v1"]
    assert posted[-1].payload["reason"] == (
        "Final settlement at expiry on 2026-12-31, at 313.37 INR. The contract has ended."
    )
    asked = len(world.market.settlement_calls)
    world.clock.advance(days=3)
    world.positions()
    assert len(world.market.settlement_calls) == asked, "an ended contract is not asked about"


@pytest.mark.req("V3-12.01", "V3-11.09")
def test_a_bought_option_is_paid_in_full_and_pays_its_worth_at_expiry(world: World) -> None:
    """A 310 call bought at 4.20 for 500 units costs 2,100. A day's settlement price moves
    no money for an option. It ends 3.37 in the money and pays 1,685: a loss of 415, and a
    charge of 0.15% of the 1,685, 2.53. A 310 put bought at 2.50 costs 1,250 and ends
    worthless: all of it is lost, no more, and nothing is charged on nothing."""
    open_account(world)
    world.apply(world.fill(SIMCALL, "BUY", "500", "4.20"), world.fill(SIMPUT, "BUY", "500", "2.50"))
    assert cash(world) == OPENING - 2100 - 1250
    world.market.settle(SIMCALL, DAY1, "5.10")
    world.market.settle(SIMPUT, DAY1, "1.90")
    world.clock.advance(minutes=45)
    assert cash(world) == OPENING - 3350 and settlement_entries(world) == []
    call = position(world, SIMCALL)
    assert call["margined"] is False and money(call["cost_basis"]) == D(2100)
    assert call["settled_through"] == "2026-12-23"

    world.market.settle(SIMCALL, LAST, "3.37", final=True)
    world.market.settle(SIMPUT, LAST, "0", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    assert world.positions() == []
    assert cash(world) == OPENING - 3350 + D("1685.00") - D("2.53")
    call, put = position(world, SIMCALL), position(world, SIMPUT)
    assert money(call["fees_paid"]) == D("2.53") and money(put["fees_paid"]) == D(0)
    assert money(call["realized_pnl"]) == D("-415.00")
    assert money(put["realized_pnl"]) == D(-1250), "the most a bought option loses is its price"
    assert money(put["final_settlement_price"]) == D(0)


@pytest.mark.req("V3-12.01")
def test_a_sold_option_keeps_its_price_less_what_it_pays_at_expiry(world: World) -> None:
    """The ledger books what happened; whether such an order may be placed is for the risk
    service. A 310 call sold at 4.20 brings in 2,100 and pays 1,685 when it ends at 3.37."""
    open_account(world)
    world.apply(world.fill(SIMCALL, "SELL", "500", "4.20"))
    assert cash(world) == OPENING + 2100
    world.market.settle(SIMCALL, LAST, "3.37", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    assert cash(world) == OPENING + 2100 - D("1685.00"), "the seller pays no charge at the end"
    assert money(position(world, SIMCALL)["realized_pnl"]) == D("415.00")


@pytest.mark.req("V3-12.01", "V3-11.09")
def test_nothing_is_booked_while_the_settlement_prices_cannot_be_read(world: World) -> None:
    """The ledger never fills the gap with a quote or a guess. The position stays as it
    was, without a current value, until the data service answers."""
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, LAST, "313.37", final=True)
    world.market.set_price(SIMFUT, "999")  # a quote is never what a contract is settled at
    world.market.down = True
    world.clock.now = EXPIRY + timedelta(minutes=5)
    held = position(world, SIMFUT)
    assert held["quantity"] == "500" and held["final_settlement_price"] is None
    assert held["market_value"] is None and cash(world) == OPENING
    assert world.portfolio()["valuation_complete"] is False
    assert settlement_entries(world) == []

    world.market.down = False
    assert cash(world) == OPENING + D("1685.00") - D("78.34")
    assert position(world, SIMFUT)["quantity"] == "0"


@pytest.mark.req("V3-12.01")
def test_an_answer_about_another_contract_or_currency_is_not_booked(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, DAY1, "312", stated_for=SIMCALL)
    world.clock.advance(minutes=45)
    assert cash(world) == OPENING and position(world, SIMFUT)["settled_through"] is None
    world.market.settlements[SIMFUT].clear()
    world.market.settle(SIMFUT, DAY1, "4", currency="USDT")
    world.clock.advance(minutes=5)
    assert cash(world) == OPENING and settlement_entries(world) == []


@pytest.mark.req("V3-12.01")
def test_a_trade_timed_after_the_contract_ended_is_not_booked(world: World) -> None:
    open_account(world)
    late = world.fill(SIMFUT, "BUY", "500", "310", at=EXPIRY)
    assert world.apply(late)["parked"] == 1
    assert world.positions() == [] and cash(world) == OPENING
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"


@pytest.mark.req("V3-12.01")
def test_a_fill_that_arrives_late_corrects_the_days_already_settled(world: World) -> None:
    """500 bought at 310 are settled at 312: +1,000. A second fill of the same morning, 500
    at 311, arrives afterwards. The day's settlement is booked again for 1,000 units:
    1,000 x 312 - 155,000 - 155,500 = 1,500. The first booking is reversed, not edited."""
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, DAY1, "312")
    world.clock.advance(minutes=45)
    assert cash(world) == OPENING + 1000
    world.apply(world.fill(SIMFUT, "BUY", "500", "311", at=T0 + timedelta(minutes=10)))
    assert cash(world) == OPENING + 1500
    daily = [e for e in settlement_entries(world) if e["ledger_account"] == "cash:INR"]
    assert [(e["source_type"], e["direction"], money(e["amount"])) for e in daily] == [
        ("ADJUSTMENT", "DEBIT", D(1000)), ("CORRECTION", "CREDIT", D(1000)),
        ("ADJUSTMENT", "DEBIT", D(1500)),
    ]  # fmt: skip
    assert daily[1]["reverses_entry_id"] == daily[0]["entry_id"]
    assert money(position(world, SIMFUT)["cost_basis"]) == D(312000)


@pytest.mark.req("V3-12.01", "V3-12.05")
def test_a_late_fill_dated_before_the_first_trade_books_the_earlier_days(world: World) -> None:
    """500 bought at 310 on the 25th and settled at 312 that day: +1,000. Then a fill of
    500 at 300 arrives that was made on the 22nd. The days before the first trade are now
    asked for too: 305, 306, 308, then 312. Day by day the account made 500 x 5 = 2,500,
    500 x 1 = 500, 500 x 2 = 1,000 and, with both lots on the 25th, 500 x 4 + 500 x 2 =
    3,000: the same 7,000 in all, each part on its own day."""
    open_account(world)
    days = {22: "305", 23: "306", 24: "308", 25: "312"}
    for day, price in days.items():
        world.market.settle(SIMFUT, date(2026, 12, day), price)
    world.clock.advance(days=2, minutes=45)  # 25 December, after the close
    world.apply(world.fill(SIMFUT, "BUY", "500", "310", at=T0 + timedelta(days=2)))
    assert cash(world) == OPENING + 1000
    world.apply(world.fill(SIMFUT, "BUY", "500", "300", at=T0 - timedelta(days=1)))
    world.clock.advance(minutes=2)
    assert cash(world) == OPENING + 7000
    by_day: dict[str, Decimal] = {}
    for e in settlement_entries(world):
        if e["ledger_account"] == "cash:INR":
            signed = money(e["amount"]) * (1 if e["direction"] == "DEBIT" else -1)
            by_day[e["source_id"]] = by_day.get(e["source_id"], D(0)) + signed
    assert by_day == {
        f"daily:{SIMFUT}:2026-12-22": D(2500), f"daily:{SIMFUT}:2026-12-23": D(500),
        f"daily:{SIMFUT}:2026-12-24": D(1000), f"daily:{SIMFUT}:2026-12-25": D(3000),
    }  # fmt: skip
    report = make_report(world, "PNL")
    _, rows = read_csv(world.client.get(report["download_url"], headers=world.user()).text)
    assert sorted(D(r["gain_or_loss"]) for r in rows) == [
        D(500),
        D(1000),
        D(1000),
        D(2000),
        D(2500),
    ]
    # Read again later: nothing more is booked.
    entries = len(world.entries())
    world.clock.advance(minutes=5)
    assert cash(world) == OPENING + 7000 and len(world.entries()) == entries


@pytest.mark.req("V3-27.05", "V3-12.01")
def test_a_futures_order_is_reconciled_on_the_differences_it_paid(world: World) -> None:
    """A future's fill moves no cash for its value, so the cash comparison is made over the
    whole instrument: value sold less value bought, plus what is still carried, less fees."""
    open_account(world)
    bought = new_id("order")
    world.apply(
        world.fill(SIMFUT, "BUY", "500", "310", order=bought, fees={"brokerage": "20"}),
        world.order(bought, SIMFUT, "BUY", "500", state="FILLED", filled="500"),
    )
    (finding,) = found(world, bought)
    assert finding["status"] == "RECONCILED"
    assert checks(finding)["CASH"]["expected"] == checks(finding)["CASH"]["found"] == "-20"

    world.market.settle(SIMFUT, DAY1, "312")
    world.clock.advance(minutes=45)
    assert cash(world) == OPENING - 20 + 1000
    sold = new_id("order")
    world.apply(
        world.fill(SIMFUT, "SELL", "500", "311", order=sold, fees={"brokerage": "20"},
                   at=world.clock.now),
        world.order(sold, SIMFUT, "SELL", "500", state="FILLED", filled="500"),
    )  # fmt: skip
    (finding,) = found(world, sold)
    assert finding["status"] == "RECONCILED"
    by_name = checks(finding)
    assert by_name["POSITION"]["expected"] == by_name["POSITION"]["found"] == "0"
    # (311 - 310) x 500 = 500, less 40 of fees.
    assert by_name["CASH"]["expected"] == by_name["CASH"]["found"] == "460"
    assert cash(world) == OPENING + 460


@pytest.mark.req("V3-27.05")
def test_an_order_in_a_contract_that_then_ended_still_reconciles(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMCALL, "BUY", "500", "4.20"))
    world.market.settle(SIMCALL, LAST, "3.37", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    assert position(world, SIMCALL)["quantity"] == "0"
    # An order state that arrives after the end is compared with a position of nothing.
    order = new_id("order")
    world.apply(
        world.fill(SIMBANK, "BUY", "1", "1500", order=order, at=world.clock.now),
        world.order(order, SIMBANK, "BUY", "1", state="FILLED", filled="1"),
    )
    assert found(world, order)[0]["status"] == "RECONCILED"


@pytest.mark.req("V3-12.01")
def test_what_a_futures_trade_moved_is_listed_as_its_difference_not_its_value(
    world: World,
) -> None:
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310", fees={"brokerage": "20"}))
    world.apply(world.fill(SIMFUT, "SELL", "500", "311.50", at=T0 + timedelta(minutes=20)))
    rows = world.get(f"/v1/accounts/{ACCOUNT}/settlements")["items"]
    by_side = {r["side"]: money(r["cash"]) for r in rows}
    assert by_side == {"BUY": D(-20), "SELL": D(750)}
    assert all(r["simulated"] for r in rows)


@pytest.mark.req("V3-03.10")
def test_settlement_prices_are_kept_for_one_workspace_only(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, DAY1, "312")
    world.clock.advance(minutes=45)
    world.positions()

    async def read(tenant: str) -> list[Any]:
        async with world.store.transaction(tenant) as tx:
            return list(await tx.settlement_prices(SIMFUT))

    mine = world.client.portal.call(read, TENANT_A)  # type: ignore[union-attr]
    assert [(r.trading_date, r.kind, r.price) for r in mine] == [(DAY1, "DAILY", D(312))]
    assert isinstance(mine[0].recorded_at, datetime) and mine[0].data_source == "SYNTHETIC"
    assert mine[0].fee_schedule is None, "a day's settlement carries no charge"
    assert world.client.portal.call(read, TENANT_B) == []  # type: ignore[union-attr]


@pytest.mark.req("V3-12.05")
def test_the_gains_report_lists_each_days_settlement_and_adds_up(world: World) -> None:
    """Bought 500 at 310, settled at 312 (+1,000) and 309 (-1,500), sold at 311 (+1,000):
    three lines that come to the 500 the trade made."""
    open_account(world)
    world.market.settle(SIMFUT, DAY1, "312")
    world.market.settle(SIMFUT, DAY2, "309")
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.apply(world.fill(SIMFUT, "SELL", "500", "311", at=T0 + timedelta(days=2)))
    world.clock.advance(days=2, minutes=5)
    assert cash(world) == OPENING + 500
    report = make_report(world, "PNL")
    assert report["row_count"] == 3 and report["simulated"] is True
    download = world.client.get(report["download_url"], headers=world.user())
    _, rows = read_csv(download.text)
    assert [D(r["gain_or_loss"]) for r in rows] == [D(1000), D(-1500), D(1000)]
    assert [r["closing_trade_id"] for r in rows[:2]] == [
        f"daily:{SIMFUT}:2026-12-23", f"daily:{SIMFUT}:2026-12-24",
    ]  # fmt: skip


@pytest.mark.req("V3-12.01", "V3-12.05")
@pytest.mark.parametrize("ended", [False, True])
def test_late_fills_book_the_earlier_days_of_a_contract_that_is_no_longer_held(
    world: World, ended: bool
) -> None:
    """500 bought at 310 on the 25th, then closed at 312 or ended at 312: +1,000 and nothing
    is held. Then both sides of an older trade arrive: 500 bought at 300 on the 22nd and sold
    at 307 on the 24th, +3,500. The older days are asked for although nothing is held any
    more: 500 x 5 = 2,500 on the 22nd and 500 x 1 = 500 on the 23rd. The rest, 500 x 1 =
    500, comes with the sale."""
    # A bought future that ends with a value pays the simulated exchange's charge on it:
    # 0.05% of 500 x 312 = 78. One that was sold before the end pays none there.
    charge = D(78) if ended else D(0)
    open_account(world)
    for day, price in {22: "305", 23: "306", 24: "308", 25: "312"}.items():
        world.market.settle(SIMFUT, date(2026, 12, day), price)
    world.clock.advance(days=2, minutes=45)  # 25 December, after the close
    world.apply(world.fill(SIMFUT, "BUY", "500", "310", at=T0 + timedelta(days=2)))
    if ended:
        world.market.settle(SIMFUT, date(2026, 12, 31), "312", final=True)
        world.clock.advance(days=7)
    else:
        closed = world.fill(SIMFUT, "SELL", "500", "312", at=T0 + timedelta(days=2, minutes=5))
        world.apply(closed)
    for _ in range(2):
        world.clock.advance(minutes=2)
        assert cash(world) == OPENING + 1000 - charge
    asked = len(world.market.settlement_calls)
    world.clock.advance(minutes=2)
    assert cash(world) == OPENING + 1000 - charge
    assert len(world.market.settlement_calls) == asked, "nothing new, so nothing is asked"

    world.apply(world.fill(SIMFUT, "BUY", "500", "300", at=T0 - timedelta(days=1)))
    world.apply(world.fill(SIMFUT, "SELL", "500", "307", at=T0 + timedelta(days=1)))
    world.clock.advance(minutes=2)
    assert cash(world) == OPENING + 4500 - charge
    by_day: dict[str, Decimal] = {}
    for e in settlement_entries(world):
        if e["ledger_account"] == "cash:INR":
            signed = money(e["amount"]) * (1 if e["direction"] == "DEBIT" else -1)
            by_day[e["source_id"]] = by_day.get(e["source_id"], D(0)) + signed
    assert by_day[f"daily:{SIMFUT}:2026-12-22"] == D(2500)
    assert by_day[f"daily:{SIMFUT}:2026-12-23"] == D(500)
    # And then it is quiet again.
    entries, asked = len(world.entries()), len(world.market.settlement_calls)
    world.clock.advance(minutes=5)
    assert cash(world) == OPENING + 4500 - charge and len(world.entries()) == entries
    assert len(world.market.settlement_calls) == asked


@pytest.mark.req("V3-02.03", "V3-02.04", "V3-12.01")
def test_the_charge_at_the_end_is_fixed_to_the_schedule_in_force_when_it_was_recorded(
    world: World,
) -> None:
    """A schedule version is never changed, and the version is kept with the recorded
    price, so booking the same contract again later gives the same charge."""
    from aadhi_sdk import fees

    open_account(world)
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, LAST, "313.37", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    world.positions()

    async def read() -> list[Any]:
        async with world.store.transaction(TENANT_A) as tx:
            return list(await tx.settlement_prices(SIMFUT))

    (final,) = world.client.portal.call(read)  # type: ignore[union-attr]
    assert final.kind == "FINAL" and final.fee_schedule == fees.SIM_CONTRACTS.version
    assert fees.SIM_CONTRACTS.basis == "ASSUMED"


@pytest.mark.req("V3-02.03", "V3-02.04", "V3-12.01")
def test_the_charge_at_the_end_is_decided_for_each_account_not_by_who_read_first(
    world: World,
) -> None:
    """Two accounts of one workspace hold the same contract to its end: one from an imported
    trade, one from simulated fills. The final price is recorded once for both, when the
    first of them is read. The simulated account pays the simulated exchange's charge
    (78.34 on 156,685) and the imported one does not, whichever is read first."""
    open_account(world)
    world.apply(world.imported(SIMFUT, "BUY", "500", "310", account=OTHER_ACCOUNT))
    world.apply(world.fill(SIMFUT, "BUY", "500", "310"))
    world.market.settle(SIMFUT, LAST, "313.37", final=True)
    world.clock.now = EXPIRY + timedelta(minutes=5)
    other = world.user(accounts=(OTHER_ACCOUNT,))
    imported = world.get(
        f"/v1/accounts/{OTHER_ACCOUNT}/positions", headers=other, params={"include_closed": True}
    )["items"]
    assert [(p["quantity"], money(p["fees_paid"])) for p in imported] == [("0", D(0))]
    assert money(imported[0]["realized_pnl"]) == D("1685.00")
    mine = position(world, SIMFUT)
    assert mine["quantity"] == "0" and money(mine["fees_paid"]) == D("78.34")
    assert cash(world) == OPENING + D("1685.00") - D("78.34")
