"""The rules of their own for futures and options (``aadhi_risk.contracts``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk.contracts import (
    Contract,
    Demand,
    Facts,
    Line,
    cash_kept,
    check,
    margin_of,
    sold_loss,
)
from hypothesis import given, settings
from hypothesis import strategies as st

D = Decimal
R = models.ReasonCode
NOW = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
EXPIRY = NOW + timedelta(days=30)
pytestmark = [
    pytest.mark.req("V3-02.03", "V3-02.04", "V3-11.03"), pytest.mark.at("AT-03", "AT-08"),
]  # fmt: skip


def option(kind: str, strike: int, **changed: Any) -> Contract:
    made = Contract(f"{kind}{strike}", "OPTION", D(1), "INR", "index", EXPIRY, kind, D(strike))
    return replace(made, **changed)


FUTURE = Contract("future", "FUTURE", D(1), "INR", "index", EXPIRY)
CASH = D(100_000)


class Order:
    """One order put through the checks."""

    def __init__(
        self,
        side: str,
        quantity: int,
        contract: Contract,
        price: str,
        *lines: Line,
        cash: Decimal | None = CASH,
        now: datetime = NOW,
        known: bool = True,
    ) -> None:
        self.checks: dict[str, tuple[bool, models.ReasonCode, Any]] = {}
        self.demand: Demand | None = check(
            self._add, buying=side == "BUY", quantity=D(quantity), unit_price=D(price),
            contract=contract, facts=Facts(lines if known else None, cash), now=now,
        )  # fmt: skip

    def _add(self, name: str, passed: bool, reason: models.ReasonCode, *, limit: object = None, observed: object = None) -> bool:  # fmt: skip
        assert name not in self.checks, "each check is recorded once"
        self.checks[name] = (passed, reason, observed)
        return passed

    @property
    def failed(self) -> dict[str, models.ReasonCode]:
        return {name: reason for name, (passed, reason, _) in self.checks.items() if not passed}


def test_a_future_is_bought_on_margin_and_may_lose_its_whole_value() -> None:
    order = Order("BUY", 500, FUTURE, "310")
    assert order.failed == {} and order.demand is not None
    assert (order.demand.margin, order.demand.largest_loss) == (D(18600), D(155000))
    assert order.demand.basis == "ASSUMED" and "ASSUMED" in order.checks["margin_available"][2]
    short_of_cash = Order("BUY", 500, FUTURE, "310", cash=D("18599.99"))
    assert short_of_cash.failed == {"margin_available": R.RISK_LIMIT}
    assert Order("BUY", 500, FUTURE, "310", cash=D(18600)).failed == {}


def test_a_future_that_is_not_held_is_not_sold() -> None:
    assert Order("SELL", 500, FUTURE, "310").failed == {"no_short_future": R.INELIGIBLE}
    held = Line(FUTURE, held=D(500), price=D(310))
    assert Order("SELL", 500, FUTURE, "310", held, cash=D(0)).failed == {}
    assert "no_short_future" in Order("SELL", 1000, FUTURE, "310", held).failed
    # A sale that is still open has used up what is held.
    selling = replace(held, pending_sells=D(500))
    assert "no_short_future" in Order("SELL", 500, FUTURE, "310", selling).failed


def test_a_bought_option_costs_its_premium_and_can_lose_no_more() -> None:
    order = Order("BUY", 500, option("CALL", 310), "8")
    assert order.failed == {} and order.demand is not None
    assert (order.demand.margin, order.demand.largest_loss) == (0, D(4000))
    assert Order("BUY", 500, option("CALL", 310), "8", cash=D(3999)).failed == {
        "margin_available": R.RISK_LIMIT
    }


def test_an_option_is_sold_only_against_one_that_is_already_held() -> None:
    cover = Line(option("CALL", 320), held=D(500))
    covered = Order("SELL", 500, option("CALL", 310), "8", cover)
    assert covered.failed == {} and covered.demand is not None
    assert covered.demand.margin == covered.demand.largest_loss == D(5000)
    for reason, line in {
        "no cover": None,
        "only ordered": Line(option("CALL", 320), pending_buys=D(500)),
        "too little": Line(option("CALL", 320), held=D(400)),
        "being sold": Line(option("CALL", 320), held=D(500), pending_sells=D(1)),
        "a put": Line(option("PUT", 320), held=D(500)),
        "ends earlier": Line(option("CALL", 320, expiry=EXPIRY - timedelta(days=7)), held=D(500)),
        "another underlying": Line(option("CALL", 320, underlying_id="other"), held=D(500)),
        "a future": Line(FUTURE, held=D(500), price=D(310)),
    }.items():
        lines = [line] if line else []
        refused = Order("SELL", 500, option("CALL", 310), "8", *lines)
        assert refused.failed.get("option_sale_covered") == R.INELIGIBLE, reason
    # Smaller units on the bought side cover less.
    small = Line(option("CALL", 320, multiplier=D("0.5")), held=D(500))
    assert "option_sale_covered" in Order("SELL", 500, option("CALL", 310), "8", small).failed


def test_cover_is_used_once_and_kept_until_the_sold_option_is_bought_back() -> None:
    cover, sold = Line(option("CALL", 320), held=D(500)), option("CALL", 310)
    waiting = Line(sold, pending_sells=D(500))
    assert "option_sale_covered" in Order("SELL", 500, option("CALL", 330), "3", cover, waiting).failed  # fmt: skip
    short = Line(sold, held=D(-500))
    assert Order("SELL", 500, cover.contract, "3", cover, short).failed["cover_kept"] == R.INELIGIBLE  # fmt: skip
    # Buying back is always open, whatever the cash, and then the cover may go.
    back = Order("BUY", 500, sold, "8", cover, short, cash=D(0))
    assert back.failed == {} and back.demand is not None and back.demand.largest_loss == 0
    assert Order("SELL", 500, cover.contract, "3", cover, cash=D(0)).failed == {}
    # An order to buy it back that has not filled frees nothing yet.
    asked = replace(short, pending_buys=D(500))
    assert "cover_kept" in Order("SELL", 500, cover.contract, "3", cover, asked).failed


def test_selling_a_better_cover_than_is_needed_asks_for_the_margin_that_is_left() -> None:
    lines = [
        Line(option("CALL", 310), held=D(-500)),
        Line(option("CALL", 310, instrument_id="same"), held=D(500)),
        Line(option("CALL", 320), held=D(500)),
    ]
    order = Order("SELL", 500, lines[1].contract, "8", *lines, cash=D(4999))
    assert order.failed == {"margin_available": R.RISK_LIMIT}
    assert Order("SELL", 500, lines[1].contract, "8", *lines, cash=D(5000)).failed == {}


def test_an_ended_contract_or_one_whose_terms_are_not_known_is_not_traded() -> None:
    held = Line(FUTURE, held=D(500), price=D(310))
    ended = Order("SELL", 500, FUTURE, "310", held, now=EXPIRY)
    assert ended.failed == {"contract_open": R.INELIGIBLE}
    for missing in ("underlying_id", "expiry", "strike", "option_type"):
        order = Order("BUY", 500, replace(option("CALL", 310), **{missing: None}), "8")
        assert order.failed == {"contract_open": R.INELIGIBLE} and order.demand is None, missing
    dollars = Order("BUY", 500, option("CALL", 310, currency="USD"), "8")
    assert dollars.failed == {"contract_open": R.INELIGIBLE}, "margin is set in INR"
    elsewhere = Line(replace(FUTURE, currency="USD"), held=D(1), price=D(310))
    assert margin_of([elsewhere]) is None


def test_what_is_not_known_refuses_a_new_position_and_never_traps_an_old_one() -> None:
    unknown = {"margin_available": R.INCOMPLETE_EVIDENCE}
    assert Order("BUY", 500, FUTURE, "310", known=False).failed == {
        "contract_positions": R.INCOMPLETE_EVIDENCE
    }
    assert Order("BUY", 500, FUTURE, "310", cash=None).failed == unknown
    no_price = Line(replace(FUTURE, instrument_id="other"), held=D(500), price=None)
    call = Line(option("CALL", 310), held=D(500))
    assert Order("BUY", 500, option("CALL", 310), "8", no_price).failed == unknown
    assert Order("SELL", 500, call.contract, "8", no_price, call, cash=None).failed == {}
    future = Line(FUTURE, held=D(500), price=None)
    assert Order("SELL", 500, FUTURE, "310", no_price, future, cash=None).failed == {}


def test_the_margin_of_an_account_counts_orders_that_may_still_fill() -> None:
    lines = [
        Line(FUTURE, held=D(500), pending_buys=D(500), price=D(310)),
        Line(option("PUT", 300), held=D(500)),
        Line(option("PUT", 310), pending_sells=D(500)),
    ]
    assert margin_of(lines) == D(37200) + D(5000)
    assert margin_of([]) == 0
    assert margin_of([Line(option("PUT", 300), held=D(-1))]) is None
    assert margin_of([Line(FUTURE, held=D(-1), price=D(310))]) is None


def test_a_future_that_falls_never_frees_room() -> None:
    """The free cash has the loss of a future in it at once. 500 units bought at 310 need
    12,000 instead of 18,600 once they are at 200, and 55,000 is gone from the cash."""
    call = option("CALL", 310)

    def order(price: int, cash: Decimal) -> Order:
        held = Line(FUTURE, held=D(500), price=D(price))
        return Order("BUY", 100, call, "8", held, cash=cash + 500 * (D(price) - 310))

    assert order(310, D(19400)).failed == {}
    assert order(200, D(19400)).failed == {"margin_available": R.RISK_LIMIT}
    assert order(200, D(67800)).failed == {}
    assert order(200, D(67799)).failed == {"margin_available": R.RISK_LIMIT}


def test_the_margin_of_contracts_is_not_spent_on_anything_else() -> None:
    def buy(cost: str, cash: Decimal | None, *lines: Line) -> dict[str, tuple[bool, Any]]:
        seen: dict[str, tuple[bool, Any]] = {}

        def add(name: str, passed: bool, reason: models.ReasonCode, **_: object) -> bool:
            seen[name] = (passed, reason)
            return passed

        cash_kept(add, cost=D(cost), facts=Facts(lines, cash))
        return seen

    future = Line(FUTURE, held=D(500), price=D(310))
    assert buy("1400", D(20000), future) == {"margin_kept": (True, R.RISK_LIMIT)}
    assert buy("1400.01", D(20000), future) == {"margin_kept": (False, R.RISK_LIMIT)}
    assert buy("1", None, future) == {"margin_kept": (False, R.INCOMPLETE_EVIDENCE)}
    assert buy("1", D(5), replace(future, price=None)) == {
        "margin_kept": (False, R.INCOMPLETE_EVIDENCE)
    }
    # A bought option holds nothing, so the account's other limits say all there is to say.
    assert buy("1", D(0), Line(option("CALL", 310), held=D(500))) == {}


def test_what_sold_options_can_lose_is_counted_by_the_group_they_belong_to() -> None:
    lines = [
        Line(FUTURE, held=D(500), price=D(310)),
        Line(option("CALL", 310), held=D(-500)), Line(option("CALL", 320), held=D(500)),
        Line(option("PUT", 300), held=D(-100)), Line(option("PUT", 290), held=D(100)),
    ]  # fmt: skip
    assert sold_loss(lines) == D(6000)
    assert sold_loss(lines, option("CALL", 330)) == D(5000)
    assert sold_loss(lines, option("PUT", 330)) == D(1000)
    assert sold_loss(lines, FUTURE) == 0


def test_buying_back_may_take_the_cash_below_zero_but_not_below_what_the_cover_is_worth() -> None:
    """At 1,000 the sold 310 call costs 690 a unit to buy back: 345,000 with 5,000 there. It
    is allowed, because refusing it would trap the account, and the 320 call held against it
    is worth 340,000. Until that is sold nothing new can be opened."""
    cover, short = Line(option("CALL", 320), held=D(500)), Line(option("CALL", 310), held=D(-500))
    assert Order("BUY", 500, short.contract, "690", cover, short, cash=D(5000)).failed == {}
    cash = D(5000) - 500 * D(690)
    assert cash + 500 * D(680) == 0
    for contract, price in ((FUTURE, "1000"), (option("PUT", 300), "0.05"), (short.contract, "1")):
        opening = Order("BUY", 1, contract, price, cover, cash=cash)
        assert opening.failed == {"margin_available": R.RISK_LIMIT}
    sold = Order("SELL", 1, short.contract, "690", cover, cash=cash)
    assert "margin_available" in sold.failed
    assert Order("SELL", 500, cover.contract, "680", cover, cash=cash).failed == {}


@given(
    orders=st.lists(
        st.tuples(st.sampled_from(["BUY", "SELL"]), st.sampled_from(["future", "CALL", "PUT"]),
                  st.sampled_from((300, 310, 320)), st.integers(1, 6), st.integers(200, 420)),
        max_size=20,
    ),
    start=st.integers(0, 3000),
)  # fmt: skip
@settings(max_examples=200, deadline=None)
def test_after_every_opening_order_the_free_cash_covers_the_margin(
    orders: list[tuple[str, str, int, int, int]], start: int
) -> None:
    """Futures and options together while the price moves about: right after any order that
    was let through and opened something, the free cash is at least the margin."""
    cash, lines, last = D(start), {}, D(0)
    for side, kind, strike, quantity, spot in orders:
        contract = FUTURE if kind == "future" else option(kind, strike)
        inside = spot - strike if kind == "CALL" else strike - spot
        price = D(spot) if kind == "future" else D(max(inside, 0) + 5)
        if (future := lines.get("future")) is not None:
            cash += future.held * (spot - last)  # its gain or loss since the last look
            lines["future"] = replace(future, price=D(spot))
        last = D(spot)
        line = lines.get(contract.instrument_id, Line(contract, price=price))
        order = Order(side, quantity, contract, str(price), *lines.values(), cash=cash)
        if order.failed:
            continue
        way = 1 if side == "BUY" else -1
        opens = line.held >= 0 if side == "BUY" else (order.demand is None or order.demand.margin > 0)  # fmt: skip
        if kind != "future":
            cash -= way * quantity * price
        lines[contract.instrument_id] = replace(line, held=line.held + way * quantity, price=price)
        margin = margin_of(list(lines.values()))
        assert margin is not None, "nothing without a limit was let through"
        if opens:
            assert cash >= margin - D("0.01")


STRIKES = (290, 300, 310, 320, 330)
moves = st.lists(
    st.tuples(
        st.sampled_from(["BUY", "SELL"]), st.sampled_from(["CALL", "PUT"]),
        st.sampled_from(STRIKES), st.integers(1, 6), st.integers(1, 40), st.booleans(),
    ),
    max_size=25,
)  # fmt: skip


@given(orders=moves, start=st.integers(0, 400))
@settings(max_examples=300, deadline=None)
def test_no_run_of_accepted_option_orders_can_lose_more_than_the_cash_there_is(
    orders: list[tuple[str, str, int, int, int, bool]], start: int
) -> None:
    """Any run of orders at any prices, some left open: whatever the checks let through, the
    account can pay what it owes at expiry at every price of the underlying, with the open
    sales filled for nothing. Buying back is left out, because it is open at any price."""
    cash, lines = D(start), {}
    for side, kind, strike, quantity, price, fills in orders:
        contract = option(kind, strike)
        line = lines.get(contract.instrument_id, Line(contract))
        if side == "BUY" and (line.held < 0 or not fills):
            continue
        if Order(side, quantity, contract, str(price), *lines.values(), cash=cash).failed:
            continue
        way = 1 if side == "BUY" else -1
        if fills:
            line = replace(line, held=line.held + way * quantity)
            cash -= way * quantity * price
        else:
            line = replace(line, pending_sells=line.pending_sells + quantity)
        lines[contract.instrument_id] = line
    for end in (0, *STRIKES, 100_000):
        worth = cash
        for line in lines.values():
            strike = line.contract.strike
            assert strike is not None
            pays = end - strike if line.contract.option_type == "CALL" else strike - end
            worth += max(pays, D(0)) * line.lowest
        assert worth >= 0, (end, lines, cash)
