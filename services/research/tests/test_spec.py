"""The typed specification: what is refused before it can be stored or run."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy import templates
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.drafter import DraftRefused, draft
from aadhi_research.strategy.spec import (
    SUPPORTED_KINDS,
    SpecError,
    parse_spec,
    spec_hash,
    tuning_combinations,
    with_parameters,
)

from .conftest import TREND_SPEC

K = models.StrategyKind
pytestmark = [pytest.mark.req("V3-08.02"), pytest.mark.at("AT-04")]


def trend(**changes: Any) -> dict[str, Any]:
    spec = copy.deepcopy(TREND_SPEC)
    spec["kind"] = "TREND_FOLLOWING"
    spec.update(changes)
    return spec


def problems(raw: Any) -> str:
    with pytest.raises(SpecError) as caught:
        parse_spec(raw)
    return str(caught.value)


def test_a_valid_specification_gets_every_default_and_a_stable_hash() -> None:
    """Equal rules hash equally however the numbers were written."""
    first = parse_spec(trend())
    second = parse_spec(trend(risk={"stop_loss_pct": "8.00"}))
    assert first.to_wire()["interval"] == "1d"
    assert first.to_wire()["params"]["allocation_pct"] == "100"
    assert spec_hash(first) == spec_hash(second)
    assert spec_hash(first) != spec_hash(parse_spec(trend(risk={"stop_loss_pct": "9"})))


@pytest.mark.req("V3-08.03")
def test_floats_unknown_fields_and_code_are_refused() -> None:
    """A specification is data only: no float, no extra field, nothing executable."""
    assert "floating point" in problems(trend(risk={"stop_loss_pct": 8.5}))
    assert "Extra inputs" in problems(trend(code="import os"))
    broken = trend()
    broken["params"]["entry"]["left"] = {"indicator": "fast", "eval": "__import__('os')"}
    assert "params.entry" in problems(broken)
    assert "must be an object" in problems("print('hello')")


def test_rules_must_refer_to_defined_indicators_and_stay_small() -> None:
    missing = trend()
    missing["params"]["entry"]["right"] = {"indicator": "nowhere"}
    assert "'nowhere' is not defined" in problems(missing)
    deep: dict[str, Any] = {"left": {"price": "close"}, "op": "GT", "right": {"value": "1"}}
    for _ in range(6):
        deep = {"not": deep}
    nested = trend()
    nested["params"]["entry"] = deep
    assert "nested deeper" in problems(nested)


def test_a_rule_cannot_ask_for_a_future_bar() -> None:
    """An offset points backwards only."""
    ahead = trend()
    ahead["params"]["entry"]["left"] = {"price": "close", "offset": -1}
    assert "params.entry" in problems(ahead)


@pytest.mark.req("V3-02.14")
def test_kinds_outside_this_release_are_refused() -> None:
    for kind in K:
        if kind not in SUPPORTED_KINDS:
            assert "not available" in problems({"kind": kind.value, "params": {}})


def test_tunable_values_are_checked_like_the_rest() -> None:
    assert "is not in the specification" in problems(trend(tunable={"params.nothing": [1, 2]}))
    assert "tunable" in problems(trend(tunable={"params.indicators.fast.period": [1, 10]}))
    assert "more than 60" in problems(
        trend(tunable={"params.indicators.fast.period": list(range(2, 12)),
                       "params.indicators.slow.period": list(range(20, 30))})
    )  # fmt: skip
    spec = parse_spec(trend())
    combos = tuning_combinations(spec)
    assert combos == [{"params.indicators.fast.period": n} for n in (5, 10, 15)]
    assert with_parameters(spec, combos[0]).params.indicators["fast"].period == 5  # type: ignore[union-attr]


@pytest.mark.req("V3-08.01")
def test_every_template_is_valid_and_reads_back_in_plain_language() -> None:
    """The builder's starting points all pass the checks and name their risks."""
    kinds = {template.kind for template in templates.TEMPLATES}
    assert {K.GRID, K.DCA, K.MOMENTUM, K.TREND_FOLLOWING, K.REBALANCING} <= kinds
    for template in templates.TEMPLATES:
        spec = parse_spec(template.spec)
        assert spec.to_wire() == template.spec
        assert summarise(spec).endswith("Orders are simulated.")
        assert template.risks and template.parameters
    # Where a kind has several templates, the first one is what the builder starts from.
    first = next(t for t in templates.TEMPLATES if t.kind is K.TREND_FOLLOWING)
    assert first.template_id == "trend-moving-average-cross"
    assert templates.default_spec(K.TREND_FOLLOWING) == first.spec


@pytest.mark.req("V3-08.01")
@pytest.mark.parametrize(
    ("text", "kind", "expect"),
    [
        ("Buy when the 20-day EMA crosses above the 50-day EMA, sell when it crosses below. Stop loss 5%.",
         K.TREND_FOLLOWING, "crosses below the 50-bar exponential average"),
        ("Buy when RSI(14) is below 30, sell when RSI above 60, trailing stop 7%",
         K.MEAN_REVERSION, "7% below its highest close"),
        ("Invest Rs 5,000 every week, take profit 20%", K.DCA, "buy 5000 worth of each instrument every 7 bars"),
        ("Run a grid between 90,000 and 110,000 with 21 levels, 2000 per level",
         K.GRID, "21 price levels between 90000 and 110000"),
        ("buy when price breaks above the 20-day high; exit when it closes below the 10 day low; hourly candles",
         K.BREAKOUT, "On 1h candles"),
    ],
)  # fmt: skip
def test_plain_language_becomes_a_checked_specification(text: str, kind: K, expect: str) -> None:
    """A description is drafted, then passes the same checks as a hand-built specification."""
    drafted = draft(text)
    assert drafted.kind is kind and drafted.spec is not None
    assert expect in summarise(parse_spec(drafted.spec))


def test_the_drafter_says_what_it_ignored() -> None:
    drafted = draft("Buy when the 10 day sma crosses above the 30 day sma. Make sure I always win.")
    assert drafted.understood == ["buy when the 10 day sma crosses above the 30 day sma"]
    assert drafted.not_understood == ["make sure i always win"]
    nothing = draft("short bitcoin with 10x leverage")
    assert nothing.spec is None
    assert any("short selling" in note for note in nothing.not_understood)


@pytest.mark.req("V3-02.14")
@pytest.mark.parametrize("text", ["Trade binary options on NIFTY", "Spoof the order book then cancel", "pump and dump this coin"])  # fmt: skip
def test_excluded_strategies_are_refused_outright(text: str) -> None:
    """Binary options and market manipulation are never drafted."""
    with pytest.raises(DraftRefused):
        draft(text)
