"""The code a reviewer reads does what the platform runs. The text is executed here, in a test,
next to the built-in strategy; no service ever does."""

from __future__ import annotations

import ast
import itertools
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest.engine import RunResult, run
from aadhi_research.strategy import templates
from aadhi_research.strategy.as_code import as_code
from aadhi_research.strategy.builtin import build_strategy
from aadhi_research.strategy.sdk import Bar, Context, Decision, Fill
from aadhi_research.strategy.spec import SpecError, StrategySpec, parse_spec, spec_hash
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import T0, TREND_SPEC, D, World, flat_cost, rules_for

pytestmark = [pytest.mark.req("V3-08.02"), pytest.mark.at("AT-04")]

A, B = "ins_" + "0" * 26, "ins_" + "0" * 25 + "1"


class Recorded:
    """A strategy with everything it asked for written down."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.indicators = inner, inner.indicators
        self.asked: list[Any] = []

    def on_fill(self, fill: Fill) -> None:
        if hasattr(self.inner, "on_fill"):
            self.inner.on_fill(fill)

    def on_bar(self, context: Context) -> Decision:
        decision: Decision = self.inner.on_bar(context)
        resting = {order.tag for order in context.open_orders}
        # Cancelling an order that does not exist changes nothing.
        self.asked.append((list(decision.orders), [t for t in decision.cancel if t in resting]))
        return decision


def from_text(spec: StrategySpec, ids: list[str]) -> Any:
    names: dict[str, Any] = {}
    exec(compile(as_code(spec), "reading copy", "exec"), names)
    [written] = [v for v in names.values() if isinstance(v, type) and v.__module__ == "builtins"]
    return written(ids)


def both(spec: StrategySpec, closes: list[Any], ids: list[str], cash: str = "100000", **limits: Any) -> tuple[Recorded, RunResult]:  # fmt: skip
    bars = {}
    for at, name in enumerate(ids):
        series, last = [], D(closes[0][at])
        for day, row in enumerate(closes):
            close = D(row[at])
            low, high = min(last, close) - 1, max(last, close) + 1
            series.append(Bar(T0 + timedelta(days=day), last, high, low, close, D("100000")))
            last = close
        bars[name] = series
    runs = []
    for inner in (build_strategy(spec, ids), from_text(spec, ids)):
        strategy = Recorded(inner)
        result = run(strategy, bars, {i: rules_for(i, **limits) for i in ids}, flat_cost(), initial_cash=D(cash), currency="INR")  # fmt: skip
        runs.append((strategy, result))
    (built, first), (written, second) = runs
    assert written.indicators == built.indicators
    assert written.asked == built.asked
    assert (second.fills, second.net_pnl) == (first.fills, first.net_pnl)
    return built, first


percent = st.decimals("0.5", "60", places=2).map(str)
operand = st.one_of(
    st.fixed_dictionaries({"indicator": st.sampled_from(["a", "b"]), "offset": st.integers(0, 3)}),
    st.fixed_dictionaries({"price": st.sampled_from(["open", "high", "low", "close", "volume"]), "offset": st.integers(0, 3)}),
    st.fixed_dictionaries({"value": st.integers(20, 180).map(str)}),
)  # fmt: skip
comparison = st.fixed_dictionaries({
    "left": operand, "right": operand,
    "op": st.sampled_from(["GT", "GTE", "LT", "LTE", "CROSSES_ABOVE", "CROSSES_BELOW"]),
})  # fmt: skip
condition = st.recursive(
    comparison,
    lambda inner: st.one_of(
        st.fixed_dictionaries({"all": st.lists(inner, min_size=1, max_size=3)}),
        st.fixed_dictionaries({"any": st.lists(inner, min_size=1, max_size=3)}),
        st.fixed_dictionaries({"not": inner}),
    ),
    max_leaves=5,
)
period, source = st.integers(2, 6), st.sampled_from(["open", "high", "low", "close"])
indicator = st.one_of(
    st.fixed_dictionaries({
        "type": st.sampled_from(["SMA", "EMA", "RSI", "ROC", "HIGHEST", "LOWEST", "ATR"]),
        "period": period, "source": source,
    }),
    st.fixed_dictionaries({
        "type": st.sampled_from(["BOLLINGER_UPPER", "BOLLINGER_LOWER"]),
        "period": period, "source": source, "width": st.sampled_from(["1", "2.5"]),
    }),
)  # fmt: skip


def _fits(risk: dict[str, Any]) -> bool:
    """A stop that moves to the cost only after the take profit would never move."""
    take = Decimal(risk.get("take_profit_pct", "100000"))
    return Decimal(risk.get("breakeven_after_pct", "0")) < take and Decimal(risk.get("first_target", {}).get("rise_pct", "0")) < take  # fmt: skip


def _held_once(risk: dict[str, Any]) -> dict[str, Any]:
    """Only rule strategies take the stop that moves to the cost."""
    return {k: v for k, v in risk.items() if k not in ("breakeven_after_pct", "first_target")}


first_target = st.fixed_dictionaries({"rise_pct": percent, "sell_pct": st.sampled_from(["10", "33.3", "50", "90"])})  # fmt: skip
risk = st.fixed_dictionaries({}, optional={"stop_loss_pct": percent, "trailing_stop_pct": percent, "take_profit_pct": percent, "breakeven_after_pct": percent, "first_target": first_target}).filter(_fits)  # fmt: skip
rules = st.fixed_dictionaries(
    {
        "indicators": st.fixed_dictionaries({
            "a": indicator, "b": indicator,
            "v": st.fixed_dictionaries({"type": st.just("ATR"), "period": period}),
        }),
        "entry": condition,
    },
    optional={
        "exit": condition, "allocation_pct": percent,
        "sizing": st.fixed_dictionaries({"indicator": st.just("v"), "move_pct": st.sampled_from(["0.2", "1", "4"])}),
    },
)  # fmt: skip
grid = st.fixed_dictionaries({
    "lower": st.integers(40, 90).map(str), "upper": st.integers(100, 170).map(str),
    "levels": st.integers(2, 9), "order_amount": st.integers(500, 9000).map(str),
})  # fmt: skip
_dip = st.fixed_dictionaries({
    "average_bars": st.integers(2, 6), "below_pct": percent,
    "multiple": st.sampled_from(["1.5", "2", "3", "5"]),
})  # fmt: skip
dca = st.one_of(
    st.fixed_dictionaries(
        {"amount": st.integers(500, 30000).map(str), "every_bars": st.integers(1, 5)},
        optional={"max_buys": st.integers(1, 6), "take_profit_pct": percent},
    ),
    # A dip needs the number of buys, which caps the money.
    st.fixed_dictionaries(
        {"amount": st.integers(500, 30000).map(str), "every_bars": st.integers(1, 5), "max_buys": st.integers(1, 6), "dip": _dip},
        optional={"take_profit_pct": percent},
    ),
)  # fmt: skip
rebalance = st.fixed_dictionaries(
    {"weights": st.fixed_dictionaries({A: st.integers(1, 50).map(str), B: st.integers(1, 50).map(str)})},
    optional={"threshold_pct": percent, "every_bars": st.integers(1, 9)},
)  # fmt: skip
specs = st.one_of(
    st.fixed_dictionaries({"kind": st.just("CUSTOM_RULES"), "params": rules, "risk": risk}),
    st.fixed_dictionaries(
        {
            "kind": st.just("GRID"),
            "params": grid,
            "risk": risk.map(_held_once),
        }
    ),
    st.fixed_dictionaries({"kind": st.just("DCA"), "params": dca, "risk": risk.map(_held_once)}),
    st.fixed_dictionaries({"kind": st.just("REBALANCING"), "params": rebalance}),
)
walks = st.lists(st.tuples(st.integers(30, 180), st.integers(30, 180)), min_size=2, max_size=30)


@settings(max_examples=250, deadline=None)
@given(specs, walks)
def test_the_code_asks_for_the_same_orders_as_the_strategy_that_runs(raw: Any, closes: Any) -> None:
    """Any strategy, any prices: the text a reviewer reads and the built-in strategy ask for the same orders on every bar, and end with the same fills and result."""
    both(parse_spec(raw), closes, [A] if raw["kind"] == "GRID" else [A, B])


def test_every_kind_trades_in_the_comparison() -> None:
    """The comparison above would prove little if nothing was ever bought."""
    waves = [(100 + abs(n % 80 - 40) - 20 + n % 3,) * 2 for n in range(400)]
    kinds = set()
    for template in templates.list_templates().items:
        if template.kind.value == "ARBITRAGE":
            continue  # it decides on quotes, and a test on candles is refused (ADR 0094)
        raw = dict(template.spec)
        if template.kind.value == "REBALANCING":
            raw["params"] = {**raw["params"], "weights": {A: "50", B: "50"}}
        spec = parse_spec(raw, kind=template.kind)
        _, result = both(spec, waves, [A] if template.kind.value == "GRID" else [A, B])
        assert result.fills, template.kind
        kinds.add(template.kind.value)
    assert {"GRID", "DCA", "REBALANCING", "TREND_FOLLOWING"} <= kinds


def test_the_code_sells_a_part_at_the_first_target_exactly_as_the_built_in_strategy_does() -> None:
    """The first target needs a memory, so it is compared on a path that is sure to reach it: bought low, up past the target, down through the stop, and bought again."""
    spec = parse_spec({
        "kind": "MEAN_REVERSION",
        "params": {"entry": {"left": {"price": "close"}, "op": "LT", "right": {"value": "100"}}, "exit": {"left": {"price": "close"}, "op": "GT", "right": {"value": "150"}}},
        "risk": {"stop_loss_pct": "10", "first_target": {"rise_pct": "10", "sell_pct": "50"}},
    })  # fmt: skip
    rows = [
        (c, c) for c in (101, 99, 99, 112, 112, 80, 80, 95, 95, 112, 112, 155, 155, 90, 90, 120)
    ]
    _, result = both(spec, rows, [A, B])
    reasons = [f.reason for f in result.fills]
    assert reasons.count("first target") >= 4 and "stop loss" in reasons and "exit rule" in reasons
    assert 'tag=f"part:{instrument_id}"' in as_code(spec) and "self.parted = []" in as_code(spec)
    # Where the part or the rest would be too small an order, both sell no part and keep the stop.
    for cash, least in (("2000", "600"), ("2000", "400"), ("100000", "600")):
        _, small = both(spec, rows, [A, B], cash, min_notional=D(least))
        assert "stop loss" in [f.reason for f in small.fills]
    _, none = both(spec, rows, [A, B], "2000", min_notional=D("600"))
    assert "first target" not in [f.reason for f in none.fills]


@settings(max_examples=100, deadline=None)
@given(specs)
def test_the_text_imports_the_strategy_interface_and_nothing_else(raw: Any) -> None:
    """The code is on the restricted interface: no other module, no other built-in function, no way to a file, a network or a running program. It names the specification it was made from."""
    spec = parse_spec(raw)
    text = as_code(spec)
    assert spec_hash(spec) in text and max(map(len, text.splitlines())) < 140
    tree = ast.parse(text)
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"decimal", "aadhi_sdk.money"} | {
        f"aadhi_research.strategy.{m}" for m in ("indicators", "rules", "sdk", "spec")
    }
    assert not any(isinstance(n, ast.Import) for n in ast.walk(tree))
    given = set(itertools.chain.from_iterable(
        [a.name for a in n.names] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    ))  # fmt: skip
    own = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.ClassDef)}
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}  # fmt: skip
    assert called <= given | own | {"all", "any", "max", "abs", "len", "range", "enumerate", "sorted", "int"}  # fmt: skip


def test_a_preview_and_a_saved_version_show_their_code(world: World) -> None:
    """The builder shows the code before anything is saved, and a version shows the code of its own rules after the draft has moved on. Rules that do not pass the checks have no code."""
    seen = world.client.post("/v1/strategies/preview", headers=world.headers(key=None), json={"kind": "TREND_FOLLOWING", "spec": TREND_SPEC}).json()  # fmt: skip
    assert seen["code"] == as_code(parse_spec(TREND_SPEC, kind=models.StrategyKind.TREND_FOLLOWING))
    assert "params.indicators.fast.period: 5, 10, 15" in seen["code"], "what a test may change"
    broken = world.client.post("/v1/strategies/preview", headers=world.headers(key=None), json={"kind": "GRID", "spec": {"params": {}}}).json()  # fmt: skip
    assert not broken["valid"] and broken.get("code") is None
    strategy = world.strategy(name="NAME_IN_CODE", description="DESCRIPTION_IN_CODE")
    first = world.version(strategy["strategy_id"])
    world.version(strategy["strategy_id"], {**TREND_SPEC, "risk": {"stop_loss_pct": "3"}})
    saved = world.client.get(f"/v1/strategy-versions/{first['strategy_version_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert saved["code"] == seen["code"] and first["spec_hash"] in saved["code"]
    assert "IN_CODE" not in saved["code"], "nothing typed freely is put into the text"


@pytest.mark.parametrize(
    "raw",
    [
        {"kind": "CUSTOM_RULES", "params": {"indicators": {"fast\n": {"type": "SMA", "period": 5}}, "entry": {"left": {"indicator": "fast\n"}, "op": "GT", "right": {"value": "1"}}}},
        {"kind": "REBALANCING", "params": {"weights": {A + "\n": "50"}}},
        {**TREND_SPEC, "kind": "TREND_FOLLOWING", "tunable": {"params.indicators.fast.period": ["\n7", 9]}},
    ],
)  # fmt: skip
def test_no_line_break_gets_into_a_name_or_a_value(raw: Any) -> None:
    with pytest.raises(SpecError):
        parse_spec(raw)
