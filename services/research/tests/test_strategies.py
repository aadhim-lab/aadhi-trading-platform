"""The built-in strategy families, each on a price path made to show its behaviour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_research.backtest.engine import RunResult, run
from aadhi_research.strategy import indicators
from aadhi_research.strategy.builtin import _protective, build_strategy
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.sdk import Bar, Context, Position, View
from aadhi_research.strategy.spec import Risk, SpecError, parse_spec, spec_hash
from aadhi_research.strategy.templates import TEMPLATES
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import FREE, T0, D, flat_cost, make_bars, rules_for

A = "ins_" + "0" * 26
B = "ins_" + "0" * 25 + "1"
pytestmark = [pytest.mark.req("V3-02.12", "V3-06.07")]


def path(*closes: str, volume: str = "1000000") -> list[Bar]:
    """Bars that open at the previous close and range a little around both prices."""
    out = []
    last = D(closes[0])
    for day, text in enumerate(closes):
        close = D(text)
        out.append(Bar(T0 + timedelta(days=day), last, max(last, close) + D("0.5"), min(last, close) - D("0.5"), close, D(volume)))  # fmt: skip
        last = close
    return out


def play(spec: dict[str, Any], bars: dict[str, list[Bar]], cash: str = "100000", cost: Any = FREE) -> RunResult:  # fmt: skip
    ids = list(bars)
    return run(build_strategy(parse_spec(spec), ids), bars, {i: rules_for(i) for i in ids}, cost, initial_cash=D(cash), currency="INR")  # fmt: skip


def test_grid_buys_each_level_on_the_way_down_and_sells_one_level_up() -> None:
    """Down through three levels and back up: three round trips of one step each."""
    spec = {"kind": "GRID", "params": {"lower": "90", "upper": "110", "levels": 5, "order_amount": "9500"}}  # fmt: skip
    result = play(spec, {A: path("108", "108", "104", "99", "94", "99", "104", "111", "111")})
    buys = [(f.price, f.quantity) for f in result.fills if f.side == "BUY"]
    sells = [f.price for f in result.fills if f.side == "SELL"]
    assert buys == [(D("105"), D(90)), (D("100"), D(95)), (D("95"), D(100))]
    assert sorted(sells) == [D("100"), D("105"), D("110")]
    assert result.net_pnl == 90 * 5 + 95 * 5 + 100 * 5


def test_grid_with_a_stop_gets_out_when_the_price_leaves_the_range() -> None:
    spec = {"kind": "GRID", "params": {"lower": "90", "upper": "110", "levels": 5, "order_amount": "9500"},
            "risk": {"stop_loss_pct": "5"}}  # fmt: skip
    result = play(spec, {A: path("108", "108", "99", "92", "84", "80", "80", "95", "95")})
    assert result.fills[-1].reason == "grid stop"
    assert [f.side for f in result.fills].count("BUY") == 4  # every level down to 90
    assert all(f.at <= T0 + timedelta(days=5) for f in result.fills)  # nothing bought back later


def test_dca_buys_the_same_amount_on_schedule_whatever_the_price() -> None:
    spec = {"kind": "DCA", "params": {"amount": "1000", "every_bars": 2, "max_buys": 3}}
    result = play(spec, {A: path("100", "100", "50", "50", "200", "200", "100", "100")})
    buys = [f for f in result.fills if f.side == "BUY"]
    assert [(f.at.day - T0.day, f.quantity) for f in buys] == [(1, D(10)), (3, D(20)), (5, D(5))]


@pytest.mark.req("V3-02.02", "V3-08.01")
def test_dca_buys_more_while_the_price_is_well_below_its_average_and_only_then() -> None:
    """Twice the amount while the close is 10 percent or more below the average of three bars, the usual amount otherwise, also while the average has no value yet."""
    spec = {"kind": "DCA", "params": {"amount": "1000", "every_bars": 1, "max_buys": 50, "dip": {"average_bars": 3, "below_pct": "10", "multiple": "2"}}}  # fmt: skip
    result = play(spec, {A: path("100", "100", "100", "80", "80", "80", "100")})
    buys = [f for f in result.fills if f.side == "BUY"]
    # Decided at 100, 100, 100 (no dip), at 80 against an average of 93.3 (a dip), at 80
    # against 86.7 (not 10 percent below) and at 80 against 80.
    assert [f.reason for f in buys] == ["scheduled buy"] * 3 + ["larger buy in a dip"] + ["scheduled buy"] * 2  # fmt: skip
    assert buys[4].quantity == 12 and buys[3].quantity == 25, (
        "2,000 and 1,000 at 80, in whole units"
    )


@given(
    closes=st.lists(st.integers(20, 200), min_size=4, max_size=25),
    below=st.integers(1, 40), multiple=st.sampled_from(["1.5", "2", "4"]), bars=st.integers(2, 5),
)  # fmt: skip
def test_a_dip_only_ever_makes_a_buy_larger_and_never_adds_or_drops_one(closes: list[int], below: int, multiple: str, bars: int) -> None:  # fmt: skip
    """With the dip option the same buys are made on the same bars; each costs the usual amount or its multiple, never anything else."""
    plain = {"kind": "DCA", "params": {"amount": "1000", "every_bars": 1}}
    dips = {"kind": "DCA", "params": {**plain["params"], "max_buys": 1000, "dip": {"average_bars": bars, "below_pct": str(below), "multiple": multiple}}}  # fmt: skip
    bars_ = {A: path(*map(str, closes))}
    usual, larger = play(plain, bars_, cash="100000000"), play(dips, bars_, cash="100000000")
    usual_buys, larger_buys = ([f for f in r.fills if f.side == "BUY"] for r in (usual, larger))
    assert [f.at for f in usual_buys] == [f.at for f in larger_buys]
    for one, other in zip(usual_buys, larger_buys, strict=True):
        times = D(multiple) if other.reason == "larger buy in a dip" else D(1)
        assert other.reason in ("scheduled buy", "larger buy in a dip")
        # Whole units: the larger buy is the multiple of the usual one, less than a unit apart.
        assert one.quantity * times - 1 < other.quantity <= one.quantity * times + times


def test_what_the_description_says_can_be_spent_holds_for_each_instrument_when_prices_only_fall() -> None:  # fmt: skip
    """Two instruments, prices that only fall: every buy after the first few is the larger one. Each instrument spends up to the stated figure and not more, so two spend up to twice it."""
    params = {"amount": "1000", "every_bars": 1, "max_buys": 5, "dip": {"average_bars": 2, "below_pct": "1", "multiple": "3"}}  # fmt: skip
    spec = {"kind": "DCA", "params": params}
    assert "at most 15000 is spent on each instrument, until a take profit starts the count again" in summarise(parse_spec(spec))  # fmt: skip
    falling = [str(1000 - 60 * k) for k in range(12)]
    result = play(spec, {A: path(*falling), B: path(*falling)}, cash="10000000")
    for instrument in (A, B):
        buys = [f for f in result.fills if f.instrument_id == instrument and f.side == "BUY"]
        spent = sum((f.quantity * f.price for f in buys), D(0))
        assert len(buys) == 5 and D(9000) < spent <= D(15000)
    assert sum((f.quantity * f.price for f in result.fills), D(0)) > D(15000), "both together spend more than the figure for one"  # fmt: skip


def test_a_dip_setting_is_checked_and_rules_without_one_are_stored_as_before() -> None:
    plain = parse_spec({"kind": "DCA", "params": {"amount": "1000", "every_bars": 2}})
    assert "dip" not in plain.to_wire()["params"], "so the hash of every older DCA is unchanged"
    for wrong in ({"multiple": "1"}, {"multiple": "6"}, {"below_pct": "100"}, {"average_bars": 1}, {"average_bars": 201}):  # fmt: skip
        dip = {"average_bars": 20, "below_pct": "10", "multiple": "2"} | wrong
        with pytest.raises(SpecError):
            parse_spec({"kind": "DCA", "params": {"amount": "1000", "every_bars": 2, "max_buys": 5, "dip": dip}})  # fmt: skip
    with pytest.raises(SpecError, match="needs max_buys"):
        parse_spec({"kind": "DCA", "params": {"amount": "1000", "every_bars": 2, "dip": {"average_bars": 20, "below_pct": "10", "multiple": "2"}}})  # fmt: skip
    sentence = summarise(parse_spec({"kind": "DCA", "params": {"amount": "1000", "every_bars": 2, "max_buys": 5, "dip": {"average_bars": 20, "below_pct": "10", "multiple": "2"}}}))  # fmt: skip
    assert "2 times as much" in sentence and "10% below its average of 20 bars" in sentence
    assert "keeps falling" in sentence and "at most 10000 is spent on each instrument" in sentence
    assert "whatever the price" not in sentence


def test_dca_take_profit_sells_everything_and_starts_again() -> None:
    spec = {"kind": "DCA", "params": {"amount": "1000", "every_bars": 1, "take_profit_pct": "20"}}
    result = play(spec, {A: path("100", "100", "100", "130", "130", "130")})
    sides = [f.side for f in result.fills]
    assert sides[:4] == ["BUY", "BUY", "BUY", "SELL"] and result.fills[3].reason == "take profit"


def test_rebalancing_sells_what_rose_and_buys_what_fell() -> None:
    """Half and half; one doubles; the next bar trades both back towards half."""
    spec = {"kind": "REBALANCING", "params": {"weights": {A: "50", B: "50"}, "threshold_pct": "10"}}
    bars = {A: path("100", "100", "200", "200", "200"), B: path("100", "100", "100", "100", "100")}
    result = play(spec, bars)
    opening = result.fills[:2]
    assert {(f.instrument_id, f.side, f.quantity) for f in opening} == {(A, "BUY", D(500)), (B, "BUY", D(500))}  # fmt: skip
    rebalance = [f for f in result.fills[2:] if f.reason == "rebalance"]
    assert [(f.instrument_id, f.side, f.quantity) for f in rebalance] == [(A, "SELL", D(125)), (B, "BUY", D(250))]  # fmt: skip


def test_rebalancing_needs_exactly_the_instruments_it_names() -> None:
    spec = parse_spec({"kind": "REBALANCING", "params": {"weights": {A: "50", B: "50"}}})
    with pytest.raises(ValueError, match="exactly the instruments"):
        build_strategy(spec, [A])
    with pytest.raises(ValueError, match="exactly one instrument"):
        build_strategy(parse_spec({"kind": "GRID", "params": {"lower": "1", "upper": "2", "levels": 2, "order_amount": "5"}}), [A, B])  # fmt: skip


def test_a_stop_loss_ends_a_rule_based_position_and_the_strategy_can_enter_again() -> None:
    spec = {
        "kind": "MEAN_REVERSION",
        "params": {"entry": {"left": {"price": "close"}, "op": "LT", "right": {"value": "100"}}},
        "risk": {"stop_loss_pct": "10", "take_profit_pct": "10"},
    }
    result = play(spec, {A: path("101", "99", "99", "80", "80", "95", "95")})
    assert [(f.side, f.reason) for f in result.fills[:4]] == [
        ("BUY", "entry rule"), ("SELL", "stop loss"), ("BUY", "entry rule"), ("SELL", "take profit"),
    ]  # fmt: skip
    assert (result.fills[1].price, result.fills[3].price) == (D("89.10"), D("88.00"))


def _dip_buyer(**risk: str) -> dict[str, Any]:
    return {"kind": "MEAN_REVERSION", "params": {"entry": {"left": {"price": "close"}, "op": "LT", "right": {"value": "100"}}}, "risk": risk}  # fmt: skip


@pytest.mark.req("V3-08.01")
def test_after_a_rise_the_stop_moves_to_the_cost_and_not_before() -> None:
    """Bought at 99. After a close of 112, more than 10 percent above the cost, a fall is sold at 99 and not lower. A rise to 105 moves nothing, and without the setting nothing is sold."""
    risen = {A: path("101", "99", "99", "112", "112", "95", "95", "120")}
    moved = play(_dip_buyer(breakeven_after_pct="10"), risen)
    assert [(f.side, f.reason, f.price) for f in moved.fills[:2]] == [("BUY", "entry rule", D("99.00")), ("SELL", "stop loss", D("99.00"))]  # fmt: skip
    assert [f.reason for f in play(_dip_buyer(), risen).fills] == ["entry rule", "end of test"]
    too_little = {A: path("101", "99", "99", "105", "105", "95", "95", "120")}
    assert [f.reason for f in play(_dip_buyer(breakeven_after_pct="10"), too_little).fills] == ["entry rule", "end of test"]  # fmt: skip
    with_stop = play(_dip_buyer(breakeven_after_pct="10", stop_loss_pct="20"), risen)
    assert with_stop.fills[1].price == D("99.00"), (
        "the higher of the two stops is the one that is reached"
    )


@pytest.mark.req("V3-08.01")
@settings(max_examples=200, deadline=None)
@given(
    cost=st.decimals(min_value=D(1), max_value=D(100000), places=2),
    high_pct=st.decimals(min_value=D(-50), max_value=D(300), places=1),
    after=st.decimals(min_value=D("0.5"), max_value=D(100), places=1),
    stop=st.one_of(st.none(), st.decimals(min_value=D(1), max_value=D(50), places=1)),
    trail=st.one_of(st.none(), st.decimals(min_value=D(1), max_value=D(50), places=1)),
)
def test_moving_the_stop_to_the_cost_only_ever_raises_it(
    cost: Decimal, high_pct: Decimal, after: Decimal, stop: Decimal | None, trail: Decimal | None
) -> None:
    """Whatever the other stops: with the setting the stop is never lower than without, it is at least the cost once the close has been far enough above it, and unchanged before."""
    position = Position(D(10), cost, max(cost * (1 + high_pct / 100), D("0.01")))
    usual = {
        k: v for k, v in (("stop_loss_pct", stop), ("trailing_stop_pct", trail)) if v is not None
    }
    before = [o.price for o in _protective(Risk(**usual), A, position) if o.order_type == "STOP"]
    after_ = [o.price for o in _protective(Risk(**usual, breakeven_after_pct=after), A, position) if o.order_type == "STOP"]  # fmt: skip
    reached = position.highest_close >= cost * (1 + after / 100)
    if not reached:
        assert after_ == before
        return
    [price] = after_
    assert price is not None and price >= cost and all(price >= old for old in before if old is not None)  # fmt: skip
    assert price == max([cost, *(old for old in before if old is not None)])


@pytest.mark.req("V3-08.01")
def test_the_moving_stop_is_checked_said_in_words_and_leaves_older_rules_as_they_were() -> None:
    assert "breakeven_after_pct" not in parse_spec(_dip_buyer(stop_loss_pct="10")).to_wire()["risk"], "so every older hash is unchanged"  # fmt: skip
    sentence = summarise(parse_spec(_dip_buyer(breakeven_after_pct="7.5")))
    assert "Once the price has closed 7.5% above the average cost, sell if it falls back to the average cost." in sentence  # fmt: skip
    assert "ends a little below even" in sentence and "a fall that jumps past that price is sold lower." in sentence  # fmt: skip
    with pytest.raises(SpecError, match="below take_profit_pct"):
        parse_spec(_dip_buyer(breakeven_after_pct="10", take_profit_pct="10"))
    with pytest.raises(SpecError):
        parse_spec(_dip_buyer(breakeven_after_pct="0"))
    with pytest.raises(SpecError, match="rule strategies only"):
        parse_spec({"kind": "GRID", "params": {"lower": "90", "upper": "110", "levels": 5, "order_amount": "1000"}, "risk": {"breakeven_after_pct": "5"}})  # fmt: skip
    # Regular buying adds to what it holds: a buy in a dip lowers the cost, and the high from
    # before that buy would then count as a rise and sell the dip at once.
    with pytest.raises(SpecError, match="bought once and then held"):
        parse_spec({"kind": "DCA", "params": {"amount": "1000", "every_bars": 4}, "risk": {"breakeven_after_pct": "10"}})  # fmt: skip
    assert not [p for t in TEMPLATES if t.kind.value in ("DCA", "GRID", "REBALANCING") for p in t.parameters if p.path == "risk.breakeven_after_pct"]  # fmt: skip


HALF_AT_TEN = {"first_target": {"rise_pct": "10", "sell_pct": "50"}}


def _with(risk: dict[str, Any]) -> dict[str, Any]:
    return _dip_buyer() | {"risk": risk}


@pytest.mark.req("V3-08.01")
def test_a_part_is_sold_once_at_the_first_target_and_the_rest_stays_under_the_other_exits() -> None:
    """1,010 bought at 99. After a close of 112, more than ten percent above the cost, half is sold at the next price, and only once although the price goes on rising. The rest is sold by its stop, which is in the market on every bar, and the next position has a first target of its own."""
    rising = play(_with(HALF_AT_TEN), {A: path("101", "99", "99", "112", "112", "130", "130")})
    assert [(f.side, f.reason, f.price, f.quantity) for f in rising.fills] == [
        ("BUY", "entry rule", D("99.00"), D(1010)), ("SELL", "first target", D("112.00"), D(505)),
        ("SELL", "end of test", D("130.00"), D(505)),
    ]  # fmt: skip
    again = play(_with(HALF_AT_TEN | {"stop_loss_pct": "10"}), {A: path("101", "99", "99", "112", "112", "80", "80", "95", "95", "112", "112")})  # fmt: skip
    assert [(f.reason, f.quantity) for f in again.fills] == [
        ("entry rule", D(1010)), ("first target", D(505)), ("stop loss", D(505)),
        ("entry rule", D(1269)), ("first target", D(634)), ("end of test", D(635)),
    ]  # fmt: skip
    never = play(_with(HALF_AT_TEN), {A: path("101", "99", "99", "105", "105", "104")})
    assert [f.reason for f in never.fills] == ["entry rule", "end of test"]
    # The stop for everything held is replaced, in the same decision, by one for what is
    # left. A fall on the very bar on which the part is sold is stopped at the stop's price.
    fall = play(_with(HALF_AT_TEN | {"stop_loss_pct": "10"}), {A: path("101", "99", "99", "112", "60", "60")})  # fmt: skip
    assert [(f.reason, f.price, f.quantity) for f in fall.fills][:3] == [
        ("entry rule", D("99.00"), D(1010)), ("first target", D("112.00"), D(505)), ("stop loss", D("89.10"), D(505)),
    ]  # fmt: skip


@pytest.mark.req("V3-08.01")
@pytest.mark.parametrize("sell", ["10", "90"])
def test_no_part_is_sold_when_it_or_the_rest_would_be_too_small_an_order(sell: str) -> None:
    """Ten units at 99 where the smallest order is 500. A tenth is 112 and too small to sell. Nine tenths would leave one unit, whose stop would be too small to rest. Neither part is sold, and the stop for everything stays: sold at 89.10, not at 60."""
    risk = {"stop_loss_pct": "10", "first_target": {"rise_pct": "10", "sell_pct": sell}}
    bars = {A: path("101", "99", "99", "112", "113", "114", "60", "60")}
    small = {A: rules_for(A, min_notional=D(500))}
    result = run(build_strategy(parse_spec(_with(risk)), [A]), bars, small, FREE, initial_cash=D(1000), currency="INR")  # fmt: skip
    assert [(f.reason, f.price, f.quantity) for f in result.fills][:2] == [
        ("entry rule", D("99.00"), D(10)), ("stop loss", D("89.10"), D(10)),
    ]  # fmt: skip
    assert all(f.reason != "first target" for f in result.fills)


@pytest.mark.req("V3-08.01")
def test_the_stop_and_take_profit_are_replaced_for_the_rest_in_the_decision_that_sells_the_part() -> (
    None
):
    """One decision cancels the stop and take profit for everything, sells the part and asks for both again for what is left. When only some of the part was filled, the next decision asks for them for everything held."""
    from aadhi_research.strategy.sdk import Fill

    risk = HALF_AT_TEN | {"stop_loss_pct": "10", "take_profit_pct": "30"}
    strategy = build_strategy(parse_spec(_with(risk)), [A])
    bar = Bar(T0, *[D(112)] * 4, D(1))

    def decide(quantity: int) -> Any:
        held = {A: Position(D(quantity), D(100), D(112))}
        view = View([bar] * 30, {name: [None] * 30 for name in strategy.indicators}, 29)
        return strategy.on_bar(Context(now=T0, step=5, views={A: view}, cash=D(0), equity=D(0), positions=held, open_orders=(), rules={A: rules_for(A)}))  # fmt: skip

    first = decide(100)
    assert sorted(first.cancel) == [f"stop:{A}", f"take:{A}"]
    assert [(o.order_type, o.quantity, o.sell_all, o.price) for o in first.orders] == [
        ("MARKET", D(50), False, None), ("STOP", D(50), False, D(90)), ("LIMIT", D(50), False, D(130)),
    ]  # fmt: skip
    strategy.on_fill(Fill(T0, A, "SELL", D(20), D(112), D(112), D(0), "MARKET", "first target", f"part:{A}", True, D(240)))  # fmt: skip
    after = decide(80)
    assert not after.cancel and [(o.order_type, o.quantity, o.sell_all) for o in after.orders] == [
        ("STOP", None, True), ("LIMIT", None, True),
    ]  # fmt: skip


@pytest.mark.req("V3-08.01")
@settings(max_examples=120, deadline=None)
@given(
    closes=st.lists(st.integers(60, 160), min_size=8, max_size=40),
    rise=st.sampled_from(["1", "5", "20"]),
    sell=st.sampled_from(["10", "33.3", "50", "90"]),
    stop=st.one_of(st.none(), st.sampled_from(["5", "15"])),
)
def test_the_first_target_sells_at_most_once_for_a_position_and_never_more_than_its_part(
    closes: list[int], rise: str, sell: str, stop: str | None
) -> None:
    """Whatever the prices: between two purchases there is at most one sale at the first target, it is in whole units, not more than its part of what was bought, and never below its price."""
    risk: dict[str, Any] = {"first_target": {"rise_pct": rise, "sell_pct": sell}}
    if stop is not None:
        risk["stop_loss_pct"] = stop
    result = play(_with(risk), {A: path(*map(str, closes))})
    bought, paid, parts = D(0), D(0), 0
    for fill in result.fills:
        if fill.side == "BUY":
            bought, paid, parts = fill.quantity, fill.price, 0
        elif fill.reason == "first target":
            parts += 1
            assert parts == 1 and 0 < fill.quantity <= bought * D(sell) / 100
            assert fill.quantity == fill.quantity.to_integral_value()
            assert fill.order_type == "MARKET" and fill.tag == f"part:{A}" and paid > 0
        elif fill.reason == "stop loss" and stop is not None:
            # Also on the bar on which the part is sold: at the stop, or at the open below it.
            assert fill.price <= paid * (1 - D(stop) / 100) + D("0.05")
    held = sum((f.quantity if f.side == "BUY" else -f.quantity for f in result.fills), D(0))
    assert held == 0, "everything bought is sold by the end, part and rest together"


@pytest.mark.req("V3-08.01")
def test_the_first_target_is_checked_remembered_and_leaves_older_rules_as_they_were() -> None:
    import json

    from aadhi_research.strategy.sdk import Fill

    plain = parse_spec(_dip_buyer(stop_loss_pct="10"))
    assert "first_target" not in plain.to_wire()["risk"], "so every older hash is unchanged"
    assert build_strategy(plain, [A]).snapshot() == {}, "and rules without one remember nothing, as before"  # fmt: skip
    empty = parse_spec(_with({"stop_loss_pct": "10", "first_target": {}}))
    assert empty.risk.first_target is None and spec_hash(empty) == spec_hash(plain), "a form left empty"  # fmt: skip
    with pytest.raises(SpecError):
        parse_spec(_with({"first_target": {"rise_pct": "10"}}))
    sentence = summarise(parse_spec(_with(HALF_AT_TEN)))
    assert "Sell 50% of what is held, once, at the next price after a close 10% above the average cost, in whole lots." in sentence  # fmt: skip
    for wrong in ({"sell_pct": "100"}, {"sell_pct": "0"}, {"rise_pct": "0"}, {"rise_pct": "1001"}):
        with pytest.raises(SpecError):
            parse_spec(_with({"first_target": HALF_AT_TEN["first_target"] | wrong}))
    with pytest.raises(SpecError, match="below take_profit_pct"):
        parse_spec(_with(HALF_AT_TEN | {"take_profit_pct": "10"}))
    for other in (
        {"kind": "DCA", "params": {"amount": "1000", "every_bars": 4}},
        {"kind": "GRID", "params": {"lower": "90", "upper": "110", "levels": 5, "order_amount": "1000"}},
    ):  # fmt: skip
        with pytest.raises(SpecError, match="first_target needs a position that is bought once"):
            parse_spec(other | {"risk": HALF_AT_TEN})
    # A bot stores what the strategy remembers. One started again does not sell the part twice.
    spec = parse_spec(_with(HALF_AT_TEN))
    first = build_strategy(spec, [A])
    first.on_fill(Fill(datetime(2026, 1, 1, tzinfo=UTC), A, "SELL", D(5), D(110), D(110), D(1), "MARKET", "first target", f"part:{A}", False, D(50)))  # fmt: skip
    state = json.loads(json.dumps(first.snapshot()))
    assert state == {"parted": [A]}
    second = build_strategy(spec, [A])
    second.restore(state)
    assert second.snapshot() == first.snapshot()


def test_momentum_and_breakout_templates_trade_on_a_trending_path() -> None:
    """The remaining beta families run end to end and stay long only."""
    from aadhi_research.strategy import templates

    rising, choppy = make_bars(400, drift=60, seed=3), make_bars(400, drift=-30, seed=3)
    for kind in ("MOMENTUM", "BREAKOUT", "TREND_FOLLOWING", "MEAN_REVERSION"):
        spec = next(t.spec for t in templates.TEMPLATES if t.kind.value == kind)
        bars = choppy if kind == "MEAN_REVERSION" else rising
        result = play(spec, {A: bars}, cash="1000000", cost=flat_cost())
        assert result.fills, kind
        held = D(0)
        for fill in result.fills:
            held += fill.quantity if fill.side == "BUY" else -fill.quantity
            assert held >= 0


def test_a_strategy_continues_from_its_snapshot_exactly() -> None:
    """A bot stores what a strategy remembers after each bar. A fresh strategy given that
    snapshot decides the rest of the run exactly as the one that never stopped."""
    import json

    from aadhi_research.strategy.builtin import DcaStrategy, GridStrategy
    from aadhi_research.strategy.sdk import Fill
    from aadhi_research.strategy.spec import DcaParams, GridParams, Risk

    grid_params = GridParams(lower=Decimal(90), upper=Decimal(110), levels=5, order_amount=Decimal(1000))  # fmt: skip
    first = GridStrategy(grid_params, Risk(), "ins")
    first.on_fill(Fill(datetime(2026, 1, 1, tzinfo=UTC), "ins", "BUY", Decimal(10), Decimal(95), Decimal(95), Decimal(1), "LIMIT", "", "grid:buy:1", False, None))  # fmt: skip
    state = json.loads(json.dumps(first.snapshot()))
    second = GridStrategy(grid_params, Risk(), "ins")
    second.restore(state)
    assert second.snapshot() == first.snapshot() == {"held": ["0", "10", "0", "0", "0"], "stopped": False}  # fmt: skip

    dca = DcaStrategy(DcaParams(amount=Decimal(100), every_bars=1, max_buys=3), Risk())
    dca._buys["ins"] = 2
    again = DcaStrategy(DcaParams(amount=Decimal(100), every_bars=1, max_buys=3), Risk())
    again.restore(json.loads(json.dumps(dca.snapshot())))
    assert again._buys == {"ins": 2}


# -- sizing by how much the price moves ------------------------------------------------

SIZED = {
    "kind": "CUSTOM_RULES",
    "params": {
        "indicators": {"move": {"type": "ATR", "period": 3}},
        "entry": {"left": {"price": "close"}, "op": "GT", "right": {"value": "0"}},
        "sizing": {"indicator": "move", "move_pct": "1"},
    },
}


def swinging(base: str, swing: str, days: int = 8) -> list[Bar]:
    """Bars that close where they opened and reach ``swing`` above and below it each day."""
    price, by = D(base), D(swing)
    return [Bar(T0 + timedelta(days=day), price, price + by, price - by, price, D(1_000_000)) for day in range(days)]  # fmt: skip


def asked(spec: dict[str, Any], bars: dict[str, list[Bar]], equity: Decimal) -> dict[str, Decimal]:
    """What the strategy asks to spend on each instrument after the last bar, holding nothing."""
    strategy = build_strategy(parse_spec(spec), list(bars))
    views = {}
    for instrument_id, series in bars.items():
        columns = {name: [getattr(b, name) for b in series] for name in ("open", "high", "low", "close")}  # fmt: skip
        computed = {
            name: indicators.compute(i.type, i.period, source=columns[i.source], high=columns["high"],
                                     low=columns["low"], close=columns["close"], width=i.width)
            for name, i in strategy.indicators.items()
        }  # fmt: skip
        views[instrument_id] = View(series, computed, len(series) - 1)
    context = Context(
        now=T0, step=0, views=views, cash=equity, equity=equity, positions={}, open_orders=(),
        rules={i: rules_for(i) for i in bars},
    )  # fmt: skip
    return {o.instrument_id: o.quote_amount for o in strategy.on_bar(context).orders if o.quote_amount is not None}  # fmt: skip


@pytest.mark.req("V3-09.07")
def test_a_purchase_is_smaller_the_more_the_price_moves() -> None:
    """Two instruments at the same price: the one that moves 8 a day gets a quarter of the money of the one that moves 2, so the usual daily move of either changes the account by the same 1 percent."""
    spent = asked(SIZED, {A: swinging("100", "1"), B: swinging("100", "4")}, D(100_000))
    assert spent == {A: D(50_000), B: D(12_500)}  # A would be 100,000: held to its equal part
    wide = SIZED | {"params": SIZED["params"] | {"allocation_pct": "100", "sizing": {"indicator": "move", "move_pct": "0.5"}}}  # fmt: skip
    assert asked(wide, {A: swinging("100", "1"), B: swinging("100", "4")}, D(100_000)) == {A: D(25_000), B: D(6_250)}  # fmt: skip


@pytest.mark.req("V3-09.07")
def test_nothing_is_bought_while_the_move_is_not_known() -> None:
    """Before the average true range has a value the purchase cannot be sized, and it is left out and not made at full size."""
    assert asked(SIZED, {A: swinging("100", "1", days=2)}, D(100_000)) == {}
    assert asked(SIZED, {A: swinging("100", "0")}, D(100_000)) == {}  # a price that never moved


@pytest.mark.req("V3-09.07")
@settings(max_examples=200, deadline=None)
@given(
    st.lists(st.tuples(st.integers(20, 400), st.integers(0, 60)), min_size=5, max_size=40),
    st.sampled_from(["0.05", "0.3", "1", "5"]), st.integers(1, 100), st.integers(1_000, 10_000_000),
)  # fmt: skip
def test_sizing_only_ever_makes_a_purchase_smaller(
    days: Any, move_pct: str, allocation: int, equity: int
) -> None:
    """Any prices, any setting: a sized purchase is never more than the instrument's equal part, never more than the same rules without sizing ask for, and its usual daily move is at most the stated share of the account."""
    bars = [Bar(T0 + timedelta(days=n), D(p), D(p + w), D(max(p - w, 1)), D(p), D(1_000_000)) for n, (p, w) in enumerate(days)]  # fmt: skip
    params = SIZED["params"] | {"allocation_pct": str(allocation), "sizing": {"indicator": "move", "move_pct": move_pct}}  # fmt: skip
    plain = {k: v for k, v in params.items() if k != "sizing"}
    sized = asked(SIZED | {"params": params}, {A: bars, B: bars}, D(equity))
    unsized = asked(SIZED | {"params": plain}, {A: bars, B: bars}, D(equity))
    part = D(equity) * D(allocation) / 100 / 2
    assert unsized == {A: part, B: part}
    for amount in sized.values():
        assert 0 < amount <= part
        move = indicators.atr([b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 3)[-1]  # fmt: skip
        assert move is not None and amount * move / bars[-1].close <= D(equity) * D(move_pct) / 100 * D("1.000001")  # fmt: skip


@pytest.mark.req("V3-08.02")
def test_sizing_is_part_of_the_rules_and_old_rules_keep_their_hash() -> None:
    """Sizing changes the hash and is read back in words; rules without it are stored as before it existed. It must name an average true range that the rules define."""
    plain = {"kind": "CUSTOM_RULES", "params": {k: v for k, v in SIZED["params"].items() if k != "sizing"}}  # fmt: skip
    assert "sizing" not in parse_spec(plain).to_wire()["params"]
    assert spec_hash(parse_spec(plain)) != spec_hash(parse_spec(SIZED))
    assert parse_spec(SIZED).to_wire()["params"]["sizing"] == {"indicator": "move", "move_pct": "1"}
    assert "Buys less of an instrument the more it moves" in summarise(parse_spec(SIZED))
    for wrong in ({"indicator": "other", "move_pct": "1"}, {"indicator": "move", "move_pct": "0"}):
        with pytest.raises(SpecError):
            parse_spec(SIZED | {"params": SIZED["params"] | {"sizing": wrong}})
    not_a_range = SIZED["params"] | {"indicators": {"move": {"type": "SMA", "period": 3}}}
    with pytest.raises(SpecError):
        parse_spec(SIZED | {"params": not_a_range})


@pytest.mark.req("V3-02.12", "V3-09.07")
def test_the_sized_templates_trade_several_instruments_and_put_less_into_the_wilder_one() -> None:
    """Both templates that size by movement buy a calm and a wild rising instrument, and spend less on the wild one."""
    calm = make_bars(400, seed=3, drift=260, swing=600)
    wild = make_bars(400, seed=4, drift=700, swing=3000)
    for template_id in ("breakout-slow-sized", "trend-filtered-sized", "breakout-channel-sized", "trend-long-averages-sized"):  # fmt: skip
        template = next(t for t in TEMPLATES if t.template_id == template_id)
        result = play(template.spec, {A: calm, B: wild})
        first = {i: next(f for f in result.fills if f.instrument_id == i and f.side == "BUY") for i in (A, B)}  # fmt: skip
        assert first[B].quantity * first[B].price < first[A].quantity * first[A].price


def test_a_grid_never_asks_for_a_purchase_at_a_price_it_is_selling_at() -> None:
    """The sale of one level and the purchase of the next stand at the same price, and an
    account does not trade with itself."""
    from aadhi_research.strategy.builtin import GridStrategy
    from aadhi_research.strategy.sdk import Fill, OpenOrder
    from aadhi_research.strategy.spec import GridParams, Risk

    params = GridParams(lower=Decimal(90), upper=Decimal(110), levels=5, order_amount=Decimal(1000))
    held = GridStrategy(params, Risk(), "ins")
    held.on_fill(Fill(datetime(2026, 1, 1, tzinfo=UTC), "ins", "BUY", Decimal(10), Decimal(95), Decimal(95), Decimal(1), "LIMIT", "", "grid:buy:1", False, None))  # fmt: skip
    bar = Bar(T0, *[Decimal(109)] * 4, Decimal(1))
    resting = OpenOrder("grid:buy:2", "ins", "BUY", "LIMIT", Decimal(100), Decimal(10))
    decision = held.on_bar(
        Context(
            now=T0, step=1, views={"ins": View([bar], {}, 0)}, cash=Decimal(10_000),
            equity=Decimal(10_000), positions={}, open_orders=[resting], rules={"ins": rules_for("ins")},
        )
    )  # fmt: skip
    # Bought at 95, so it sells at 100. The purchases at 100 and 105 are out until it has.
    assert [(o.side, o.price) for o in decision.orders] == [("BUY", 90), ("SELL", 100)]
    assert list(decision.cancel) == ["grid:buy:2"]
    spec = parse_spec({"kind": "GRID", "params": {"lower": "90", "upper": "110", "levels": 5, "order_amount": "1000"}})  # fmt: skip
    assert "nothing is bought at that price or above it" in summarise(spec)
