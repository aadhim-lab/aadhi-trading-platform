"""The trade list and the figures built on it: every one after costs, worked out by hand."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from decimal import Decimal

import pytest
from aadhi_contracts import models
from aadhi_research.backtest import metrics
from aadhi_research.backtest.engine import RunResult
from aadhi_research.backtest.metrics import Segment, _return_range, round_trips
from aadhi_research.backtest.runner import execute
from aadhi_research.strategy.sdk import OrderRequest

from .conftest import T0, D, World, flat_cost, make_bars
from .test_engine import INS, bar, simulate
from .test_runner import inputs

pytestmark = [pytest.mark.req("V3-08.08"), pytest.mark.at("AT-04")]
V = models.BacktestVerdict


def test_a_trade_is_reported_before_and_after_costs() -> None:
    """Buy 100 at 200 and sell at 200 with 0.1% drag and a 0.1% fee each way: nothing
    before costs, and 80 lost on 20,000 after them."""
    bars = [bar(0, "200", "201", "199", "200"), bar(1, "200", "201", "199", "200"), bar(2, "200", "201", "199", "200")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(100))]}, bars, flat_cost())
    [trade] = round_trips(result, fold=None, sample="IN")
    assert (trade.entry_price, trade.exit_price, trade.quantity) == (D("200.20"), D("199.80"), D(100))  # fmt: skip
    assert (trade.entry_time, trade.exit_time) == (bars[1].start, bars[2].start)
    assert trade.gross_return == 0 and trade.net_return == D("-0.004")
    assert trade.side.value == "BUY" and trade.sample == "IN" and trade.fold is None


def test_a_sale_is_matched_with_the_oldest_units_first() -> None:
    """Ten bought at 100 and ten at 110. Fifteen sold at 120 closes the first ten and half
    of the second; the last five are closed when the run ends, at 130."""
    bars = [
        bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100"),
        bar(2, "110", "111", "109", "110"), bar(3, "120", "121", "119", "120"),
        bar(4, "130", "131", "129", "130"), bar(5, "130", "131", "129", "130"),
    ]  # fmt: skip
    plan = {
        0: [OrderRequest(INS, "BUY", quantity=D(10))],
        1: [OrderRequest(INS, "BUY", quantity=D(10))],
        2: [OrderRequest(INS, "SELL", quantity=D(15))],
    }
    result, _ = simulate(plan, bars)
    trades = round_trips(result, fold=2, sample="OUT")
    assert [(t.quantity, t.entry_price, t.exit_price) for t in trades] == [
        (D(10), D(100), D(120)), (D(5), D(110), D(120)), (D(5), D(110), D(130)),
    ]  # fmt: skip
    assert [t.gross_return for t in trades] == [D("0.2"), D("0.09090909"), D("0.18181818")]
    assert [t.net_return for t in trades] == [t.gross_return for t in trades]  # no costs here
    assert {(t.fold, t.sample) for t in trades} == {(2, "OUT")}


def test_the_trades_of_a_run_add_up_to_its_result_after_costs() -> None:
    plan = {
        n: [OrderRequest(INS, "BUY", quantity=D(7 + n % 5))] if n % 3 else [OrderRequest(INS, "SELL", quantity=D(9))]
        for n in range(1, 60)
    }  # fmt: skip
    result, _ = simulate(plan, make_bars(70, price="250"), flat_cost(), cash="1000000")
    reference = {f.at: f.reference_price for f in result.fills if f.side == "BUY"}
    trades = round_trips(result, fold=None, sample="IN")
    assert len(trades) > 20
    money = sum((t.net_return * t.quantity * reference[t.entry_time] for t in trades), Decimal(0))
    assert abs(money - result.net_pnl) < D("0.01")
    assert sum((t.quantity for t in trades), Decimal(0)) == sum(
        (f.quantity for f in result.fills if f.side == "BUY"), Decimal(0)
    )


def test_ratios_worked_out_by_hand() -> None:
    days = [D("0.02"), D("-0.01")] * 10
    # Mean 0.005. Ten losing days of 1%: downside sqrt(10 * 0.0001 / 20). Times sqrt(252).
    assert metrics._sortino(days, 252) == D("11.2250")
    assert metrics._sortino(days[:18], 252) is None  # too few days
    assert metrics._sortino([D("0.01")] * 30, 252) is None  # no losing day: no figure
    assert metrics._volatility_pct([D("0.01")] * 30, 252) == 0
    assert metrics._volatility_pct(days, 252) == D(
        "24.4304"
    )  # sqrt(20 * 0.015^2 / 19) * sqrt(252) * 100
    assert metrics._profit_factor([D(30), D(-10), D(20), D(-15)]) == D("2.0000")
    assert metrics._profit_factor([D(30), D(20)]) is None
    assert metrics._profit_factor([]) is None


def test_capacity_follows_the_largest_share_of_a_bar_that_was_taken() -> None:
    """Fifty units of a bar of 1,000 is 5%. With a limit of 10%, orders could double."""
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100", volume="1000"), bar(2, "100", "101", "99", "100")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(50))]}, bars)
    segment = Segment(T0, T0 + timedelta(days=3), D(100_000), [result])
    assert metrics._capacity(segment, D(10)) == (D("5.0000"), D(200_000))
    idle = Segment(T0, T0 + timedelta(days=3), D(100_000), [RunResult(D(100_000), D(100_000))])
    assert metrics._capacity(idle, D(10)) == (None, None)
    # 5,000 bought and 5,000 sold against an average equity of 100,000.
    assert metrics._turnover(segment) == D("0.1000")


def test_a_run_reports_the_new_figures_next_to_the_old_ones() -> None:
    outcome = execute(inputs(make_bars(900), mode="SINGLE"))
    m = outcome.in_sample
    assert m.sortino is not None and m.volatility_pct is not None and m.volatility_pct > 0
    assert m.benchmark_excess_pct == m.return_pct - m.benchmark_return_pct  # type: ignore[operator]
    assert m.cost_burden_pct == (m.total_costs.amount / D(10_000)).quantize(D("0.0001"))
    assert m.turnover is not None and m.turnover > 0
    assert m.peak_participation_pct is not None and 0 < m.peak_participation_pct <= 10
    assert m.capacity_estimate is not None and m.capacity_estimate.amount >= D(1_000_000)
    losses = [t for t in outcome.trades if t.net_return < 0]
    assert (m.profit_factor is None) == (not losses)
    assert outcome.trades and {t.sample for t in outcome.trades} == {"IN"}
    assert all(t.net_return <= t.gross_return for t in outcome.trades)


def test_walk_forward_trades_are_out_of_sample_and_carry_their_fold() -> None:
    outcome = execute(inputs(make_bars(900)))
    assert outcome.trades and {t.sample for t in outcome.trades} == {"OUT"}
    windows = {fold.fold: (fold.test_from, fold.test_to) for fold in outcome.folds}
    for trade in outcome.trades:
        start, end = windows[trade.fold]  # type: ignore[index]
        assert start <= trade.entry_time <= trade.exit_time <= end
    assert outcome.result_hash("f" * 64) == execute(inputs(make_bars(900))).result_hash("f" * 64)


@pytest.mark.req("V3-13.06")
def test_the_trade_list_is_served_labelled_and_only_to_its_tenant(world: World) -> None:
    version_id = world.ready()
    done = world.backtest(version_id)
    path = f"/v1/backtests/{done['backtest_id']}/trades"
    answer = world.client.get(path, headers=world.headers(key=None))
    assert answer.status_code == 200 and answer.headers["X-Aadhi-Simulated"] == "true"
    body = answer.json()
    assert body["simulated"] is True and body["strategy_version_id"] == version_id
    assert body["currency"] == "INR" and body["interval"] == "1d"
    assert body["dataset_hash"] == done["dataset_hash"]
    assert body["gate_version"] == done["assessment"]["gate_version"]
    assert body["verdict"] == done["assessment"]["verdict"]
    assert body["trades"] and body["trades_truncated"] is False
    assert all(isinstance(t["net_return"], str) and t["sample"] == "IN" for t in body["trades"])
    outsider = {"Authorization": f"Bearer {world.token(tenant=world.other_tenant)}"}
    assert world.client.get(path, headers=outsider).status_code == 404
    assert world.client.get(path).status_code == 401


def test_evidence_comes_only_from_a_walk_forward_run_that_passed_the_gate(world: World) -> None:
    """A single run, or a walk-forward run the gate turned down, is not evidence."""
    service = world.client.app.state.backtests  # type: ignore[attr-defined]
    version_id = world.ready()
    single = world.backtest(version_id)
    walked = world.backtest(version_id, mode="WALK_FORWARD", walk_forward_folds=4)
    assert walked["status"] == "SUCCEEDED" and walked["out_of_sample"] is not None
    assert walked["assessment"]["verdict"] != "PASSES_RESEARCH_GATE"
    assert asyncio.run(service.trade_evidence(world.tenant, version_id)) is None

    def verdict(backtest_id: str, value: V) -> None:
        stored = world.store._backtests[(world.tenant, backtest_id)]
        assert stored.assessment is not None
        stored.assessment.verdict = value

    verdict(single["backtest_id"], V.PASSES_RESEARCH_GATE)  # even so: no out-of-sample part
    assert asyncio.run(service.trade_evidence(world.tenant, version_id)) is None
    verdict(walked["backtest_id"], V.PASSES_RESEARCH_GATE)
    found = asyncio.run(service.trade_evidence(world.tenant, version_id))
    assert found is not None and found.backtest_id == walked["backtest_id"]
    assert found.trades and {t.sample for t in found.trades} == {"OUT"}
    assert asyncio.run(service.trade_evidence(world.other_tenant, version_id)) is None


@pytest.mark.parametrize(("days", "seed"), [(20, 0), (63, 7), (365, 0)])
def test_the_range_of_likely_results_is_blocks_of_days_drawn_one_after_another(days: int, seed: int) -> None:  # fmt: skip
    """The figures are made from products of whole blocks. They are those of the plain way:
    draw a day, run on for five days, until the period is full."""
    returns = [D((n * 7919) % 101 - 49) / 2000 for n in range(days)]
    totals, counter = [], 0
    for _ in range(400):
        total, taken = D(1), 0
        while taken < days:
            draw = int.from_bytes(hashlib.sha256(f"{seed}:{counter}".encode()).digest()[:8], "big")
            counter += 1
            for offset in range(min(5, days - taken)):
                total *= 1 + returns[(draw % days + offset) % days]
            taken += 5
        totals.append(total)
    totals.sort()
    plain = tuple(((totals[at] - 1) * 100).quantize(D("0.0001")) for at in (20, 380))
    assert _return_range(returns, seed) == plain
