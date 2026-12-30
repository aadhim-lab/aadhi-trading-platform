"""Orders in futures and options, decided by the real service on a real database (ADR 0076).
Everything is simulated."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_risk.ports import HttpPortfolioView, Unavailable
from aadhi_sdk.ids import new_id

from .conftest import World, failed
from .test_monitor import reached, told
from .test_triggers import calm

pytestmark = [
    pytest.mark.req("V3-02.03", "V3-02.04", "V3-11.03"),
    pytest.mark.at("AT-03", "AT-06", "AT-08"),
]
D = Decimal


class Desk:
    """An account that may order simulated futures and options."""

    def __init__(self, world: World) -> None:
        self.w, self.market = world, world.h.market
        self.under = self.market.add("UNDER", bid="309.95", ask="310.05")
        self.market.history[self.under] = calm(close="310")
        self.expiry = world.h.clock() + timedelta(days=20)
        self.future = self.add("FUTURE", "309.95", "310.05")
        self.fills = 0
        world.set_policy(
            max_order_notional="400000", max_position_notional="900000",
            max_gross_exposure="900000", max_concentration_pct="100",
        )  # fmt: skip

    def add(self, kind: str, bid: str, ask: str, option: str | None = None, strike: str | None = None, **more: Any) -> str:  # fmt: skip
        made = self.market.add(f"{kind}{option}{strike}", bid=bid, ask=ask, lot_size="500")
        self.market.instruments[made] = self.market.instruments[made].model_copy(
            update={
                "asset_class": models.AssetClass(kind), "expiry": self.expiry,
                "underlying_instrument_id": self.under,
                "option_type": models.OptionType(option) if option else None,
                "strike": D(strike) if strike else None,
            } | more
        )  # fmt: skip
        return made

    def call(self, strike: str, bid: str, ask: str, **more: Any) -> str:
        return self.add("OPTION", bid, ask, "CALL", strike, **more)

    def cash(self, amount: str) -> None:
        self.w.h.portfolio.set(self.w.account, amount)

    def order(self, side: str, instrument: str, price: str, quantity: str = "500") -> dict[str, Any]:  # fmt: skip
        return self.w.reserve(instrument_id=instrument, side=side, quantity=quantity, type="LIMIT", limit_price=price)  # fmt: skip

    def fill(self, decision: dict[str, Any], price: str) -> None:
        assert decision["outcome"] == "APPROVED", failed(decision)
        held = decision["reservation"]
        self.fills += 1
        done = self.w.step(
            held["reservation_id"], "release", reason="FILLED",
            fill_quantity=held["reserved_quantity"], fill_price=price,
            venue_execution_id=f"exec-{held['reservation_id']}",
        )  # fmt: skip
        assert done.status_code == 200, done.text

    def preview(self, side: str, instrument: str, price: str) -> dict[str, Any]:
        intent = self.w.intent(instrument_id=instrument, side=side, quantity="500", type="LIMIT", limit_price=price)  # fmt: skip
        answer = self.w.client.post(
            "/internal/v1/risk/preview", headers=self.w.oms | self.w.key(), json=intent.to_wire()
        )
        assert answer.status_code == 200, answer.text
        body: dict[str, Any] = answer.json()
        return body


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk(world)


def rupees(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "INR"}


def test_the_largest_loss_and_the_margin_are_known_before_the_order(desk: Desk) -> None:
    seen = desk.preview("BUY", desk.future, "310.00")
    assert seen["would_be_accepted"] is True, [c for c in seen["checks"] if not c["passed"]]
    assert seen["contract"] == {
        "largest_loss": rupees("155000.00"), "margin": rupees("18600.00"),
        "margin_in_total": rupees("18600.00"), "free_cash": rupees("1000000"),
        "basis": "ASSUMED", "version": "sim-margin@2026-12-28", "simulated": True,
    }  # fmt: skip
    option = desk.preview("BUY", desk.call("310", "7.95", "8.05"), "8.00")["contract"]
    assert (option["largest_loss"], option["margin"]) == (rupees("4000.00"), rupees("0.00"))
    share = desk.preview("BUY", desk.w.instrument, "100.00")
    assert share["contract"] is None, "a share has no margin of its own"


def test_a_future_is_bought_with_margin_and_never_sold_short(desk: Desk) -> None:
    short = desk.order("SELL", desk.future, "310.00")
    assert short["outcome"] == "REJECTED" and "no_short_future" in failed(short)
    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    assert desk.w.sql(
        "SELECT asset_class, underlying_instrument_id FROM positions WHERE instrument_id = %s",
        [desk.future],
    ) == [("FUTURE", desk.under)]
    waiting = desk.order("SELL", desk.future, "310.00")
    assert waiting["outcome"] == "APPROVED"
    again = desk.order("SELL", desk.future, "310.00")
    assert "no_short_future" in failed(again), "what is being sold is not there to sell twice"


def test_an_option_is_sold_only_against_cover_and_the_cover_stays(desk: Desk) -> None:
    near, far = desk.call("310", "7.95", "8.05"), desk.call("320", "3.95", "4.00")
    bare = desk.order("SELL", near, "8.00")
    assert "option_sale_covered" in failed(bare) and bare["reservation"] is None
    buying = desk.order("BUY", far, "4.00")
    assert "option_sale_covered" in failed(desk.order("SELL", near, "8.00")), "not held yet"
    desk.fill(buying, "4.00")

    shown = desk.preview("SELL", near, "8.00")["contract"]
    assert (shown["largest_loss"], shown["margin"]) == (rupees("5000.00"), rupees("5000.00"))
    sold = desk.order("SELL", near, "8.00")
    assert sold["outcome"] == "APPROVED"
    assert "option_sale_covered" in failed(desk.order("SELL", near, "8.00")), "cover counts once"
    desk.fill(sold, "8.00")
    assert "cover_kept" in failed(desk.order("SELL", far, "4.00"))
    desk.fill(desk.order("BUY", near, "8.00"), "8.00")
    assert desk.order("SELL", far, "4.00")["outcome"] == "APPROVED"


def test_the_free_cash_follows_the_fills_and_the_price(desk: Desk) -> None:
    """The ledger says only what the account is worth. What is free of it is worked out from
    what risk itself knows, so an order right after a fill cannot use the same cash twice."""
    desk.cash("160000")
    call = desk.call("310", "7.95", "8.05")
    order = desk.order("BUY", call, "8.00")
    assert desk.preview("BUY", desk.future, "310.00")["contract"]["free_cash"] == rupees(
        "156000.00"
    )
    desk.fill(order, "8.00")  # the equity is still 160,000: the cash became an option
    free = desk.preview("BUY", desk.future, "310.00")["contract"]["free_cash"]
    assert D(free["amount"]) == D("156000")
    desk.w.h.market.stale.add(call)
    unknown = desk.order("BUY", desk.future, "310.00")
    assert "margin_available" in failed(unknown), "what the option is worth now is not known"


def test_a_sum_that_leaves_something_out_is_not_free_cash(desk: Desk) -> None:
    """The ledger had no price for a position. Its loss could be what is missing."""
    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    desk.w.h.portfolio.set(desk.w.account, "1000000", complete=False)
    more = desk.order("BUY", desk.future, "310.00")
    assert "margin_available" in failed(more)
    assert "margin_kept" in failed(desk.order("BUY", desk.w.instrument, "100.00", "1"))
    assert desk.order("SELL", desk.future, "310.00")["outcome"] == "APPROVED"


@pytest.mark.parametrize(("last", "free"), [("8.60", "95700"), ("7.40", "96000")])
def test_a_held_option_takes_off_the_higher_of_the_two_marks(desk: Desk, last: str, free: str) -> None:  # fmt: skip
    """The ledger counts it at the last trade, risk at the middle, which is 8.00."""
    desk.cash("100000")
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.order("BUY", call, "8.00"), "8.00")
    desk.market.liquidity[call] = {"last": last}
    seen = desk.preview("BUY", desk.future, "310.00")["contract"]["free_cash"]
    assert D(seen["amount"]) == D(free)


def test_a_sold_option_adds_back_the_lower_of_the_two_marks(desk: Desk) -> None:
    desk.cash("100000")
    near, far = desk.call("310", "7.95", "8.05"), desk.call("320", "3.95", "4.00")
    desk.fill(desk.order("BUY", far, "4.00"), "4.00")
    desk.fill(desk.order("SELL", near, "8.00"), "8.00")
    desk.market.liquidity[near] = {"last": "7.00"}
    desk.market.liquidity[far] = {"last": "4.00"}
    seen = desk.preview("BUY", desk.future, "310.00")["contract"]["free_cash"]
    assert D(seen["amount"]) == D("100000") - 500 * D("4.00") + 500 * D("7.00")


@pytest.mark.parametrize("told", [
    {}, {"valuation_complete": False}, {"absences": [{"field": "equity", "reason": "NOT_YET_AVAILABLE"}]},
])  # fmt: skip
async def test_risk_hears_from_the_ledger_that_its_sum_is_not_complete(told: dict[str, Any]) -> None:  # fmt: skip
    zero = {"amount": "0", "currency": "INR"}
    names = ("equity", "gross_exposure", "net_exposure", "realized_pnl", "unrealized_pnl", "fees_paid")  # fmt: skip
    body = dict.fromkeys(names, zero) | {
        "account_id": new_id("account"), "base_currency": "INR", "cash": [zero],
        "reconciliation_status": "RECONCILED", "as_of": "2026-12-28T06:00:00Z",
        "mode": "PAPER", "simulated": True, **told,
    }  # fmt: skip

    class Tokens:
        async def token_for(self, tenant_id: str) -> str:
            return "token"

    answer = httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    view = HttpPortfolioView("http://ledger", Tokens(), transport=answer)  # type: ignore[arg-type]
    value = await view.account_value("ten_1", "acc_1")
    assert value is not None and value.complete is not bool(told)
    # The same when several are asked for at once. One in the wrong currency is left out.
    wrong = body | {"account_id": new_id("account"), "base_currency": "USD"}
    answer = httpx.MockTransport(lambda _: httpx.Response(200, json={"items": [wrong, body]}))
    view = HttpPortfolioView("http://ledger", Tokens(), transport=answer)  # type: ignore[arg-type]
    assert await view.account_values("ten_1", ["acc_1", "acc_2"]) == {body["account_id"]: value}
    # A ledger that does not know the question has said nothing: risk then asks one by one.
    old = httpx.MockTransport(lambda _: httpx.Response(404, json={}))
    view = HttpPortfolioView("http://ledger", Tokens(), transport=old)  # type: ignore[arg-type]
    with pytest.raises(Unavailable):
        await view.account_values("ten_1", ["acc_1", "acc_2"])


def test_the_margin_holds_back_new_orders_and_never_a_way_out(desk: Desk) -> None:
    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    desk.cash("16000")  # most of the account is lost: less than the 18,600 the future needs
    more = desk.order("BUY", desk.call("310", "7.95", "8.05"), "8.00")
    assert "margin_available" in failed(more)
    share = desk.order("BUY", desk.w.instrument, "100.00", "1")
    assert "margin_kept" in failed(share), "the margin is not spent on shares either"
    assert desk.order("SELL", desk.future, "310.00")["outcome"] == "APPROVED"


def test_margin_that_is_no_longer_covered_is_told_once_and_ends(desk: Desk) -> None:
    """Prices alone can do it. Nothing is closed, waiting orders that would add are named,
    and what cannot be worked out neither opens nor ends the notice."""

    def notices() -> list[dict[str, Any]]:
        return [b for b in told(desk.w) if b["limit"] == "MARGIN_SHORT"]

    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    assert reached(desk.w) == [] and notices() == []

    desk.cash("18000")  # the future needs 12 percent of 155,000
    assert desk.order("SELL", desk.future, "310.05")["outcome"] == "APPROVED"
    [account] = reached(desk.w)
    assert account["intent_ids"] == [], "the way out is left alone"
    assert "MARGIN_SHORT" not in account["limits"], "clients read a closed list there"
    [breach] = notices()
    assert (breach["state"], breach["currency"]) == ("REACHED", "INR")
    assert (D(breach["limit_value"]), D(breach["observed"])) == (D("18600"), D("18000"))

    desk.market.stale.add(desk.future)
    desk.cash("1000000")
    reached(desk.w)
    assert notices() == [breach], "without a price nothing is known"
    desk.market.stale.clear()
    reached(desk.w)
    ended = notices()[-1]
    assert (ended["breach_id"], ended["state"], ended["cleared_reason"]) == (breach["breach_id"], "CLEARED", "RECOVERED")  # fmt: skip


def test_a_short_margin_alone_names_the_waiting_purchases_and_never_the_way_out(desk: Desk) -> None:
    """No loss limit is near here, so it is the margin itself that names the order."""
    desk.w.set_policy(1, max_order_notional="900000", max_position_notional="900000",
                      max_gross_exposure="9000000", max_concentration_pct="100",
                      max_leverage="2")  # fmt: skip
    desk.cash("320000")
    desk.fill(desk.order("BUY", desk.w.instrument, "100.00", "2820"), "100.00")
    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    more = desk.order("BUY", desk.future, "310.00")
    out = desk.order("SELL", desk.future, "310.05")
    assert (failed(more), failed(out)) == (set(), set())
    assert reached(desk.w) == []

    desk.cash("319000")  # 37,000 is free of the shares, and the two futures need 37,200
    [account] = reached(desk.w)
    assert account["limits"] == [], "no other limit is reached"
    assert account["intent_ids"] == [more["intent_id"]]


def test_what_a_covered_sale_can_lose_counts_in_the_limits(desk: Desk) -> None:
    """Sold for 5,000 in all and able to lose 45,000: the limits hold the second figure."""
    near, far = desk.call("310", "10.00", "10.05"), desk.call("400", "9.95", "10.00")
    desk.fill(desk.order("BUY", far, "10.00"), "10.00")
    desk.w.set_policy(1, max_order_notional="44999", max_position_notional="900000",
                      max_gross_exposure="900000", max_concentration_pct="100")  # fmt: skip
    refused = desk.order("SELL", near, "10.00")
    assert failed(refused) == {"max_order_notional"}


def test_a_contract_that_has_ended_or_has_no_known_terms_is_refused(desk: Desk) -> None:
    ended = desk.call("310", "7.95", "8.05", expiry=desk.w.h.clock())
    assert "contract_open" in failed(desk.order("BUY", ended, "8.00"))
    unnamed = desk.add("OPTION", "7.95", "8.05", "CALL")  # listed without a strike
    refused = desk.order("BUY", unnamed, "8.00")
    assert "contract_open" in failed(refused)
    assert desk.preview("BUY", unnamed, "8.00")["contract"] is None


def test_an_option_may_have_a_wider_gap_than_anything_else(desk: Desk) -> None:
    def spread(decision: dict[str, Any]) -> tuple[bool, str]:
        [check] = [c for c in decision["checks"] if c["check"] == "max_spread_pct"]
        return check["passed"], check["limit"]

    near = desk.order("BUY", desk.call("310", "3.50", "3.60"), "3.60")
    assert near["outcome"] == "APPROVED" and spread(near) == (True, "10")
    assert spread(desk.order("BUY", desk.call("315", "0.95", "1.05"), "1.05")) == (True, "10")
    wide = desk.order("BUY", desk.call("320", "1.40", "1.55"), "1.50")  # 10.2 percent
    assert failed(wide) == {"max_spread_pct"} and spread(wide) == (False, "10")
    future = desk.add("FUTURE", "306.00", "314.70")  # 2.8 percent
    assert spread(desk.order("BUY", future, "310.00")) == (False, "2")


def test_closing_an_option_is_never_held_back_by_the_gap(desk: Desk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.order("BUY", call, "8.00"), "8.00")
    desk.market.set_price(call, "6.00", "9.00")
    assert desk.order("SELL", call, "7.50")["outcome"] == "APPROVED"


def test_a_waiting_covered_sale_holds_its_margin_and_its_cover(desk: Desk) -> None:
    near, far = desk.call("310", "7.95", "8.05"), desk.call("320", "3.95", "4.00")
    desk.fill(desk.order("BUY", far, "4.00"), "4.00")
    before = desk.preview("BUY", desk.future, "310.00")["contract"]
    assert desk.order("SELL", near, "8.00")["outcome"] == "APPROVED"  # and it rests
    after = desk.preview("BUY", desk.future, "310.00")["contract"]
    assert D(after["margin_in_total"]["amount"]) - D(before["margin_in_total"]["amount"]) == 5000
    assert after["free_cash"] == before["free_cash"], "a sale that waits brings in nothing yet"
    assert "option_sale_covered" in failed(desk.order("SELL", near, "8.00"))
    other = desk.call("315", "5.70", "5.75")
    assert "option_sale_covered" in failed(desk.order("SELL", other, "5.70")), "the same cover"


def test_a_sale_of_shares_is_decided_as_if_there_were_no_contracts(desk: Desk) -> None:
    desk.fill(desk.order("BUY", desk.w.instrument, "100.00", "10"), "100.00")
    plain = desk.order("SELL", desk.w.instrument, "100.00", "4")
    desk.fill(desk.order("BUY", desk.future, "310.00"), "310.00")
    beside = desk.order("SELL", desk.w.instrument, "100.00", "4")
    for one in (plain, beside):
        assert one["outcome"] == "APPROVED"
    names = [[(c["check"], c["passed"]) for c in one["checks"]] for one in (plain, beside)]
    assert names[0] == names[1]


def test_only_generated_prices_and_only_a_person(desk: Desk) -> None:
    """A mandate does not see what a contract realises at its end (ADR 0071), so no bot
    trades one, and real prices of these markets stay closed (ADR 0033)."""
    by_bot = desk.w.reserve(
        instrument_id=desk.future, quantity="500", type="LIMIT", limit_price="310.00",
        bot_id=new_id("bot"), mandate_id=new_id("mandate"), strategy_version_id=new_id("strategy_version"),
    )  # fmt: skip
    assert "contract_by_person" in failed(by_bot) and by_bot["reservation"] is None
    for source in models.IntentSource:  # what is not said to be a person's is not one's
        said = desk.w.reserve(instrument_id=desk.future, quantity="500", type="LIMIT",
                              limit_price="310.00", source=source.value)  # fmt: skip
        assert ("contract_by_person" in failed(said)) is (source is not models.IntentSource.MANUAL)
    real = desk.add("FUTURE", "309.95", "310.05", data_source=models.DataSource.LICENSED)
    assert "market_eligible" in failed(desk.order("BUY", real, "310.00"))
