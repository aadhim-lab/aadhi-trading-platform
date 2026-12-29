"""Tests of strategies that trade futures or options on what their rules read (ADR 0079)."""

from __future__ import annotations

import dataclasses
import itertools
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest import confined
from aadhi_research.backtest.contracts import ContractMarket, candle_ends, run_contracts
from aadhi_research.backtest.costs import COST_MODELS
from aadhi_research.backtest.engine import RunResult
from aadhi_research.backtest.runner import BacktestError, Inputs, _Runner, execute, planned_work
from aadhi_research.strategy.builtin import RuleStrategy
from aadhi_research.strategy.contracts import FORCED, ROLL, SETTLEMENT, ContractStrategy, choose
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.sdk import Bar
from aadhi_research.strategy.spec import ContractUse, RulesParams, SpecError, parse_spec
from aadhi_sdk import contract_prices
from aadhi_sdk.fees import SIM_CONTRACTS
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

from .conftest import D, make_bars, rules_for

pytestmark = [pytest.mark.req("V3-02.04", "V3-08.03"), pytest.mark.at("AT-04")]

UNDER = "ins_" + "0" * 26
START = datetime(2025, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
VOL = D("0.2")
ALWAYS = {"left": {"price": "close"}, "op": "GT", "right": {"value": "0"}}
NEVER = {"left": {"price": "close"}, "op": "LT", "right": {"value": "0"}}


def spec(kind: str = "CALL", **more: Any) -> dict[str, Any]:
    made: dict[str, Any] = {
        "kind": "TREND_FOLLOWING",
        "params": {"entry": ALWAYS, "exit": NEVER},
        "contracts": {"kind": kind},
    }
    return made | more


def month_ends(count: int = 14) -> list[datetime]:
    return [START + DAY * (30 * n + 25) for n in range(count)]


def listed(centre: int = 300, months: int = 14, step: int = 5) -> tuple[models.Instrument, ...]:
    """One contract month every thirty days, each listed ninety days before its end."""
    made = []
    for end in month_ends(months):
        shared = {
            "venue": "SIM", "quote_currency": "INR", "tick_size": "0.05", "lot_size": "500",
            "min_quantity": "500", "contract_multiplier": "1", "expiry": end,
            "underlying_instrument_id": UNDER, "settlement_type": "CASH",
            "listed_at": end - DAY * 90, "calendar": "24x7", "status": "ACTIVE",
            "data_source": "SYNTHETIC",
        }  # fmt: skip
        made.append({**shared, "symbol": f"F{end:%y%m}", "asset_class": "FUTURE"})
        for strike, kind in itertools.product(range(centre - 40, centre + 41, step), ("CALL", "PUT")):  # fmt: skip
            made.append(
                {**shared, "symbol": f"O{end:%y%m}{strike}{kind[0]}", "asset_class": "OPTION",
                 "option_type": kind, "strike": str(strike), "exercise_style": "EUROPEAN"}
            )  # fmt: skip
    return tuple(
        models.Instrument.model_validate({"instrument_id": new_id("instrument"), **m}) for m in made
    )


LISTED = listed()


def flat(prices: list[str], volume: str = "5000000") -> list[Bar]:
    return [Bar(START + DAY * n, *[D(p)] * 4, D(volume)) for n, p in enumerate(prices)]


def inputs(said: dict[str, Any], bars: list[Bar], **changes: Any) -> Inputs:
    parsed = parse_spec(said)
    assert parsed.contracts is not None
    model = "sim-futures-v1" if parsed.contracts.kind == "FUTURE" else "sim-options-v1"
    market = ContractMarket(
        LISTED, VOL, candle_ends("24x7", DAY, bars), COST_MODELS["sim-conservative-v1"]
    )
    values: dict[str, Any] = {
        "spec": parsed, "rules": {UNDER: rules_for(UNDER, asset_class=models.AssetClass.ETF)},
        "bars": {UNDER: bars}, "currency": "INR", "initial_capital": D("1000000"),
        "cost": COST_MODELS[model], "mode": "SINGLE", "folds": None, "seed": 7,
        "start": bars[0].start, "end": bars[-1].start + DAY, "contracts": market,
    }  # fmt: skip
    return Inputs(**(values | changes))


def ran(asked: Inputs) -> RunResult:
    return _Runner(asked).strategy_run({}, asked.cost, cash=asked.initial_capital, trade_from=None, end=None)  # fmt: skip


def contract(instrument_id: str) -> models.Instrument:
    return next(c for c in LISTED if c.instrument_id == instrument_id)


def test_a_specification_without_contracts_keeps_its_hash_and_its_result() -> None:
    plain = {k: v for k, v in spec().items() if k != "contracts"}
    assert "contracts" not in parse_spec(plain).to_wire()
    assert parse_spec(spec()).to_wire()["contracts"] == {"kind": "CALL", "min_days": 10, "close_days": 3}  # fmt: skip


@pytest.mark.parametrize(
    "said",
    [
        {"kind": "GRID", "params": {"lower": "1", "upper": "2", "levels": 3, "order_amount": "5"}},
        {"kind": "DCA", "params": {"amount": "5", "every_bars": 1}},
        {"kind": "REBALANCING", "params": {"weights": {UNDER: "50"}}},
        {"params": {"indicators": {"m": {"type": "ATR", "period": 5}}, "entry": ALWAYS,
                    "sizing": {"indicator": "m", "move_pct": "1"}}},
        {"contracts": {"kind": "CALL", "min_days": 5, "close_days": 5}},
        {"contracts": {"kind": "SHORT_CALL"}},
    ],
)  # fmt: skip
def test_what_contracts_do_not_fit_is_refused(said: dict[str, Any]) -> None:
    with pytest.raises(SpecError):
        parse_spec(spec(**said))


def test_the_nearest_end_far_enough_away_and_the_nearest_strike_are_chosen() -> None:
    use = ContractUse(kind="CALL", min_days=10, close_days=3)
    ends = month_ends()
    found = choose(LISTED, use, D("302.50"), ends[0] - DAY * 10).contract
    assert found is not None and (found.expiry, found.strike) == (ends[0], D(300)), "a tie goes down"  # fmt: skip
    later = choose(LISTED, use, D("302.55"), ends[0] - DAY * 9).contract
    assert later is not None and (later.expiry, later.strike) == (ends[1], D(305))
    assert choose(tuple(reversed(LISTED)), use, D("302.50"), ends[0] - DAY * 10).contract == found
    outside = choose(LISTED, use, D("345"), ends[0] - DAY * 10)
    assert outside.contract is None and "left the strikes" in outside.reason
    early = choose(LISTED, use, D("300"), START - DAY * 400)
    assert early.contract is None, "a contract is not known before it is listed"


def test_a_position_moves_to_the_next_contract_and_is_never_in_two() -> None:
    run = ran(inputs(spec("FUTURE"), flat(["300"] * 100)))
    first, *rest = run.fills
    assert (first.side, first.tag) == ("BUY", "")
    assert [(f.side, f.tag) for f in rest[:-1]] == [("SELL", ROLL), ("BUY", ROLL)] * (len(rest) // 2)  # fmt: skip
    assert len(rest) >= 6 and rest[-1].reason == "end of test"
    for sale, purchase in itertools.pairwise(run.fills):
        if purchase.side == "BUY":
            assert purchase.at > sale.at, "bought only on a later candle than the sale"
            old, new = contract(sale.instrument_id), contract(purchase.instrument_id)
            assert old.expiry is not None and new.expiry is not None and old.expiry < new.expiry
    assert all(f.tag != SETTLEMENT for f in run.fills), "sold before the end"
    assert all(f.costs > 0 for f in run.fills), "moving on costs on both sides"


def test_moving_on_and_settling_do_not_count_as_trades() -> None:
    done = execute(inputs(spec("FUTURE"), flat(["300"] * 200)))
    assert len(done.fills) > 10
    assert done.in_sample.trades == 2, "one decision to buy, and the sale at the end of the test"
    assert "TOO_FEW_TRADES" in done.assessment.reasons


def test_the_exit_rule_wins_over_moving_on() -> None:
    leave = {"left": {"price": "close"}, "op": "LT", "right": {"value": "290"}}
    enter = {"left": {"price": "close"}, "op": "GTE", "right": {"value": "300"}}
    bars = flat(["300"] * 15 + ["280"] * 60)
    run = ran(inputs(spec("FUTURE", params={"entry": enter, "exit": leave}), bars))
    assert [f.reason.split(":")[0] for f in run.fills] == ["entry rule", "exit rule"]


def test_an_option_that_ends_worthless_loses_all_that_was_paid() -> None:
    """Nothing trades near the end, so the contract is still held when it ends."""
    bars = flat(["300"] * 5) + [dataclasses.replace(b, volume=D(0)) for b in flat(["270"] * 40)[5:]]
    run = ran(inputs(spec("CALL"), bars))
    bought, settled = run.fills[0], run.fills[1]
    assert (settled.tag, settled.price, settled.costs) == (SETTLEMENT, D(0), D(0))
    paid = bought.quantity * bought.price + (bought.costs - abs(bought.price - bought.reference_price) * bought.quantity)  # fmt: skip
    assert settled.realised == -paid
    assert run.net_pnl == -paid and run.final_equity >= 0


def test_a_contract_that_ends_with_a_value_is_settled_at_it_less_the_tax() -> None:
    bars = flat(["300"] * 5) + [dataclasses.replace(b, volume=D(0)) for b in flat(["320"] * 40)[5:]]
    for kind, worth, rate in (("CALL", D(20), "0.0015"), ("FUTURE", D(320), "0.0005")):
        run = ran(inputs(spec(kind), bars))
        settled = next(f for f in run.fills if f.tag == SETTLEMENT)
        assert settled.price == worth
        assert settled.costs == (settled.quantity * worth * D(rate)).quantize(D("0.01"))


def test_the_prices_of_a_test_are_the_ones_the_exchange_works_out() -> None:
    bars = make_bars(60, seed=5, start=START, price="300", volume="5000000")
    run = ran(inputs(spec("PUT"), bars))
    by_start = {b.start: b for b in bars}
    assert run.fills
    for fill in run.fills[:-1]:
        made = contract(fill.instrument_id)
        expected = contract_prices.price(made, by_start[fill.at].open, VOL, fill.at)
        assert fill.reference_price == expected
        assert fill.price > expected if fill.side == "BUY" else fill.price <= expected


def test_a_stop_counts_from_the_price_of_the_contract() -> None:
    falling = flat(["300"] * 3 + ["299"] * 3)
    run = ran(inputs(spec("CALL", risk={"stop_loss_pct": "5"}), falling))
    assert "stop loss" in [f.reason for f in run.fills], "a small fall of the underlying is a large one of the call"  # fmt: skip
    assert "stop loss" not in [f.reason for f in ran(inputs(spec("FUTURE", risk={"stop_loss_pct": "5"}), falling)).fills]  # fmt: skip


ONCE = {"left": {"price": "close"}, "op": "GTE", "right": {"value": "300"}}


def slowly_down(days: int) -> list[Bar]:
    """0.4% lower every day. Only the first price fits the entry rule."""
    return flat([str((D(300) * D("0.996") ** n).quantize(D("0.01"))) for n in range(days)])


@pytest.mark.parametrize("risk", [{"stop_loss_pct": "30"}, {"trailing_stop_pct": "30"}])
def test_moving_on_does_not_renew_a_stop(risk: dict[str, str]) -> None:
    """No single contract loses 30% before it is replaced, the position does."""
    rules = {"params": {"entry": ONCE, "exit": NEVER}, "risk": risk}
    run = ran(inputs(spec("FUTURE", **rules), slowly_down(200)))
    assert sum(f.tag == ROLL and f.side == "BUY" for f in run.fills) >= 2
    assert run.fills[-1].reason == "stop loss"
    first = run.fills[0]
    stake = first.quantity * first.price + first.costs
    lost = run.initial_cash - run.final_equity
    assert D("0.29") * stake < lost < D("0.33") * stake


def test_what_a_position_made_before_counts_towards_its_target() -> None:
    rising = flat([str((D(300) * D("1.002") ** n).quantize(D("0.01"))) for n in range(140)])
    first_only = {"left": {"price": "close"}, "op": "LTE", "right": {"value": "300"}}
    run = ran(inputs(spec("FUTURE", params={"entry": first_only, "exit": NEVER}, risk={"take_profit_pct": "15"}), rising))  # fmt: skip
    assert any(f.tag == ROLL for f in run.fills)
    assert run.fills[-1].reason == "take profit"
    first = run.fills[0]
    made = (run.final_equity - run.initial_cash) / (first.quantity * first.price + first.costs)
    assert D("0.14") < made < D("0.17")


def test_a_position_past_its_stop_is_not_moved_on() -> None:
    """The price falls in one gap just when the future is sold to move on: none is bought next."""
    sold_on = (month_ends()[0] - START).days - 3
    bars = flat(["300"] * sold_on + ["262"] * 30)
    run = ran(inputs(spec("FUTURE", params={"entry": ONCE, "exit": NEVER}, risk={"stop_loss_pct": "10"}), bars))  # fmt: skip
    assert [(f.side, f.tag) for f in run.fills] == [("BUY", ""), ("SELL", ROLL)]


def test_a_restarted_strategy_remembers_what_the_position_lost() -> None:
    asked = inputs(spec("FUTURE", params={"entry": ONCE, "exit": NEVER}, risk={"stop_loss_pct": "30"}), slowly_down(60))  # fmt: skip
    parsed = asked.spec
    assert asked.contracts is not None and isinstance(parsed.params, RulesParams)
    assert parsed.contracts is not None

    def fresh() -> ContractStrategy:
        assert asked.contracts is not None and isinstance(parsed.params, RulesParams)
        assert parsed.contracts is not None
        inner = RuleStrategy(parsed.params, parsed.risk, [UNDER])
        return ContractStrategy(inner, parsed.params, parsed.risk, parsed.contracts, UNDER, LISTED, asked.contracts.closes)  # fmt: skip

    strategy = fresh()
    run_contracts(strategy, UNDER, asked.bars[UNDER], asked.rules[UNDER], asked.contracts, asked.cost,
                  initial_cash=D("1000000"), currency="INR")  # fmt: skip
    saved = json.loads(json.dumps(strategy.snapshot()))
    assert Decimal(saved["chain"]["carried"]) < 0
    again = fresh()
    again.restore(saved)
    assert again.snapshot() == saved


def test_a_contract_that_ends_later_does_not_change_the_fingerprint() -> None:
    market = inputs(spec(), flat(["300"])).contracts
    assert market is not None
    gone = tuple(c.model_copy(update={"status": type(c.status)("DELISTED")}) for c in LISTED)
    assert dataclasses.replace(market, listed=gone).terms() == market.terms()
    dearer = tuple(c.model_copy(update={"lot_size": D(1000)}) for c in LISTED)
    assert dataclasses.replace(market, listed=dearer).terms() != market.terms()


def test_purchases_the_money_no_longer_paid_for_are_counted_in_the_result() -> None:
    asked = inputs(spec("CALL"), slowly_down(150), initial_capital=D("20000"))
    outcome = execute(asked)
    assert outcome.fills
    assert (outcome.in_sample.unpaid_purchases or 0) > 10
    plenty = execute(inputs(spec("FUTURE"), flat(["300"] * 60)))
    assert plenty.in_sample.unpaid_purchases is None


def test_contracts_count_as_more_work() -> None:
    plain = parse_spec({k: v for k, v in spec().items() if k != "contracts"})
    assert planned_work(parse_spec(spec()), "SINGLE", None, 100) == 8 * planned_work(plain, "SINGLE", None, 100)  # fmt: skip


@pytest.mark.parametrize(("mode", "folds"), [("SINGLE", None), ("WALK_FORWARD", 2)])
def test_money_that_does_not_pay_one_lot_is_said_and_no_empty_result_is_shown(mode: str, folds: int | None) -> None:  # fmt: skip
    asked = inputs(spec("FUTURE"), flat(["300"] * 80), initial_capital=D("149000"), mode=mode, folds=folds)  # fmt: skip
    with pytest.raises(BacktestError, match="One lot of the contract costs more"):
        execute(asked)


def test_a_result_is_the_same_in_the_sandbox() -> None:
    bars = make_bars(260, seed=3, start=START, price="300", volume="5000000")
    for kind in ("FUTURE", "CALL", "PUT"):
        asked = inputs(spec(kind), bars, mode="WALK_FORWARD", folds=2)
        here = execute(asked)
        assert here.fills
        assert confined.run_backtest(asked) == here


@given(
    seed=st.integers(min_value=0, max_value=10_000),
    kind=st.sampled_from(["FUTURE", "CALL", "PUT"]),
    swing=st.integers(min_value=0, max_value=3000),
)
def test_nothing_is_borrowed_and_no_more_is_lost_than_was_there(seed: int, kind: str, swing: int) -> None:  # fmt: skip
    bars = make_bars(70, seed=seed, start=START, price="300", volume="500000", swing=swing)
    asked = inputs(spec(kind), bars, initial_capital=D("400000"))
    run = ran(asked)
    held: dict[str, Decimal] = {}
    cash = asked.initial_capital
    for fill in run.fills:
        signed = fill.quantity if fill.side == "BUY" else -fill.quantity
        held[fill.instrument_id] = held.get(fill.instrument_id, D(0)) + signed
        explicit = fill.costs - abs(fill.price - fill.reference_price) * fill.quantity
        cash -= signed * fill.price + explicit
        assert held[fill.instrument_id] >= 0 and cash >= 0
        assert sum(1 for q in held.values() if q) <= 1
        assert fill.quantity % 500 == 0
    assert cash == run.final_equity and not any(held.values())


@pytest.mark.parametrize(("asset_class", "version"), [("FUTURE", "sim-futures-v1"), ("OPTION", "sim-options-v1")])  # fmt: skip
def test_the_charges_are_those_of_the_simulated_exchange(asset_class: str, version: str) -> None:
    """Never less, and more only by rounding each charge up."""
    s, model = SIM_CONTRACTS, COST_MODELS[version]
    for value in (D("4000"), D("155000"), D("1234567.85")):
        for side in ("BUY", "SELL"):
            brokerage = s.brokerage(asset_class, value)
            exchange, regulator = value * s.exchange_rates[asset_class], value * s.sebi_rate
            other = s.stt_sell_rates[asset_class] if side == "SELL" else s.stamp_buy_rates[asset_class]  # fmt: skip
            exact = (brokerage + exchange + regulator) * (1 + s.gst_rate) + value * other
            taken = sum(model.explicit(side, value, "INR").values())
            assert exact <= taken <= exact + D("0.10")
        assert model.settlement_tax(value, "INR") >= value * s.stt_settlement_rates[asset_class]


def test_the_words_say_what_is_bought_and_promise_nothing() -> None:
    text = summarise(parse_spec(spec("CALL")))
    assert "a call at the money" in text and "all that was paid for it is lost" in text
    notes = " ".join(COST_MODELS["sim-options-v1"].to_contract().assumptions)
    assert "not market prices" in notes and "volatility never moves" in notes
    assert {ROLL, SETTLEMENT} == FORCED


def test_a_position_over_several_contracts_is_one_trade() -> None:
    """What is learned from the tested trades is learned from decisions (ADR 0080)."""
    outcome = execute(inputs(spec("FUTURE", params={"entry": ONCE, "exit": NEVER}), slowly_down(120)))  # fmt: skip
    assert sum(1 for f in outcome.fills if f.side.value == "BUY") >= 3
    (trade,) = outcome.trades
    first, last = outcome.fills[0], outcome.fills[-1]
    assert (trade.entry_time, trade.exit_time) == (first.at, last.at)
    lost = outcome.points[-1].equity - D("1000000")
    stake = first.quantity * D(300)
    assert trade.net_return is not None
    assert abs(trade.net_return - lost / stake) < D("0.001"), "every cost of every move is in it"


def test_a_contract_that_was_not_moved_on_ends_its_trade() -> None:
    worthless = flat(["300"] * 5 + ["250"] * 60)
    outcome = execute(inputs(spec("CALL", params={"entry": ONCE, "exit": NEVER}), worthless))
    assert outcome.trades and outcome.trades[-1].net_return < 0
