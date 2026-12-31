"""The sums behind a price gap trade, on quotes alone (ADR 0094)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy import gaps
from aadhi_research.strategy.as_code import as_code
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.spec import SpecError, parse_spec
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-22.06", "V3-09.06"), pytest.mark.at("AT-06")]

D = Decimal
NOW = datetime(2026, 12, 24, 9, 15, tzinfo=UTC)
PLENTY = {"cash": D(1_000_000), "sellable": D(100_000), "most": D(100_000), "wanted_pct": D("0.1")}
prices = st.decimals("1", "100000", places=2)


def listing(venue: str, **changes: Any) -> models.Instrument:
    return models.Instrument.model_validate(
        {
            "instrument_id": new_id("instrument"), "symbol": "SIMBANK", "venue": venue,
            "asset_class": "EQUITY", "quote_currency": "INR", "tick_size": "0.01", "lot_size": "1",
            "min_quantity": "1", "contract_multiplier": "1", "status": "ACTIVE", "data_source": "SYNTHETIC",
        } | changes
    )  # fmt: skip


def quote(instrument: models.Instrument, bid: Any, ask: Any, **changes: Any) -> models.Quote:
    return models.Quote.model_validate(
        {
            "instrument_id": instrument.instrument_id, "bid": bid, "ask": ask, "bid_size": "500",
            "ask_size": "500", "currency": instrument.quote_currency, "as_of": NOW, "received_at": NOW,
            "stale": False, "disputed": False, "data_source": "SYNTHETIC", "sequence": 1,
        } | changes
    )  # fmt: skip


def look(bid: Any, ask: Any, *, first: dict[str, Any] | None = None, second: dict[str, Any] | None = None, **money: Any) -> gaps.Look:  # fmt: skip
    """Buying at ``ask`` on one exchange and selling at ``bid`` on the other."""
    here, there = listing("SIM"), listing("SIM2")
    quotes = {
        here.instrument_id: quote(here, D(ask) - D("0.01"), ask, **(first or {})),
        there.instrument_id: quote(there, bid, D(bid) + D("0.01"), **(second or {})),
    }
    return gaps.look_at(here, there, quotes, **(PLENTY | money))


def test_only_the_same_thing_on_different_exchanges_is_compared() -> None:
    a, b = listing("SIM"), listing("SIM2")
    coin = {"asset_class": "CRYPTO_SPOT", "base_currency": "BTC", "symbol": "BTCINR"}
    c, d = listing("SIM", **coin), listing("SIM2", **coin)
    assert gaps.groups([a, c, b, d]) == [[a, b], [c, d]]
    alone = [
        listing("SIM"),  # the same exchange twice
        listing("SIM2", symbol="OTHER"),
        listing("SIM2", quote_currency="USD"),
        listing("SIM2", contract_multiplier="10"),
        listing("SIM2", status="SUSPENDED"),
        listing("SIM2", asset_class="ETF"),
        listing("NSE", data_source="LICENSED"),  # a real price is never compared with a made-up one
        listing("SIM2", asset_class="FUTURE"),
    ]
    for other in alone:
        assert gaps.groups([a, other]) == []


def test_two_real_shares_are_the_same_only_by_isin() -> None:
    real = {"data_source": "LICENSED"}
    assert gaps.groups([listing("NSE", **real), listing("BSE", **real)]) == []
    same = {**real, "isin": "INE000000001"}
    assert len(gaps.groups([listing("NSE", **same), listing("BSE", symbol="500001", **same)])) == 1


def test_a_gap_is_worth_what_is_left_after_real_costs() -> None:
    found = look("102", "100")
    assert found.act and found.pays
    assert found.gap_pct == D(2)
    here = listing("SIM")
    paid, received = found.quantity * 100, found.quantity * 102
    fees = gaps.real_fees(here, "BUY", paid) + gaps.real_fees(here, "SELL", received)
    model = gaps.cost_model_for(here)
    assert model is not None and model.version == "in-equity-delivery-v1"
    assert found.net == received - paid - fees - (paid + received) * model.slippage_pct / 100
    assert found.quantity == 500  # no more than is on offer


@given(ask=prices, move=st.decimals("-12", "12", places=3), wanted=st.decimals("0", "5", places=2), cash=st.decimals("0", "1000000", places=2), held=st.integers(0, 2000), size=st.integers(0, 1000))  # fmt: skip
def test_nothing_is_done_that_does_not_pay_or_cannot_be_paid(ask: Decimal, move: Decimal, wanted: Decimal, cash: Decimal, held: int, size: int) -> None:  # fmt: skip
    bid = max((ask * (100 + move) / 100).quantize(D("0.01")), D("0.02"))
    if ask <= D("0.01"):
        return
    found = look(bid, ask, first={"ask_size": size}, cash=cash, sellable=D(held), wanted_pct=wanted)
    if not found.act:
        return
    assert found.net is not None and found.net > 0
    assert found.net_pct is not None and found.net_pct >= wanted
    assert 0 < found.quantity <= min(size, held, 500)
    assert found.quantity * ask <= min(cash, PLENTY["most"])
    fees = gaps.real_fees(listing("SIM"), "BUY", found.quantity * ask) + gaps.real_fees(listing("SIM"), "SELL", found.quantity * bid)  # fmt: skip
    assert found.quantity * (bid - ask) - fees >= found.net  # nothing was left out of the costs


@pytest.mark.parametrize(
    ("first", "second", "money", "why"),
    [
        ({"stale": True}, {}, {}, "no current price"),
        ({}, {"disputed": True}, {}, "no current price"),
        ({"as_of": NOW - timedelta(seconds=6)}, {}, {}, "same moment"),
        ({"ask_size": None}, {}, {}, "not known"),
        ({}, {"bid_size": None}, {}, "not known"),
        ({"ask_size": "0"}, {}, {}, "Too little is on offer"),
        ({}, {}, {"sellable": D(0)}, "Nothing is left to sell"),
        ({}, {}, {"cash": D(0)}, "Too little cash"),
        ({}, {}, {"wanted_pct": D(3)}, "Less would be left"),
    ],
)
def test_every_doubt_means_no_trade(first: dict[str, Any], second: dict[str, Any], money: dict[str, Any], why: str) -> None:  # fmt: skip
    found = look("102", "100", first=first, second=second, **money)
    assert not found.act
    assert why in found.why


def test_a_gap_too_wide_to_be_real_is_taken_for_wrong_data() -> None:
    found = look("120", "100")
    assert not found.pays and "too wide to be real" in found.why


def test_the_bar_only_goes_up() -> None:
    assert gaps.extra_pct([]) == 0
    assert gaps.extra_pct([D("-1"), D("-2")]) == 0  # better than expected never lowers it
    assert gaps.extra_pct([D("0.4"), D("0.2")]) == D("0.3")
    assert gaps.extra_pct([D(100)] + [D(0)] * gaps.LEARN_FROM) == 0  # only the recent ones count
    margins = [gaps.crowd_pct(n) for n in range(2, 200)]
    assert margins[0] == 0 and margins == sorted(margins) and margins[-1] > margins[0]


def test_the_rest_after_a_failed_sale_doubles_up_to_a_day() -> None:
    assert gaps.rest_after(0) == timedelta(0)
    assert [gaps.rest_after(n) for n in (1, 2, 3)] == [timedelta(minutes=m) for m in (10, 20, 40)]
    assert gaps.rest_after(500) == timedelta(days=1)


def spec(**changes: Any) -> dict[str, Any]:
    return {"kind": "ARBITRAGE", "interval": "1d", "params": {}, "risk": {"stop_loss_pct": "10"}} | changes  # fmt: skip


def test_the_strategy_is_described_and_shown_as_code() -> None:
    parsed = parse_spec(spec())
    assert "after the fees and taxes of both orders" in summarise(parsed)
    code = as_code(parsed)
    compile(code, "strategy", "exec")
    assert "bid where it is dearer" in code


@pytest.mark.parametrize(
    "changes",
    [
        {"params": {"stock_pct": "95"}}, {"params": {"trade_pct": "60"}}, {"params": {"min_net_pct": "-1"}},
        {"risk": {"take_profit_pct": "5"}}, {"tunable": {"params.trade_pct": ["5", "10"]}},
    ],
)  # fmt: skip
def test_settings_that_make_no_sense_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(SpecError):
        parse_spec(spec(**changes))
