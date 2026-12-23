"""The built-in strategy families, each on a price path made to show its behaviour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_research.backtest.engine import RunResult, run
from aadhi_research.strategy.builtin import build_strategy
from aadhi_research.strategy.sdk import Bar
from aadhi_research.strategy.spec import parse_spec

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
