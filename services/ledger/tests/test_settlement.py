"""Settlement of cash and holdings (V3-12.01): when a trade settles, and what is settled
and unsettled until then."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_ledger.settlement import CYCLES, MARKETS, Market, settles
from hypothesis import given
from hypothesis import strategies as st

from .conftest import ACCOUNT, BTCUSDT, RELIANCE, SIMBANK, T0, TENANT_B, World
from .test_service import open_account

D = Decimal
REQ = pytest.mark.req("V3-12.01")
WED = T0  # Wednesday 23 December 2026, 15:00 in India
THU_IST = datetime(2026, 12, 23, 18, 30, tzinfo=UTC)  # the start of Thursday in India
FRI = datetime(2026, 12, 25, 5, 0, tzinfo=UTC)
MON_IST = datetime(2026, 12, 27, 18, 30, tzinfo=UTC)


# -- the dates ----------------------------------------------------------------------------


@REQ
def test_an_indian_equity_trade_settles_on_the_next_trading_day() -> None:
    found = settles(WED, "EQUITY", "XNSE")
    assert (found.trade_date, found.settlement_date) == (date(2026, 12, 23), date(2026, 12, 24))
    assert found.settles_at == THU_IST
    assert (found.cycle, found.basis) == ("T+1", "SOURCED")
    # No exchange holiday list is loaded, and the result says so.
    assert found.holidays_considered is False


@REQ
def test_a_friday_trade_settles_on_monday() -> None:
    found = settles(FRI, "EQUITY", "XSIM")
    assert (found.settlement_date, found.settles_at) == (date(2026, 12, 28), MON_IST)
    # The simulated exchange has no holidays by definition.
    assert found.holidays_considered is True


@REQ
def test_the_trade_date_is_the_market_day_not_the_utc_day() -> None:
    # 20:00 UTC on Thursday is already Friday in India.
    found = settles(datetime(2026, 12, 24, 20, 0, tzinfo=UTC), "EQUITY", "XNSE")
    assert (found.trade_date, found.settlement_date) == (date(2026, 12, 25), date(2026, 12, 28))


@REQ
def test_a_holiday_is_skipped_once_a_holiday_list_is_loaded() -> None:
    closed = Market("Asia/Kolkata", frozenset(range(5)), frozenset({date(2026, 12, 24)}))
    found = settles(WED, "EQUITY", "XNSE", markets={"XNSE": closed})
    assert found.settlement_date == date(2026, 12, 25)
    assert found.holidays_considered is True


@REQ
def test_crypto_settles_with_the_trade_and_forex_two_days_later() -> None:
    crypto = settles(WED, "CRYPTO_SPOT", "24x7")
    assert (crypto.settles_at, crypto.cycle, crypto.basis) == (WED, "T+0", "ASSUMED")
    forex = settles(WED, "FOREX", "XNSE")
    assert (forex.settlement_date, forex.cycle, forex.basis) == (date(2026, 12, 25), "T+2", "ASSUMED")  # fmt: skip


@REQ
def test_an_unknown_market_is_an_assumption_and_says_so() -> None:
    found = settles(WED, "EQUITY", "XNYS")
    assert (found.basis, found.holidays_considered) == ("ASSUMED", False)
    assert settles(WED, "EQUITY", None).basis == "ASSUMED"
    with pytest.raises(ValueError):
        settles(WED.replace(tzinfo=None), "EQUITY", "XNSE")


@REQ
@given(
    moment=st.datetimes(
        WED.replace(year=2020, tzinfo=None),
        WED.replace(year=2035, tzinfo=None),
        timezones=st.just(UTC),
    ),
    asset_class=st.sampled_from(sorted(CYCLES)),
    calendar=st.sampled_from(sorted(MARKETS)),
)
def test_a_settlement_date_is_the_right_number_of_trading_days_on(
    moment: datetime, asset_class: str, calendar: str
) -> None:
    found = settles(moment, asset_class, calendar)
    market, days = MARKETS[calendar], CYCLES[asset_class].days
    between = [
        found.trade_date + timedelta(days=n)
        for n in range(1, (found.settlement_date - found.trade_date).days + 1)
    ]
    assert sum(market.is_trading_day(day) for day in between) == days
    if days:
        assert market.is_trading_day(found.settlement_date)
        # Never before the trade: the settlement day starts after the trade's own day.
        assert found.settles_at > moment
    else:
        assert found.settles_at == moment


# -- cash and holdings --------------------------------------------------------------------


def settlements(world: World, **params: Any) -> list[dict[str, Any]]:
    return world.get(f"/v1/accounts/{ACCOUNT}/settlements", params=params)["items"]  # type: ignore[no-any-return]


def cash_of(world: World, currency: str = "INR") -> dict[str, Any]:
    return next(c for c in world.portfolio()["cash_settlement"] if c["currency"] == currency)


@REQ
def test_a_purchase_is_unsettled_until_its_settlement_date(world: World) -> None:
    open_account(world, cash="100000")
    world.apply(world.fill(SIMBANK, "BUY", "10", "100", fees={"brokerage": "5"}, at=WED))

    [position] = world.positions()
    assert (position["quantity"], position["settled_quantity"], position["unsettled_quantity"]) == ("10", "0", "10")  # fmt: skip
    assert datetime.fromisoformat(position["next_settlement_at"]) == THU_IST
    cash = cash_of(world)
    assert D(cash["settled"]["amount"]) == D("100000")
    assert D(cash["unsettled"]["amount"]) == D("-1005")
    assert datetime.fromisoformat(cash["next_settlement_at"]) == THU_IST
    [row] = settlements(world)
    assert row["status"] == "PENDING"
    assert (row["trade_date"], row["settlement_date"], row["cycle"]) == ("2026-12-23", "2026-12-24", "T+1")  # fmt: skip
    assert (row["basis"], row["holidays_considered"], row["simulated"]) == ("SOURCED", True, True)
    assert D(row["cash"]["amount"]) == D("-1005")

    world.clock.now = THU_IST - timedelta(seconds=1)
    assert world.positions()[0]["unsettled_quantity"] == "10"
    world.clock.now = THU_IST
    [position] = world.positions()
    assert (position["settled_quantity"], position["unsettled_quantity"]) == ("10", "0")
    assert position["next_settlement_at"] is None
    cash = cash_of(world)
    assert D(cash["settled"]["amount"]) == D("98995")
    assert D(cash["unsettled"]["amount"]) == 0
    assert cash["next_settlement_at"] is None
    assert settlements(world)[0]["status"] == "SETTLED"
    assert settlements(world, status="PENDING") == []


@REQ
def test_a_sale_on_the_day_after_a_purchase_settles_a_day_later(world: World) -> None:
    open_account(world, cash="100000")
    world.apply(world.fill(SIMBANK, "BUY", "10", "100", at=WED))
    thursday = WED + timedelta(days=1)
    world.apply(world.fill(SIMBANK, "SELL", "4", "110", fees={"taxes": "1"}, at=thursday))
    world.clock.now = thursday + timedelta(minutes=5)

    [position] = world.positions()
    # The purchase has settled; the sale has not delivered its four shares yet.
    assert (position["quantity"], position["settled_quantity"], position["unsettled_quantity"]) == ("6", "10", "-4")  # fmt: skip
    cash = cash_of(world)
    assert D(cash["settled"]["amount"]) == D("99000")
    assert D(cash["unsettled"]["amount"]) == D("439")
    assert [r["status"] for r in settlements(world)] == ["PENDING", "SETTLED"]
    assert [r["side"] for r in settlements(world, status="PENDING")] == ["SELL"]

    world.clock.now = datetime(2026, 12, 24, 18, 30, tzinfo=UTC)
    [position] = world.positions()
    assert (position["settled_quantity"], position["unsettled_quantity"]) == ("6", "0")
    assert D(cash_of(world)["settled"]["amount"]) == D("99439")


@REQ
def test_settled_and_unsettled_always_add_up(world: World) -> None:
    open_account(world, cash="100000")
    moments = [WED, WED + timedelta(hours=1), FRI, FRI + timedelta(minutes=1)]
    for n, at in enumerate(moments):
        side = "BUY" if n % 2 == 0 else "SELL"
        world.apply(world.fill(SIMBANK, side, str(7 + n), "100.25", fees={"brokerage": "0.35"}, at=at))  # fmt: skip
        world.apply(world.fill(BTCUSDT, "BUY", "0.5", "10", at=at, currency="USDT"))
    for now in (*moments, THU_IST, MON_IST - timedelta(seconds=1), MON_IST):
        world.clock.now = max(now, moments[-1]) if now in moments else now
        portfolio = world.portfolio()
        balances = {c["currency"]: D(c["amount"]) for c in portfolio["cash"]}
        for split in portfolio["cash_settlement"]:
            assert D(split["settled"]["amount"]) + D(split["unsettled"]["amount"]) == balances[split["currency"]]  # fmt: skip
        assert {c["currency"] for c in portfolio["cash_settlement"]} == set(balances)
        for position in world.positions():
            assert D(position["settled_quantity"]) + D(position["unsettled_quantity"]) == D(position["quantity"])  # fmt: skip
    # Everything has settled by Monday.
    assert all(D(c["unsettled"]["amount"]) == 0 for c in world.portfolio()["cash_settlement"])
    assert settlements(world, status="PENDING") == []


@REQ
def test_crypto_is_settled_at_once(world: World) -> None:
    open_account(world, cash="100000")
    world.apply(world.fill(BTCUSDT, "BUY", "0.5", "10", at=WED, currency="USDT"))
    [position] = world.positions()
    assert (position["settled_quantity"], position["unsettled_quantity"]) == ("0.5", "0")
    [row] = settlements(world)
    assert (row["status"], row["cycle"], row["basis"]) == ("SETTLED", "T+0", "ASSUMED")


@REQ
def test_an_imported_trade_settles_its_shares_and_claims_nothing_about_cash(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "2500", at=FRI))
    world.clock.now = FRI + timedelta(hours=1)
    [position] = world.positions()
    assert (position["settled_quantity"], position["unsettled_quantity"]) == ("0", "10")
    [row] = settlements(world)
    assert (row["status"], row["settlement_date"], row["cash"]) == ("PENDING", "2026-12-28", None)
    # The real exchange's holidays are not loaded, and the row does not pretend otherwise.
    assert (row["holidays_considered"], row["simulated"]) == (False, False)
    assert world.portfolio()["cash_settlement"] == []


@REQ
def test_a_split_before_settlement_scales_what_is_still_to_come(world: World) -> None:
    open_account(world, cash="100000")
    world.apply(world.fill(SIMBANK, "BUY", "10", "100", at=FRI))
    world.apply(world.action(SIMBANK, "SPLIT", "2026-12-26", new=5))
    world.clock.now = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)
    [position] = world.positions()
    assert (position["quantity"], position["settled_quantity"], position["unsettled_quantity"]) == ("50", "0", "50")  # fmt: skip
    world.clock.now = MON_IST
    [position] = world.positions()
    assert (position["settled_quantity"], position["unsettled_quantity"]) == ("50", "0")


@REQ
def test_a_corrected_trade_is_listed_once_as_its_correction(world: World) -> None:
    first = world.imported(RELIANCE, "BUY", "10", "2500", at=WED)
    world.apply(first)
    world.apply(world.imported(RELIANCE, "BUY", "12", "2500", at=WED, supersedes=first.payload["trade_id"]))  # fmt: skip
    [row] = settlements(world)
    assert row["quantity"] == "12"
    assert world.positions()[0]["unsettled_quantity"] == "12"


@REQ
def test_settlements_are_paged_newest_first_and_stay_in_their_workspace(world: World) -> None:
    open_account(world, cash="100000")
    for n in range(5):
        world.apply(world.fill(SIMBANK, "BUY", str(n + 1), "100", at=WED + timedelta(minutes=n)))
    path = f"/v1/accounts/{ACCOUNT}/settlements"
    first = world.get(path, params={"limit": 2})
    assert [r["quantity"] for r in first["items"]] == ["5", "4"]
    second = world.get(path, params={"limit": 2, "cursor": first["next_cursor"]})
    assert [r["quantity"] for r in second["items"]] == ["3", "2"]
    last = world.get(path, params={"limit": 2, "cursor": second["next_cursor"]})
    assert [r["quantity"] for r in last["items"]] == ["1"] and last.get("next_cursor") is None

    stranger = world.client.get(path, headers=world.user(tenant=TENANT_B))
    assert stranger.status_code == 200 and stranger.json()["items"] == []
    other = world.client.get(path, headers=world.user(accounts=()))
    assert other.status_code in (403, 404)
    assert world.client.get(path, params={"status": "LATER"}, headers=world.user()).status_code == 422  # fmt: skip
