"""The simulation: fills, costs and the accounting that must always hold."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_research.backtest.costs import COST_MODELS, CostModel, get_cost_model
from aadhi_research.backtest.engine import RunResult, run
from aadhi_research.strategy import indicators
from aadhi_research.strategy.builtin import BuyAndHold, build_strategy
from aadhi_research.strategy.sdk import Bar, Context, Decision, Fill, OrderRequest
from aadhi_research.strategy.spec import IndicatorSpec, parse_spec
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import FREE, T0, TREND_SPEC, D, flat_cost, make_bars, rules_for

INS = "ins_" + "0" * 26
OTHER = "ins_" + "0" * 25 + "1"
pytestmark = [pytest.mark.req("V3-13.06", "V3-08.04"), pytest.mark.at("AT-04")]


def bar(day: int, open_: str, high: str, low: str, close: str, volume: str = "100000") -> Bar:
    return Bar(T0 + timedelta(days=day), D(open_), D(high), D(low), D(close), D(volume))


class Script:
    """A strategy that issues fixed orders at fixed steps."""

    indicators: Mapping[str, IndicatorSpec] = {}

    def __init__(self, plan: Mapping[int, Sequence[OrderRequest]]) -> None:
        self.plan = plan
        self.fills: list[Fill] = []
        self.seen: list[Context] = []

    def on_fill(self, fill: Fill) -> None:
        self.fills.append(fill)

    def on_bar(self, context: Context) -> Decision:
        self.seen.append(context)
        return Decision(self.plan.get(context.step, ()))


def simulate(plan: Mapping[int, Sequence[OrderRequest]], bars: list[Bar], cost: CostModel = FREE, cash: str = "100000", **rule: Any) -> tuple[RunResult, Script]:  # fmt: skip
    script = Script(plan)
    result = run(script, {INS: bars}, {INS: rules_for(INS, **rule)}, cost, initial_cash=D(cash), currency="INR")  # fmt: skip
    return result, script


def test_a_market_order_fills_at_the_next_open_never_at_the_bar_that_triggered_it() -> None:
    """Decided at the close of bar 0, filled at the open of bar 1."""
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "104", "106", "103", "105"), bar(2, "105", "106", "104", "105")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(10))]}, bars)
    buy = result.fills[0]
    assert (buy.at, buy.price, buy.quantity) == (bars[1].start, D("104"), D(10))


def test_spread_slippage_and_fees_all_work_against_the_order() -> None:
    """Buy 100 at a reference of 200 with 0.05% + 0.05% drag and a 0.1% fee, done by hand."""
    bars = [bar(0, "200", "201", "199", "200"), bar(1, "200", "201", "199", "200"), bar(2, "200", "201", "199", "200")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(100))]}, bars, flat_cost())
    buy, sell = result.fills
    assert buy.price == D("200.20")  # 200 * 1.001, already on the tick
    assert sell.price == D("199.80")  # closing sale at the last close, moved down
    assert result.costs == {
        "BROKERAGE": D("20.02") + D("19.98"),  # 0.1% of 20,020 and of 19,980
        "SPREAD": D("10") + D("10"),  # 0.05% of 200 * 100, each way
        "SLIPPAGE": D("10") + D("10"),
    }
    assert result.net_pnl == D("-80.00")
    assert result.gross_pnl == 0  # the price never moved: every rupee lost is a cost


def test_a_buy_is_cut_to_the_cash_available_after_costs_and_to_whole_lots() -> None:
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100"), bar(2, "100", "100", "100", "100")]  # fmt: skip
    result, script = simulate({0: [OrderRequest(INS, "BUY", quote_amount=D("999999"))]}, bars, flat_cost(), cash="10000", lot_size=D(5))  # fmt: skip
    buy = result.fills[0]
    assert buy.quantity % 5 == 0
    assert buy.quantity * buy.price * D("1.001") <= D(10000) < (buy.quantity + 5) * buy.price * D("1.001")  # fmt: skip
    assert all(context.cash >= 0 for context in script.seen)


def test_an_order_takes_only_a_share_of_the_bar_volume() -> None:
    """Ten per cent of 1,000 traded is all one order can have; the rest is not filled."""
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100", volume="1000"), bar(2, "100", "101", "99", "100")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(500))]}, bars)
    assert (result.fills[0].quantity, result.fills[0].partial) == (D(100), True)
    silent = [bar(0, "100", "101", "99", "100"), bar(1, "100", "100", "100", "100", volume="0"), bar(2, "100", "101", "99", "100")]  # fmt: skip
    assert simulate({0: [OrderRequest(INS, "BUY", quantity=D(5))]}, silent)[0].fills == []


def test_a_stop_fills_at_the_worse_of_its_price_and_the_open() -> None:
    """A gap through the stop fills at the open, not at the stop."""
    stop = OrderRequest(INS, "SELL", "STOP", sell_all=True, price=D("95"), tag="stop")
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100"), bar(2, "90", "91", "88", "89"), bar(3, "89", "90", "88", "89")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(10))], 1: [stop]}, bars)
    assert [(f.side, f.price) for f in result.fills] == [("BUY", D("100")), ("SELL", D("90"))]
    inside = [*bars[:2], bar(2, "99", "99", "94", "96"), bars[3]]
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(10))], 1: [stop]}, inside)
    assert result.fills[1].price == D("95")


def test_a_limit_fills_only_when_the_market_trades_through_it() -> None:
    """Touching the price is not enough."""
    limit = OrderRequest(INS, "BUY", "LIMIT", quantity=D(10), price=D("95"), tag="bid")
    touch = [bar(0, "100", "101", "99", "100"), bar(1, "99", "100", "95", "98"), bar(2, "98", "99", "97", "98")]  # fmt: skip
    assert simulate({0: [limit]}, touch)[0].fills == []
    through = [touch[0], bar(1, "99", "100", "94.95", "98"), touch[2]]
    result, _ = simulate({0: [limit]}, through, flat_cost())
    first = result.fills[0]
    assert first.price == D("95") == first.reference_price
    assert first.costs == D("0.95")  # the 0.1% fee and nothing for spread or slippage


def test_an_order_below_the_instrument_minimum_is_not_sent() -> None:
    bars = [bar(0, "100", "101", "99", "100"), bar(1, "100", "101", "99", "100"), bar(2, "100", "101", "99", "100")]  # fmt: skip
    result, _ = simulate({0: [OrderRequest(INS, "BUY", quantity=D(1))]}, bars, min_notional=D(500))
    assert result.fills == []


def test_bars_before_the_start_are_history_and_bars_after_the_end_are_never_read() -> None:
    bars = make_bars(120)
    strategy = build_strategy(parse_spec({"kind": "TREND_FOLLOWING", **TREND_SPEC}), [INS])
    result = run(strategy, {INS: bars}, {INS: rules_for(INS)}, FREE, initial_cash=D(100000),
                 currency="INR", trade_from=bars[60].start, end=bars[100].start)  # fmt: skip
    assert result.equity[0][0] == bars[60].start and result.equity[-1][0] == bars[99].start
    assert all(bars[60].start <= fill.at < bars[100].start for fill in result.fills)


@pytest.mark.req("V3-25.02")
def test_the_published_charge_lists_give_the_published_charges() -> None:
    """A 100,000 rupee delivery buy and sale, and a crypto sale, component by component."""
    equity = get_cost_model("in-equity-delivery-v1")
    assert equity is not None
    assert equity.explicit("BUY", D(100000), "INR") == {
        "TAXES": D("100.00") + D("0.58"),  # STT 0.1%, GST 18% of (3.07 + 0.10)
        "EXCHANGE_FEES": D("3.07"),
        "REGULATORY_FEES": D("0.10"),
        "STAMP_DUTY": D("15.00"),
    }
    sale = equity.explicit("SELL", D(100000), "INR")
    assert sale["BROKERAGE"] == D("13.00") and "STAMP_DUTY" not in sale
    assert sale["TAXES"] == D("100.00") + D("2.92")  # GST now also on the depository charge
    crypto = get_cost_model("in-crypto-spot-v1")
    assert crypto is not None
    assert crypto.explicit("SELL", D(20000), "INR") == {"BROKERAGE": D("100.00"), "TAXES": D("200.00") + D("18.00")}  # fmt: skip
    assert crypto.explicit("BUY", D(20000), "INR") == {"BROKERAGE": D("100.00"), "TAXES": D("18.00")}  # fmt: skip


@pytest.mark.at("AT-04")
def test_every_cost_model_documents_itself_and_doubling_costs_doubles_them() -> None:
    for model in COST_MODELS.values():
        described = model.to_contract()
        assert described.assumptions and {c.bucket.value for c in described.components} >= {"SPREAD", "SLIPPAGE"}  # fmt: skip
        assert described.model_hash == model.to_contract().model_hash
        assert described.model_hash != model.scaled(D(2)).to_contract().model_hash
    model = flat_cost()
    assert model.scaled(D(2)).explicit("BUY", D(1000), "INR") == {"BROKERAGE": D("2.00")}


series = st.integers(1, 5000).flatmap(
    lambda seed: st.builds(
        make_bars, st.integers(40, 160), seed=st.just(seed), drift=st.integers(-60, 60),
        volume=st.sampled_from(["300", "5000", "500000"]),
    )
)  # fmt: skip


@given(bars=series, cash=st.integers(5_000, 5_000_000), model=st.sampled_from(sorted(COST_MODELS)))
@settings(max_examples=40, deadline=None)
@pytest.mark.req("V3-13.06", "V3-25.02")
def test_the_books_always_balance(bars: list[Bar], cash: int, model: str) -> None:
    """For any price path: cash never goes negative, nothing is sold that is not held,
    net result equals gross result minus costs, and costs are never negative."""
    spec = parse_spec({"kind": "TREND_FOLLOWING", **TREND_SPEC, "risk": {"stop_loss_pct": "3", "take_profit_pct": "4"}})  # fmt: skip
    cost = COST_MODELS[model]
    result = run(build_strategy(spec, [INS]), {INS: bars}, {INS: rules_for(INS)}, cost, initial_cash=D(cash), currency="INR")  # fmt: skip
    running = D(cash)
    held = D(0)
    fees = D(0)
    for fill in result.fills:
        explicit = sum(cost.explicit(fill.side, fill.quantity * fill.price, "INR").values(), D(0))
        fees += explicit
        if fill.side == "BUY":
            running -= fill.quantity * fill.price + explicit
            held += fill.quantity
            assert fill.price >= fill.reference_price
        else:
            running += fill.quantity * fill.price - explicit
            held -= fill.quantity
            assert fill.price <= fill.reference_price
        assert running >= 0 and held >= 0
        assert fill.quantity % 1 == 0 and fill.price % D("0.05") == 0
    assert held == 0 and running == result.final_equity
    assert all(amount >= 0 for amount in result.costs.values())
    assert result.net_pnl == result.gross_pnl - result.total_costs
    assert sum((v for k, v in result.costs.items() if k not in ("SPREAD", "SLIPPAGE")), D(0)) == fees  # fmt: skip


@given(bars=series, split=st.integers(20, 39), bump=st.integers(1, 400))
@settings(max_examples=40, deadline=None)
@pytest.mark.req("V3-08.05")
def test_changing_the_future_never_changes_a_past_decision(bars: list[Bar], split: int, bump: int) -> None:  # fmt: skip
    """Look-ahead check: rewrite every bar after a point; all decisions and fills up to that
    point, and every indicator value, stay exactly the same."""
    changed = bars[:split] + [
        Bar(b.start, b.open * bump, b.high * bump, b.low * bump, b.close * bump, b.volume + bump)
        for b in bars[split:]
    ]
    spec = parse_spec({"kind": "TREND_FOLLOWING", **TREND_SPEC, "risk": {"trailing_stop_pct": "5"}})  # fmt: skip
    cut = bars[split].start

    def past(history: list[Bar]) -> tuple[Any, Any, Any]:
        result = run(build_strategy(spec, [INS]), {INS: history}, {INS: rules_for(INS)}, flat_cost(), initial_cash=D(1_000_000), currency="INR")  # fmt: skip
        return (
            [d for d in result.decisions if d[0] < cut],
            [f for f in result.fills if f.at < cut],
            [p for p in result.equity if p[0] < cut],
        )

    assert past(bars) == past(changed)
    for kind in ("SMA", "EMA", "RSI", "ROC", "HIGHEST", "LOWEST", "ATR", "BOLLINGER_UPPER", "BOLLINGER_LOWER"):  # fmt: skip

        def values(history: list[Bar], kind: str = kind) -> list[Decimal | None]:
            columns = {n: [getattr(b, n) for b in history] for n in ("high", "low", "close")}
            return indicators.compute(kind, 7, source=columns["close"], **columns)[:split]

        assert values(bars) == values(changed), kind


def test_indicators_match_values_worked_out_by_hand() -> None:
    closes = [D(n) for n in (10, 11, 12, 13, 14, 13, 12)]
    assert indicators.sma(closes, 3) == [None, None, D(11), D(12), D(13), D("13.3333333333"), D(13)]
    assert indicators.ema(closes, 3)[2:5] == [D(11), D(12), D(13)]
    assert indicators.roc(closes, 2)[2] == D(20)
    assert indicators.highest(closes, 3)[-1] == D(14) and indicators.lowest(closes, 3)[-1] == D(12)
    assert indicators.rsi(closes, 4)[4] == D(100)  # four rises in a row
    assert indicators.rsi(closes, 4)[5] == D(75)  # average gain 0.75, average loss 0.25
    assert indicators.bollinger([D(2), D(4), D(4), D(4), D(5), D(5), D(7), D(9)], 8, D(2), 1)[-1] == D(9)  # fmt: skip


def test_buy_and_hold_buys_once_and_ends_in_cash() -> None:
    bars = make_bars(60, drift=40)
    result = run(BuyAndHold([INS, OTHER]), {INS: bars, OTHER: make_bars(60, seed=7)},
                 {INS: rules_for(INS), OTHER: rules_for(OTHER)}, flat_cost(), initial_cash=D(1_000_000), currency="INR")  # fmt: skip
    assert [f.side for f in result.fills] == ["BUY", "BUY", "SELL", "SELL"]
    assert result.bars == 60 and result.bars_exposed == 59
