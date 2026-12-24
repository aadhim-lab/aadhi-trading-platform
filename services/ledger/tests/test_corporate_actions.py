"""Splits, bonus issues and dividends applied to positions (V3-02.02, V3-12.01)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from aadhi_ledger import reconcile
from aadhi_ledger.book import (
    Action,
    ActionType,
    CostBasis,
    Direction,
    Funding,
    Side,
    Trade,
    replay,
    scaled,
)  # fmt: skip
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import ACCOUNT, OTHER_ACCOUNT, RELIANCE, SIMBANK, TCS, TENANT_B, World
from .test_service import open_account

D = Decimal
NOV = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)
REQ = pytest.mark.req("V3-02.02", "V3-12.01")


def trade(n: int, side: str, quantity: str, price: str, *, day: int = 0, funding: Funding = Funding.BROKER) -> Trade:  # fmt: skip
    return Trade(
        trade_id=f"t{n}", instrument_id="ins_x", side=Side(side), quantity=D(quantity),
        price=D(price), currency="INR", multiplier=D(1),
        executed_at=NOV + timedelta(days=day, minutes=n), funding=funding, ordinal=n,
    )  # fmt: skip


def action(kind: str, day: int, *, new: int = 1, old: int = 1, cash: str = "0", name: str = "a1") -> Action:  # fmt: skip
    at = datetime(2026, 11, 2, tzinfo=UTC) + timedelta(days=day)
    return Action(name, ActionType(kind), at, new, old, D(cash))


def balances(result: Any) -> dict[str, Decimal]:
    net: dict[str, Decimal] = {}
    for booking in result.bookings:
        debit = sum(ln.amount for ln in booking.lines if ln.direction is Direction.DEBIT)
        credit = sum(ln.amount for ln in booking.lines if ln.direction is Direction.CREDIT)
        assert debit == credit, booking
        for ln in booking.lines:
            signed = ln.amount if ln.direction is Direction.DEBIT else -ln.amount
            net[ln.ledger_account] = net.get(ln.ledger_account, D(0)) + signed
    return net


# -- the booking ----------------------------------------------------------------------------


@REQ
def test_a_split_multiplies_the_quantity_and_keeps_the_cost_and_the_dates() -> None:
    trades = [trade(1, "BUY", "10", "2500"), trade(2, "BUY", "4", "2600", day=1)]
    result = replay(trades, CostBasis.FIFO, [action("SPLIT", 5, new=5)])
    assert [(lot.trade_id, lot.quantity, lot.cost) for lot in result.lots] == [
        ("t1", D(50), D(25000)), ("t2", D(20), D(10400)),
    ]  # fmt: skip
    assert [lot.opened_at for lot in result.lots] == [t.executed_at for t in trades]
    assert result.quantity == 70 and result.cost_basis == 35400
    assert result.average_cost == D("505.714285714286")
    (adjustment,) = result.adjustments
    assert (adjustment.quantity_before, adjustment.quantity_after) == (D(14), D(70))
    assert adjustment.fraction_not_carried == 0 and adjustment.cash == 0
    assert len(result.bookings) == 2, "a split moves no money"

    # Selling after the split closes the oldest lot at its own, unchanged, cost.
    sold = replay([*trades, trade(3, "SELL", "50", "520", day=9)], CostBasis.FIFO, [action("SPLIT", 5, new=5)])  # fmt: skip
    assert sold.realized_pnl == 50 * 520 - 25000
    assert sold.quantity == 20 and sold.cost_basis == 10400
    part = replay([*trades, trade(3, "SELL", "30", "520", day=9)], CostBasis.FIFO, [action("SPLIT", 5, new=5)])  # fmt: skip
    assert part.realized_pnl == 30 * 520 - 15000, "three fifths of the first lot's cost"
    assert balances(part)["position:ins_x"] == part.cost_basis == 20400


@REQ
def test_an_action_applies_only_to_what_was_held_before_its_ex_date() -> None:
    before, on_the_day = trade(1, "BUY", "10", "1000"), trade(2, "BUY", "3", "210", day=5)
    result = replay([before, on_the_day], CostBasis.FIFO, [action("SPLIT", 5, new=5)])
    assert [lot.quantity for lot in result.lots] == [D(50), D(3)], "bought ex-split: not split again"  # fmt: skip
    nothing_held = replay([trade(1, "BUY", "3", "210", day=6)], CostBasis.FIFO, [action("SPLIT", 5, new=5)])  # fmt: skip
    assert nothing_held.quantity == 3 and nothing_held.adjustments == ()
    flat = [trade(1, "BUY", "10", "100"), trade(2, "SELL", "10", "110", day=1)]
    assert replay(flat, CostBasis.FIFO, [action("DIVIDEND", 5, cash="4")]).adjustments == ()


@REQ
def test_a_bonus_carries_whole_shares_and_says_what_it_left_out() -> None:
    # One bonus share for every two held: 7 shares become 10.5, and 10 are carried.
    trades = [trade(1, "BUY", "3", "100"), trade(2, "BUY", "4", "110", day=1)]
    result = replay(trades, CostBasis.FIFO, [action("BONUS", 5, new=3, old=2)])
    assert [lot.quantity for lot in result.lots] == [D(4), D(6)], "3 x 1.5 = 4.5 and 7 x 1.5 = 10.5"  # fmt: skip
    assert result.quantity == 10 and result.cost_basis == 740, "the cost is all still there"
    (adjustment,) = result.adjustments
    assert adjustment.quantity_after == 10 and adjustment.fraction_not_carried == D("0.5")
    assert scaled(D(7), action("BONUS", 5, new=3, old=2)) == (D(10), D("0.5"))
    assert scaled(D(10), action("SPLIT", 5, new=1, old=3)) == (D(3), D("0.333333333333"))

    pooled = replay(trades, CostBasis.AVERAGE, [action("BONUS", 5, new=3, old=2)])
    assert pooled.quantity == 10 and pooled.cost_basis == 740 and len(pooled.lots) == 1


@REQ
def test_a_consolidation_that_leaves_no_whole_share_keeps_the_cost_in_view() -> None:
    # Ten into one, holding 7: no whole share is left. The cost is not written off as a
    # loss and not hidden; it waits in a named account for the cash the company pays.
    result = replay([trade(1, "BUY", "7", "100")], CostBasis.FIFO, [action("SPLIT", 5, new=1, old=10)])  # fmt: skip
    assert result.quantity == 0 and result.lots == () and result.realized_pnl == 0
    net = balances(result)
    assert net["suspense:corporate_action:INR"] == 700 and net["position:ins_x"] == 0
    assert result.adjustments[0].fraction_not_carried == D("0.7")
    small_first = replay(
        [trade(1, "BUY", "4", "100"), trade(2, "BUY", "26", "100", day=1)],
        CostBasis.FIFO, [action("SPLIT", 5, new=1, old=10)],
    )  # fmt: skip
    assert [(lot.trade_id, lot.quantity, lot.cost) for lot in small_first.lots] == [("t2", D(3), D(3000))]  # fmt: skip


@REQ
def test_a_dividend_pays_on_the_quantity_held_and_a_short_position_owes_it() -> None:
    trades = [trade(1, "BUY", "10", "2500", funding=Funding.CASH)]
    result = replay(trades, CostBasis.FIFO, [action("DIVIDEND", 5, cash="8.5")])
    net = balances(result)
    assert net["income:dividend:INR"] == -85 and net["cash:INR"] == -25000 + 85
    assert result.income == 85 and result.realized_pnl == 0 and result.quantity == 10
    assert result.adjustments[0].cash == 85
    assert result.bookings[-1].trade_id == "a1"

    short = replay([trade(1, "SELL", "10", "2500")], CostBasis.FIFO, [action("DIVIDEND", 5, cash="8.5")])  # fmt: skip
    assert balances(short)["income:dividend:INR"] == 85 and short.income == -85
    # After a split the dividend is on the new quantity.
    both = replay(trades, CostBasis.FIFO, [action("DIVIDEND", 9, cash="2", name="a2"), action("SPLIT", 5, new=5)])  # fmt: skip
    assert both.income == 100 and [a.action_id for a in both.adjustments] == ["a1", "a2"]


RAW = st.lists(
    st.tuples(
        st.sampled_from(["BUY", "SELL"]),
        st.integers(min_value=1, max_value=5000),
        st.decimals(min_value=D("0.05"), max_value=D("50000"), places=2),
        st.integers(min_value=0, max_value=20),
    ),
    min_size=1, max_size=10,
)  # fmt: skip
ACTIONS = st.lists(
    st.tuples(
        st.sampled_from(["SPLIT", "BONUS", "DIVIDEND"]),
        st.integers(min_value=0, max_value=21),
        st.integers(min_value=1, max_value=12),
        st.integers(min_value=1, max_value=12),
        st.decimals(min_value=D("0"), max_value=D("500"), places=2),
    ),
    max_size=4,
)  # fmt: skip


@REQ
@settings(max_examples=300, deadline=None)
@given(raw=RAW, acts=ACTIONS, method=st.sampled_from([CostBasis.FIFO, CostBasis.AVERAGE]))
def test_with_any_actions_every_booking_balances_and_the_books_agree(
    raw: list[tuple[str, int, Decimal, int]], acts: list[tuple[str, int, int, int, Decimal]],
    method: CostBasis,
) -> None:  # fmt: skip
    """For any trades and corporate actions: every booking balances; the position account
    is the open cost; cash moved by the trades and the dividends and nothing else; the
    quantity is the running total with each factor applied and the fraction dropped; and
    the result does not depend on the order things arrive."""
    trades = [
        Trade(f"t{n}", "ins_x", Side(side), D(q), p, "INR", D(1),
              NOV + timedelta(days=day, minutes=n), Funding.CASH, n)
        for n, (side, q, p, day) in enumerate(raw)
    ]  # fmt: skip
    actions = [
        action(kind, day, new=new if kind != "DIVIDEND" else 1, old=old if kind != "DIVIDEND" else 1,
               cash=format(cash, "f"), name=f"a{n}")
        for n, (kind, day, new, old, cash) in enumerate(acts)
    ]  # fmt: skip
    result = replay(trades, method, actions)
    net = balances(result)
    suspense = net.get("suspense:corporate_action:INR", D(0))
    position = net.get("position:ins_x", D(0))
    assert position == (result.cost_basis if result.quantity >= 0 else -result.cost_basis)
    assert -net.get("realized_pnl:INR", D(0)) == result.realized_pnl
    assert -net.get("income:dividend:INR", D(0)) == result.income
    flow = sum((-t.value if t.side is Side.BUY else t.value) for t in trades)
    assert net.get("cash:INR", D(0)) == flow + result.income
    assert sum(net.values()) == 0 and (suspense == 0 or result.adjustments)
    assert all(lot.cost >= 0 and lot.quantity != 0 for lot in result.lots)
    assert len({lot.quantity > 0 for lot in result.lots}) <= 1
    assert all(lot.quantity == lot.quantity.to_integral_value() for lot in result.lots)

    # The quantity, worked out with fractions and no lots.
    total = Fraction(0)
    timeline = sorted(
        [(a.effective_at, 0, a.action_id, a) for a in actions]
        + [(t.executed_at, 1, t.trade_id, t) for t in trades]
    )  # fmt: skip
    for _, _, _, item in timeline:
        if isinstance(item, Trade):
            total += int(item.quantity) if item.side is Side.BUY else -int(item.quantity)
        elif item.type is not ActionType.DIVIDEND:
            grown = abs(total) * item.numerator / item.denominator
            total = Fraction(int(grown)) * (1 if total >= 0 else -1)
    assert result.quantity == total
    assert reconcile.expected_position(trades, actions) == result.quantity
    again = replay(reversed(trades), method, reversed(actions))
    assert [b.digest for b in again.bookings] == [b.digest for b in result.bookings]


# -- through the service, on both stores ----------------------------------------------------


def position(world: World, instrument: str, account: str = ACCOUNT) -> dict[str, Any]:
    items = world.get(
        f"/v1/accounts/{account}/positions", params={"include_closed": True},
        headers=world.user(accounts=(account,)),
    )["items"]  # fmt: skip
    return next(p for p in items if p["instrument_id"] == instrument)


@REQ
def test_a_recorded_split_carries_imported_holdings_across_it(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500", at=NOV))
    world.apply(world.imported(TCS, "BUY", "2", "3900", at=NOV))
    world.apply(world.imported(RELIANCE, "BUY", "6", "2400", at=NOV, account=OTHER_ACCOUNT))
    before = len(world.entries())
    split = world.action(RELIANCE, "SPLIT", "2026-12-01", new=5)
    assert world.apply(split) == {"received": 1, "applied": 1, "duplicates": 0, "parked": 0, "posting_groups": 0}  # fmt: skip
    held = position(world, RELIANCE)
    assert held["quantity"] == "50" and held["cost_basis"]["amount"] == "25000"
    assert held["average_cost"]["amount"] == "500"
    assert held["adjustments"] == [
        {
            "corporate_action_id": split.payload["corporate_action_id"], "type": "SPLIT",
            "ex_date": "2026-12-01", "quantity_before": "10", "quantity_after": "50",
            "fraction_not_carried": "0", "cash": None,
        }
    ]  # fmt: skip
    assert held["simulated"] is False, "the user's own record stays their own record"
    assert position(world, RELIANCE, OTHER_ACCOUNT)["quantity"] == "30", "every account that held it"  # fmt: skip
    assert position(world, TCS)["quantity"] == "2" and position(world, TCS)["adjustments"] == []
    assert len(world.entries()) == before, "a split posts nothing"

    assert world.apply(split)["duplicates"] == 1
    assert position(world, RELIANCE)["quantity"] == "50", "not split twice"
    # A sale after the split is matched against the split quantity at the old cost.
    world.apply(world.imported(RELIANCE, "SELL", "20", "520", at=datetime(2026, 12, 3, 5, tzinfo=UTC)))  # fmt: skip
    sold = position(world, RELIANCE)
    assert sold["quantity"] == "30" and Decimal(sold["realized_pnl"]["amount"]) == 400
    assert "SOLD_MORE_THAN_BOUGHT" not in sold["notes"]


@REQ
def test_removing_a_recorded_action_undoes_it_and_a_late_copy_does_not_bring_it_back(
    world: World,
) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500", at=NOV))
    dividend = world.action(RELIANCE, "DIVIDEND", "2026-12-01", cash="9")
    world.apply(dividend)
    paid = [e for e in world.entries() if e["source_id"] == dividend.payload["corporate_action_id"]]
    assert {(e["ledger_account"], e["direction"], e["amount"]["amount"]) for e in paid} == {
        ("broker:INR", "DEBIT", "90"), ("income:dividend:INR", "CREDIT", "90"),
    }  # fmt: skip
    assert {e["source_type"] for e in paid} == {"ADJUSTMENT"}
    assert {e["effective_at"] for e in paid} == {"2026-12-01T00:00:00Z"}
    held = position(world, RELIANCE)
    assert held["dividends"] == {"amount": "90", "currency": "INR"}
    assert held["adjustments"][0]["cash"] == {"amount": "90", "currency": "INR"}
    assert held["realized_pnl"]["amount"] == "0", "a dividend is income, not a trading gain"

    removal = world.action(RELIANCE, "DIVIDEND", "2026-12-01", cash="9", removed=True,
                           action_id=dividend.payload["corporate_action_id"])  # fmt: skip
    assert world.apply(removal)["posting_groups"] == 1
    held = position(world, RELIANCE)
    assert held["dividends"]["amount"] == "0" and held["adjustments"] == []
    entries = world.entries()
    reversal = [e for e in entries if e["source_type"] == "CORRECTION"]
    assert {e["reverses_entry_id"] for e in reversal} == {e["entry_id"] for e in paid}
    assert len(entries) == 6, "the first entries stay; reversing entries are added"
    late = world.action(RELIANCE, "DIVIDEND", "2026-12-01", cash="9",
                        action_id=dividend.payload["corporate_action_id"])  # fmt: skip
    world.apply(late)
    assert position(world, RELIANCE)["dividends"]["amount"] == "0"
    assert len(world.entries()) == 6


@REQ
def test_a_trade_that_arrives_late_is_booked_on_the_right_side_of_the_split(world: World) -> None:
    world.apply(world.action(RELIANCE, "SPLIT", "2026-12-01", new=5))
    assert world.positions() == [], "nothing held, nothing to do"
    world.apply(world.imported(RELIANCE, "BUY", "3", "500", at=datetime(2026, 12, 2, 5, tzinfo=UTC)))  # fmt: skip
    assert position(world, RELIANCE)["quantity"] == "3"
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500", at=NOV))
    held = position(world, RELIANCE)
    assert held["quantity"] == "53" and held["cost_basis"]["amount"] == "26500"
    assert held["adjustments"][0]["quantity_before"] == "10"


@REQ
def test_an_action_recorded_ahead_takes_effect_when_its_ex_date_arrives(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMBANK, "BUY", "10", "1500"))
    assert world.portfolio()["cash"] == [{"amount": "985000", "currency": "INR"}]
    world.apply(world.action(SIMBANK, "BONUS", "2027-01-15", new=3, old=2))
    world.apply(world.action(SIMBANK, "DIVIDEND", "2027-01-20", cash="4"))
    assert position(world, SIMBANK)["quantity"] == "10" and position(world, SIMBANK)["adjustments"] == []  # fmt: skip
    world.clock.advance(days=23)  # 15 January 2027
    held = position(world, SIMBANK)
    assert held["quantity"] == "15" and [a["type"] for a in held["adjustments"]] == ["BONUS"]
    assert held["simulated"] is True
    world.clock.advance(days=5)
    portfolio = world.portfolio()
    assert portfolio["cash"] == [{"amount": "985060", "currency": "INR"}], "15 shares x 4"
    assert position(world, SIMBANK)["dividends"]["amount"] == "60"
    posted = [e for e in world.outbox() if e.event_type == "ledger.posted/v1"]
    assert posted[-1].payload["entries"][0]["source_type"] == "ADJUSTMENT"
    assert posted[-1].simulated is True
    again = len(world.entries())
    world.portfolio()
    assert len(world.entries()) == again, "applied once"


@REQ
@pytest.mark.req("V3-27.05")
def test_a_split_does_not_turn_a_reconciled_order_into_an_exception(world: World) -> None:
    order_id = new_id("order")
    world.apply(world.fill(SIMBANK, "BUY", "10", "1500", order=order_id, at=NOV))
    world.apply(world.action(SIMBANK, "SPLIT", "2026-12-01", new=2))
    world.apply(world.order(order_id, SIMBANK, "BUY", "10", state="FILLED", filled="10"))
    (finding,) = world.get(f"/v1/accounts/{ACCOUNT}/reconciliations")["items"]
    checks = {c["name"]: (c["agrees"], c["expected"], c["found"]) for c in finding["checks"]}
    assert finding["status"] == "RECONCILED"
    assert checks["FILL"] == (True, "10", "10") and checks["POSITION"] == (True, "20", "20")


@REQ
@pytest.mark.req("V3-13.15")
def test_only_the_data_service_announces_an_action_and_only_for_its_own_workspace(
    world: World,
) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500", at=NOV))
    split = world.action(RELIANCE, "SPLIT", "2026-12-01", new=5)
    assert world.deliver(split, by="ingress").status_code == 403
    assert world.deliver(split, by="oms").status_code == 403
    assert world.deliver(split, tenant=TENANT_B).status_code == 403
    assert world.client.post("/internal/v1/ledger/events", json={"events": [split.to_wire()]},
                             headers=world.user() | world.key()).status_code == 403  # fmt: skip
    assert position(world, RELIANCE)["quantity"] == "10"
    # Another workspace's recording of the same instrument changes nothing here.
    theirs = world.action(RELIANCE, "SPLIT", "2026-12-01", new=5, tenant=TENANT_B)
    assert world.deliver(theirs, tenant=TENANT_B).status_code == 200
    assert position(world, RELIANCE)["quantity"] == "10"
