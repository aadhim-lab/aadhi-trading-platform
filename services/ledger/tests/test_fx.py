"""Profit and loss in another currency, converted into the account's base currency
(V3-12.04): stated formulas, exact arithmetic, and no figure without a recorded rate."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_ledger import fx
from aadhi_ledger.book import CostBasis, Funding, Side, Trade, replay
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import ACCOUNT, BTCUSDT, OTHER_ACCOUNT, SIMBANK, T0, TENANT_B, World
from .test_service import open_account

D = Decimal
REQ = pytest.mark.req("V3-12.04")
PATH = f"/v1/accounts/{ACCOUNT}/fx-rates"
HOUR = timedelta(hours=1)


def rate(value: str, as_of: datetime, *, recorded: datetime | None = None, currency: str = "USDT") -> models.FxRate:  # fmt: skip
    return models.FxRate.model_validate(
        {
            "fx_rate_id": new_id("fx_rate"), "account_id": ACCOUNT, "from_currency": currency,
            "to_currency": "INR", "rate": value, "as_of": as_of, "origin": "SIMULATED",
            "recorded_at": recorded or as_of,
        }
    )  # fmt: skip


def trade(n: int, side: str, quantity: str, price: str, *, fee: str = "0") -> Trade:
    return Trade(
        trade_id=f"t{n}", instrument_id="ins_x", side=Side(side), quantity=D(quantity),
        price=D(price), currency="USDT", multiplier=D(1), executed_at=T0 + n * HOUR,
        funding=Funding.CASH, ordinal=n, fees=(("brokerage", D(fee)),) if D(fee) else (),
    )  # fmt: skip


# -- the rules ----------------------------------------------------------------------------


@REQ
def test_the_rate_in_force_is_the_latest_not_after_the_time() -> None:
    rates = fx.Rates([rate("84", T0 + HOUR), rate("83", T0), rate("90", T0, currency="USD")], "INR")
    assert rates.at("USDT", T0 - timedelta(seconds=1)) is None
    assert rates.at("USDT", T0).rate == D(83)  # type: ignore[union-attr]
    assert rates.at("USDT", T0 + HOUR - timedelta(seconds=1)).rate == D(83)  # type: ignore[union-attr]
    assert rates.at("USDT", T0 + 5 * HOUR).rate == D(84)  # type: ignore[union-attr]
    assert rates.at("EUR", T0 + HOUR) is None
    # A rate into another currency is of no use to this account.
    assert fx.Rates([rate("83", T0)], "USD").at("USDT", T0 + HOUR) is None


@REQ
def test_a_later_record_for_the_same_time_takes_the_place_of_the_earlier() -> None:
    first, second = rate("83", T0), rate("83.5", T0, recorded=T0 + HOUR)
    assert fx.Rates([second, first], "INR").at("USDT", T0 + HOUR).rate == D("83.5")  # type: ignore[union-attr]


@REQ
def test_each_part_is_converted_at_the_rate_in_force_when_it_arose() -> None:
    trades = [
        trade(1, "BUY", "2", "30000", fee="10"),
        trade(3, "SELL", "1", "31000", fee="5"),
        trade(5, "SELL", "1", "29000", fee="5"),
    ]
    rates = fx.Rates([rate("83", T0), rate("84", T0 + 2 * HOUR), rate("86", T0 + 4 * HOUR)], "INR")
    done = replay(trades, CostBasis.FIFO)
    # 1000 x 84 - 1000 x 86; and 10 x 83 + 5 x 84 + 5 x 86
    assert fx.converted(done, trades, "USDT", rates) == (D(-2000), D(1680))
    # In its own currency the two closures cancel; in rupees they do not.
    assert done.realized_pnl == 0


@REQ
def test_a_missing_rate_gives_no_total_at_all() -> None:
    trades = [trade(1, "BUY", "2", "30000", fee="10"), trade(3, "SELL", "1", "31000")]
    done = replay(trades, CostBasis.FIFO)
    late = fx.Rates([rate("84", T0 + 2 * HOUR)], "INR")  # nothing in force at the first fee
    assert fx.converted(done, trades, "USDT", late) is None
    assert fx.converted(done, trades, "USDT", fx.Rates([], "INR")) is None
    # A trade with no fee and no closure needs no rate.
    quiet = [trade(1, "BUY", "2", "30000")]
    assert fx.converted(replay(quiet, CostBasis.FIFO), quiet, "USDT", late) == (D(0), D(0))


@REQ
@settings(max_examples=120, deadline=None)
@given(
    steps=st.lists(
        st.tuples(
            st.sampled_from(["BUY", "SELL"]),
            st.decimals("0.001", "50", places=3),
            st.decimals("0.01", "90000", places=2),
            st.decimals("0", "25", places=2),
        ),
        min_size=1, max_size=12,
    ),
    factor=st.decimals("0.0001", "250", places=4),
    method=st.sampled_from(list(CostBasis)),
)  # fmt: skip
def test_at_one_constant_rate_the_converted_totals_are_the_totals_times_the_rate(
    steps: list[tuple[str, Decimal, Decimal, Decimal]], factor: Decimal, method: CostBasis
) -> None:
    trades = [
        trade(n, side, str(quantity), str(price), fee=str(fee))
        for n, (side, quantity, price, fee) in enumerate(steps, start=1)
    ]
    done = replay(trades, method)
    found = fx.converted(done, trades, "USDT", fx.Rates([rate(str(factor), T0)], "INR"))
    assert found == (done.realized_pnl * factor, done.fees * factor)


# -- through the service ------------------------------------------------------------------


def record(world: World, value: str, as_of: datetime, **kwargs: Any) -> Any:
    draft = {
        "from_currency": kwargs.pop("currency", "USDT"), "rate": value,
        "as_of": as_of.isoformat(), "origin": kwargs.pop("origin", "SIMULATED"),
    }  # fmt: skip
    return world.client.post(
        PATH, json=draft | kwargs.pop("extra", {}),
        headers=kwargs.pop("headers", None) or world.user() | world.key(),
    )  # fmt: skip


def amount(money: dict[str, str]) -> Decimal:
    assert money["currency"] == "INR"
    return D(money["amount"])


def golden(world: World) -> None:
    """Buy 2 at 30,000, sell 1 at 31,000, hold 1 now priced 32,000; the rate moves 83, 84, 85."""
    open_account(world, cash="1000000")
    world.clock.now = T0 + 4 * HOUR
    assert record(world, "83", T0 - HOUR).status_code == 201
    assert record(world, "84", T0 + HOUR).status_code == 201
    assert record(world, "85", T0 + 3 * HOUR).status_code == 201
    world.apply(world.fill(BTCUSDT, "BUY", "2", "30000", fees={"brokerage": "10"}, at=T0 + timedelta(minutes=1), currency="USDT"))  # fmt: skip
    world.apply(world.fill(BTCUSDT, "SELL", "1", "31000", fees={"brokerage": "5"}, at=T0 + 2 * HOUR, currency="USDT"))  # fmt: skip
    world.market.set_price(BTCUSDT, "32000", as_of=T0 + 4 * HOUR)


@REQ
def test_a_position_in_another_currency_is_reported_in_the_base_currency(world: World) -> None:
    golden(world)
    portfolio = world.portfolio()
    assert portfolio["valuation_complete"] is True and portfolio["absences"] == []
    assert amount(portfolio["realized_pnl"]) == D(84000)  # 1,000 x 84
    assert amount(portfolio["fees_paid"]) == D(1250)  # 10 x 83 + 5 x 84
    assert amount(portfolio["unrealized_pnl"]) == D(170000)  # 2,000 x 85
    assert amount(portfolio["net_pnl"]) == D(252750)
    assert amount(portfolio["positions_value"]) == D(2720000)  # 32,000 x 85
    assert amount(portfolio["positions_cost"]) == D(2550000)
    # 1,000,000 + (-29,015 + 32,000) x 85
    assert amount(portfolio["equity"]) == D(1253725)
    assert {c["currency"]: D(c["amount"]) for c in portfolio["cash"]} == {"INR": D(1000000), "USDT": D(-29015)}  # fmt: skip
    [used] = portfolio["fx_rates"]
    assert (used["from_currency"], used["to_currency"], D(used["rate"])) == ("USDT", "INR", D(85))
    assert (used["origin"], used["stale"]) == ("SIMULATED", False)
    # The position itself stays in its own currency.
    [position] = world.positions()
    assert position["realized_pnl"] == {"amount": "1000", "currency": "USDT"}


@REQ
def test_two_currencies_add_up_in_the_base_currency(world: World) -> None:
    golden(world)
    world.apply(world.fill(SIMBANK, "BUY", "10", "100", fees={"brokerage": "5"}, at=T0 + 3 * HOUR))
    world.market.set_price(SIMBANK, "112.5", as_of=T0 + 4 * HOUR)
    portfolio = world.portfolio()
    assert amount(portfolio["unrealized_pnl"]) == D(170000) + D(125)
    assert amount(portfolio["fees_paid"]) == D(1250) + D(5)
    assert amount(portfolio["net_pnl"]) == D(84000) + D(170125) - D(1255)
    assert amount(portfolio["equity"]) == D(1253725) - D(1005) + D(1125)
    assert portfolio["open_positions"] == 2 and portfolio["valuation_complete"] is True


@REQ
def test_without_a_rate_nothing_is_converted_and_the_gap_is_named(world: World) -> None:
    open_account(world, cash="1000000")
    world.apply(world.fill(BTCUSDT, "BUY", "2", "30000", fees={"brokerage": "10"}, currency="USDT"))
    world.apply(world.fill(SIMBANK, "BUY", "10", "100"))
    world.market.set_price(BTCUSDT, "32000")
    world.market.set_price(SIMBANK, "110")
    portfolio = world.portfolio()
    assert portfolio["valuation_complete"] is False and portfolio["fx_rates"] == []
    assert {"field": "fx:USDT", "reason": "NOT_YET_AVAILABLE"} in portfolio["absences"]
    # Only the rupee position is in the totals.
    assert amount(portfolio["unrealized_pnl"]) == D(100) and amount(portfolio["fees_paid"]) == 0

    # A rate that starts after the purchase cannot convert the fee paid then.
    world.clock.now = T0 + 2 * HOUR
    assert record(world, "85", T0 + HOUR).status_code == 201
    assert world.portfolio()["valuation_complete"] is False
    # One that was in force at the purchase can.
    assert record(world, "83", T0 - HOUR).status_code == 201
    portfolio = world.portfolio()
    assert portfolio["valuation_complete"] is True
    assert amount(portfolio["fees_paid"]) == D(830)
    assert amount(portfolio["unrealized_pnl"]) == D(100) + D(4000) * 85


@REQ
def test_an_old_rate_is_used_and_marked_stale(world: World) -> None:
    golden(world)
    world.clock.now = T0 + timedelta(days=4, hours=2)
    assert world.portfolio()["fx_rates"][0]["stale"] is False
    world.clock.now = T0 + timedelta(days=4, hours=4)
    portfolio = world.portfolio()
    assert portfolio["fx_rates"][0]["stale"] is True and portfolio["valuation_complete"] is True


@REQ
def test_rates_are_kept_listed_and_never_changed(world: World) -> None:
    open_account(world, cash="1000")
    world.clock.now = T0 + HOUR
    headers = world.user() | world.key()
    first = record(world, "83.25", T0, headers=headers, origin="USER_PROVIDED")
    assert first.status_code == 201, first.text
    kept = first.json()
    assert (kept["from_currency"], kept["to_currency"], kept["rate"], kept["origin"]) == ("USDT", "INR", "83.25", "USER_PROVIDED")  # fmt: skip
    assert record(world, "83.25", T0, headers=headers, origin="USER_PROVIDED").json() == kept
    assert record(world, "84", T0, headers=headers).status_code == 409
    second = record(world, "83.5", T0).json()
    listed = world.get(PATH, params={"limit": 1})
    assert listed["items"] == [second]
    assert world.get(PATH, params={"limit": 1, "cursor": listed["next_cursor"]})["items"] == [kept]


@REQ
def test_a_rate_that_cannot_be_used_is_refused(world: World) -> None:
    open_account(world, cash="1000")
    assert record(world, "0", T0).status_code == 422
    assert record(world, "-83", T0).status_code == 422
    assert record(world, "83", T0 + HOUR).status_code == 422  # not yet
    assert record(world, "1", T0, currency="INR").status_code == 422
    assert record(world, "83", T0, origin="LICENSED").status_code == 422
    assert record(world, "83", T0, extra={"to_currency": "USD"}).status_code == 422
    assert record(world, "83", T0, extra={"tenant_id": TENANT_B}).status_code == 422
    assert world.get(PATH)["items"] == []


@REQ
def test_only_a_person_with_the_account_records_a_rate(world: World) -> None:
    open_account(world, cash="1000")
    assert record(world, "83", T0).status_code == 201
    without = world.user(accounts=(OTHER_ACCOUNT,))
    assert record(world, "99", T0, headers=without | world.key()).status_code == 404
    assert world.client.get(PATH, headers=without).status_code == 404
    for name in ("data", "oms", "risk", "ingress"):
        assert record(world, "99", T0, headers=world.service_caller(name) | world.key()).status_code == 403, name  # fmt: skip
    # An account the ledger has never seen has no base currency to convert into.
    unknown = PATH.replace(ACCOUNT, OTHER_ACCOUNT)
    draft = {"from_currency": "USDT", "rate": "83", "as_of": T0.isoformat(), "origin": "SIMULATED"}
    assert world.client.post(unknown, json=draft, headers=without | world.key()).status_code == 404
    # Another workspace sees none of it.
    assert world.client.get(PATH, headers=world.user(tenant=TENANT_B)).json()["items"] == []
    assert len(world.get(PATH)["items"]) == 1
