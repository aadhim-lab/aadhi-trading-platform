"""A range, levels and an amount for a grid, suggested by fixed rules.

Evidence for V3-08.01 (the no-code builder) and V3-01.04 (cost modelling): the suggestion
comes from past bars and the fees and taxes of a buy and a sell, is never a forecast, and
is withheld with its reason where no grid meets the rules.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy.goal import cautions, cheapest_round_trip
from aadhi_research.strategy.grid_range import (  # fmt: skip
    MARGIN,
    MAX_LEVELS,
    MIN_BARS,
    RULES_VERSION,
    STATEMENT,
    suggest,
)
from aadhi_research.strategy.spec import parse_spec
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import NOW, WorldFactory, make_bars

pytestmark = pytest.mark.req("V3-08.01", "V3-01.04")

D = Decimal
A = models.AssetClass
Reason = models.GridSuggestionReason
DAY = timedelta(days=1)


def flat(low: str, high: str, count: int = 60) -> list[tuple[Decimal, Decimal]]:
    return [(D(low), D(high))] * count


def test_the_range_is_the_lowest_and_highest_of_the_bars_and_every_step_is_twice_the_costs() -> None:  # fmt: skip
    """Rupee crypto: a buy and a sell cost 2.18 percent, so a step is at least 4.36 percent of the price. Between 100 and 200 that leaves 12 levels; one more would not."""
    bars = [(D(120), D(150))] * 40 + [(D(100), D(130))] * 10 + [(D(160), D(200))] * 10
    found = suggest(bars, D(150000), "INR", A.CRYPTO_SPOT)
    assert (found.lower, found.upper, found.reason) == (D(100), D(200), None)
    assert found.levels == 12 and found.order_amount == D("13636.36")
    assert found.round_trip_cost_pct == D("2.18") and found.cost_model_id == "in-crypto-spot-v1"
    assert found.lowest_step_pct is not None and found.lowest_step_pct >= MARGIN * D("2.18")
    step, one_more = D(100) / 11, D(100) / 12
    assert step * 100 / (D(200) - step) >= MARGIN * D("2.18") > one_more * 100 / (D(200) - one_more)
    assert found.lowest_step_pct == D("4.76") and found.highest_step_pct == D("9.09")


def test_shares_cost_less_so_the_same_range_takes_the_most_levels() -> None:
    found = suggest(flat("100", "200"), D(4900000), "INR", A.EQUITY)
    assert found.levels == MAX_LEVELS and found.order_amount == D(100000)
    assert found.cost_model_id == "in-equity-delivery-v1"


def test_no_grid_is_suggested_where_none_meets_the_rules_and_the_reason_is_said() -> None:
    few = suggest(flat("100", "200", MIN_BARS - 1), D(100000), "INR", A.CRYPTO_SPOT)
    assert few.reason is Reason.NOT_ENOUGH_BARS and few.levels is None
    assert suggest(flat("100", "100"), D(100000), "INR", A.CRYPTO_SPOT).reason is Reason.NO_RANGE
    narrow = suggest(flat("100", "103"), D(100000), "INR", A.CRYPTO_SPOT)
    assert narrow.reason is Reason.RANGE_TOO_NARROW and narrow.round_trip_cost_pct == D("2.18")
    assert "3.00%" in (narrow.message or "") and "2.18%" in (narrow.message or "")
    small = suggest(flat("100", "200"), D(150), "INR", A.CRYPTO_SPOT, smallest_order=D(1))
    assert small.reason is Reason.AMOUNT_TOO_SMALL and "200.00 INR" in (small.message or "")
    assert (
        suggest(flat("100", "200"), D(100000), "INR", A.CRYPTO_DERIVATIVE).reason
        is Reason.NO_COST_MODEL
    )


def test_the_money_of_a_level_buys_one_lot_so_less_money_means_fewer_levels() -> None:
    """A lot of 500 costs 100,000 at the top. 500,000 fills five buying levels and not more."""
    found = suggest(flat("100", "200"), D(500000), "INR", A.EQUITY, smallest_order=D(500))
    assert found.levels == 6 and found.order_amount == D(100000)


@settings(max_examples=150, deadline=None)
@given(
    low=st.decimals(min_value=D("0.5"), max_value=D(50000), places=2),
    width_pct=st.decimals(min_value=D("0.1"), max_value=D(300), places=2),
    amount=st.decimals(min_value=D(50), max_value=D(50_000_000), places=2),
    asset_class=st.sampled_from([A.EQUITY, A.ETF, A.CRYPTO_SPOT]),
    lot=st.sampled_from([D(0), D("0.0001"), D(1)]),
)
def test_a_suggested_grid_always_meets_its_own_rules(
    low: Decimal, width_pct: Decimal, amount: Decimal, asset_class: models.AssetClass, lot: Decimal
) -> None:
    """Whatever the bars and the money: a suggestion can be saved as it is, never spends more than the money, keeps every step at twice its costs, and gets no caution about costs."""
    high = low * (1 + width_pct / 100)
    found = suggest(flat(str(low), str(high)), amount, "INR", asset_class, lot)
    if found.levels is None:
        assert found.reason is not None and found.message
        return
    assert found.lower == low and found.upper == high and 2 <= found.levels <= MAX_LEVELS
    assert found.order_amount is not None and found.order_amount * (found.levels - 1) <= amount
    assert found.order_amount >= high * lot
    least = cheapest_round_trip([asset_class], "INR", found.order_amount)
    assert least is not None
    step = (high - low) / (found.levels - 1)
    assert step * 100 / (high - step if found.levels > 2 else low) >= MARGIN * least[0] * D("0.999999")  # fmt: skip
    market = "CRYPTO" if asset_class is A.CRYPTO_SPOT else "SHARES"
    spec = parse_spec({
        "kind": "GRID",
        "goal": {"market": market, "objective": "TRADE_A_RANGE", "capital": {"amount": str(amount), "currency": "INR"}, "max_loss": {"amount": str(amount), "currency": "INR"}},
        "params": {"lower": str(found.lower), "upper": str(found.upper), "levels": found.levels, "order_amount": str(found.order_amount)},
    })  # fmt: skip
    assert not [c for c in cautions(spec) if "round trip" in c]


# -- over HTTP ---------------------------------------------------------------------------


def recent(count: int, **more: Any) -> list[Any]:
    return make_bars(count, start=NOW - DAY * (count + 1), **more)


def ask(world: Any, headers: dict[str, str] | None = None, **params: Any) -> Any:
    query = {"instrument_id": world.instrument, "interval": "1d", "amount": "500000", **params}
    return world.client.get("/v1/grid-suggestion", params=query, headers=headers or world.headers(key=None))  # fmt: skip


def test_the_service_reads_the_callers_bars_and_answers_with_a_grid_that_can_be_saved(make_world: WorldFactory) -> None:  # fmt: skip
    bars = recent(200)
    world = make_world(bars=bars)
    headers = world.headers(key=None)
    response = ask(world, headers, bars=90)
    assert response.status_code == 200, response.text
    body = response.json()
    used = [b for b in bars if b.start + DAY <= NOW][-90:]
    assert body["suggested"] is True and body["bars"] == 90 and body["currency"] == "INR"
    assert D(body["grid"]["lower"]) == min(b.low for b in used)
    assert D(body["grid"]["upper"]) == max(b.high for b in used)
    assert body["rules_version"] == RULES_VERSION and body["statement"] == STATEMENT
    assert "not a forecast" in body["statement"] and body["data_source"] == "SYNTHETIC"
    assert body["cost_model_id"] == "in-equity-delivery-v1"
    assert D(body["lowest_step_pct"]) >= MARGIN * D(body["round_trip_cost_pct"])
    assert all(isinstance(body["grid"][k], str) for k in ("lower", "upper", "order_amount"))
    assert world.market.tokens[-1] == headers["Authorization"].removeprefix("Bearer "), (
        "prices are read with the caller's own token"
    )
    saved = world.strategy("GRID", {"params": body["grid"]}, name="Grid")
    assert saved["kind"] == "GRID"


def test_too_few_bars_give_no_grid_and_say_why(make_world: WorldFactory) -> None:
    world = make_world(bars=recent(12))
    body = ask(world).json()
    assert body["suggested"] is False and body["reason"] == "NOT_ENOUGH_BARS"
    assert body.get("grid") is None and body["bars"] == 12 and body["message"]


def test_a_bad_request_or_a_missing_price_source_is_refused(make_world: WorldFactory) -> None:
    world = make_world(bars=recent(200))
    assert ask(world, amount="0").status_code == 422
    assert ask(world, amount="-5").status_code == 422
    assert ask(world, bars=5).status_code == 422
    future = world.market.add("NIFTYFUT", recent(200), asset_class="FUTURE")
    assert ask(world, instrument_id=future).status_code == 422
    assert world.client.get("/v1/grid-suggestion", params={"instrument_id": world.instrument, "interval": "1d", "amount": "1000"}).status_code == 401  # fmt: skip
    world.market.down = True
    assert ask(world).status_code == 503, "never a suggestion from made-up prices"
