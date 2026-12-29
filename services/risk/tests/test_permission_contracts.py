"""What a permission (mandate) counts of the futures and options bought under it (ADR 0080).
Everything here is simulated. Bots may not order contracts yet: the tests let them."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk import engine, expiry
from aadhi_sdk.ids import new_id

from .conftest import World, failed
from .test_contract_orders import Desk

pytestmark = [
    pytest.mark.req("V3-02.03", "V3-02.04", "V3-11.03"),
    pytest.mark.at("AT-03", "AT-06"),
]
D = Decimal


class BotDesk(Desk):
    """The same desk, with a bot that has a permission for the underlying alone."""

    def __init__(self, world: World, *, capital: str = "400000", loss: str = "10000") -> None:
        super().__init__(world)
        self.version, self.bot = new_id("strategy_version"), new_id("bot")
        self.mandate = self.permit([self.under], capital, loss)

    def permit(self, instruments: list[str], capital: str, loss: str) -> str:
        made = self.w.client.post(
            "/v1/mandates", headers=self.w.trader | self.w.key(),
            json={
                "account_id": self.w.account, "strategy_version_ids": [self.version],
                "instrument_ids": instruments, "mode": "PAPER",
                "max_capital": {"amount": capital, "currency": "INR"},
                "max_loss": {"amount": loss, "currency": "INR"},
                "expires_at": (self.w.h.clock() + timedelta(days=90)).isoformat(),
            },
        )  # fmt: skip
        assert made.status_code == 201, made.text
        mandate = str(made.json()["mandate_id"])
        done = self.w.client.post(f"/v1/mandates/{mandate}/approve", headers=self.w.officer | self.w.key())  # fmt: skip
        assert done.status_code == 200, done.text
        return mandate

    def by_bot(self, side: str, instrument: str, price: str, quantity: str = "500", **more: Any) -> dict[str, Any]:  # fmt: skip
        return self.w.reserve(
            instrument_id=instrument, side=side, quantity=quantity, type="LIMIT", limit_price=price,
            **({"source": "BOT", "bot_id": self.bot, "mandate_id": self.mandate,
                "strategy_version_id": self.version} | more),
        )  # fmt: skip

    def result(self) -> Decimal:
        rows = self.w.sql("SELECT realized_pnl FROM mandates WHERE mandate_id = %s", [self.mandate])
        return D(rows[0][0])

    def end(self, contract: str, price: str) -> None:
        """The contract ends and the data service states its final price."""
        self.w.h.clock.advance(days=21)
        self.market.finals[contract] = models.FinalSettlement.model_validate(
            {
                "instrument_id": contract, "trading_date": self.expiry.date().isoformat(),
                "settled_at": self.expiry.isoformat(), "price": price, "currency": "INR",
                "underlying_price": "310", "data_source": "SYNTHETIC", "simulated": True,
            }
        )  # fmt: skip

    def settle(self) -> None:
        asyncio.run(expiry.settle(self.w.h.risk, self.w.tenant))


@pytest.fixture
def desk(world: World) -> BotDesk:
    return BotDesk(world)


def test_a_permission_for_an_instrument_covers_the_contracts_on_it_and_no_others(desk: BotDesk) -> None:  # fmt: skip
    assert desk.by_bot("BUY", desk.future, "310.00")["outcome"] == "APPROVED"
    call = desk.call("310", "7.95", "8.05")
    assert desk.by_bot("BUY", call, "8.00")["outcome"] == "APPROVED"
    other = desk.market.add("OTHER", bid="309.95", ask="310.05")
    foreign = desk.call("310", "7.95", "8.05", underlying_instrument_id=other)
    assert "mandate_scope" in failed(desk.by_bot("BUY", foreign, "8.00"))


@pytest.mark.parametrize("missing", ["bot_id", "mandate_id", "strategy_version_id"])
def test_an_order_of_a_bot_names_all_that_acts(desk: BotDesk, missing: str) -> None:
    assert "contract_by_person" in failed(desk.by_bot("BUY", desk.future, "310.00", **{missing: None}))  # fmt: skip


def test_no_other_machine_orders_contracts(desk: BotDesk) -> None:
    for source in ("AI_ASSISTED", "REBALANCE"):
        assert "contract_by_person" in failed(desk.by_bot("BUY", desk.future, "310.00", source=source))  # fmt: skip


def test_every_open_premium_counts_as_lost(desk: BotDesk) -> None:
    """The permission may lose 10,000. Each option costs 4,000, and any of them can end at
    nothing, so there is room for two, whether the first is waiting or bought."""
    call, put = desk.call("310", "7.95", "8.05"), desk.add("OPTION", "7.95", "8.05", "PUT", "310")
    first = desk.by_bot("BUY", call, "8.00")
    assert desk.by_bot("BUY", put, "8.00")["outcome"] == "APPROVED"
    assert "mandate_options_at_zero" in failed(desk.by_bot("BUY", call, "8.00"))
    desk.fill(first, "8.00")
    assert "mandate_options_at_zero" in failed(desk.by_bot("BUY", call, "8.00"))
    assert desk.by_bot("SELL", call, "8.00")["outcome"] == "APPROVED", "a way out stays open"


def test_an_option_that_ends_worthless_uses_up_the_loss_in_full_and_once(desk: BotDesk) -> None:
    desk.expiry = desk.w.h.clock() + timedelta(days=20)
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.end(call, "0")
    desk.expiry += timedelta(days=60)
    later = desk.call("310", "7.95", "8.05")
    assert "mandate_contracts_settled" in failed(desk.by_bot("BUY", later, "8.00")), "not counted yet"  # fmt: skip
    desk.settle()
    assert desk.result() == -4000
    desk.settle()
    assert desk.result() == -4000
    assert "mandate_contracts_settled" not in failed(desk.by_bot("BUY", later, "8.00"))
    dear = desk.call("300", "12.95", "13.05")
    assert "mandate_options_at_zero" in failed(desk.by_bot("BUY", dear, "13.00")), "4,000 are gone"


def test_a_futures_loss_at_its_end_ends_the_buying(desk: BotDesk) -> None:
    desk.fill(desk.by_bot("BUY", desk.future, "310.00"), "310.00")
    desk.end(desk.future, "285")
    desk.settle()
    assert desk.result() == -12500
    desk.expiry += timedelta(days=60)
    later = desk.add("FUTURE", "309.95", "310.05")
    assert "mandate_max_loss" in failed(desk.by_bot("BUY", later, "310.00"))


def test_a_persons_part_of_the_same_contract_is_not_the_bots(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.market.set_price(call, "9.95", "10.05")
    desk.fill(desk.order("BUY", call, "10.00"), "10.00")
    desk.fill(desk.by_bot("SELL", call, "10.00"), "10.00")
    assert desk.result() == 1000, "from its own price of 8, not from the account's average of 9"
    desk.end(call, "0")
    desk.settle()
    assert desk.result() == 1000, "what is left is the person's"


def test_a_loss_counts_also_when_a_person_sold_the_position(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.fill(desk.order("SELL", call, "8.00"), "8.00")
    desk.end(call, "0")
    desk.settle()
    assert desk.result() == -4000


def test_a_bot_never_sells_an_option_it_did_not_buy(desk: BotDesk) -> None:
    near, far = desk.call("310", "7.95", "8.05"), desk.call("320", "3.95", "4.05")
    desk.fill(desk.by_bot("BUY", far, "4.00"), "4.00")
    sold = desk.by_bot("SELL", near, "8.00")
    assert "mandate_only_buys" in failed(sold), "a person may, against the cover; a bot may not"


def test_contracts_on_an_instrument_share_the_capital_of_the_permission(world: World) -> None:  # fmt: skip
    desk = BotDesk(world, capital="160000", loss="50000")
    desk.fill(desk.by_bot("BUY", desk.future, "310.00"), "310.00")
    assert "mandate_max_capital" in failed(desk.by_bot("BUY", desk.call("310", "20.00", "20.10"), "20.05"))  # fmt: skip


def test_only_a_person_and_a_bot_may_order_a_contract(world: World) -> None:
    assert frozenset({models.IntentSource.MANUAL, models.IntentSource.BOT}) == engine.CONTRACT_SOURCES  # fmt: skip
    desk = BotDesk(world)
    assert desk.by_bot("BUY", desk.call("310", "7.95", "8.05"), "8.00")["outcome"] == "APPROVED"


def test_a_bot_does_not_sell_what_only_a_person_holds(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.order("BUY", call, "8.00", "1000"), "8.00")
    assert "mandate_only_buys" in failed(desk.by_bot("SELL", call, "8.00"))
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    assert "mandate_only_buys" in failed(desk.by_bot("SELL", call, "8.00", "1000")), "500 are its own"  # fmt: skip
    assert desk.by_bot("SELL", call, "8.00")["outcome"] == "APPROVED"
    assert "mandate_only_buys" in failed(desk.by_bot("SELL", call, "8.00")), "they are being sold"


def test_buying_back_a_persons_sold_option_is_no_way_out_for_a_bot(desk: BotDesk) -> None:
    near, far = desk.call("310", "7.95", "8.05"), desk.call("320", "3.95", "4.05")
    desk.fill(desk.order("BUY", far, "4.00", "5000"), "4.00")
    desk.fill(desk.order("SELL", near, "8.00", "5000"), "8.00")
    bought = desk.by_bot("BUY", near, "8.00", "5000")
    assert "mandate_options_at_zero" in failed(bought), (
        "40,000 on a permission that may lose 10,000"
    )
    desk.w.sql("UPDATE mandates SET expires_at = %s WHERE mandate_id = %s RETURNING mandate_id", [desk.w.h.clock(), desk.mandate])  # fmt: skip
    assert "mandate_not_expired" in failed(desk.by_bot("BUY", near, "8.00"))


def test_past_its_end_a_permission_still_covers_the_sale_of_its_own_contract(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.w.sql("UPDATE mandates SET expires_at = %s WHERE mandate_id = %s RETURNING mandate_id", [desk.w.h.clock(), desk.mandate])  # fmt: skip
    sale = desk.by_bot("SELL", call, "8.00")
    assert sale["outcome"] == "APPROVED", failed(sale)
    held = sale["reservation"]["reservation_id"]
    confirmed = desk.w.step(held, "confirm", intent_hash=sale["intent_hash"])
    assert confirmed.status_code == 200, confirmed.text


def test_shares_and_contracts_use_the_same_capital_in_any_order(world: World) -> None:  # fmt: skip
    desk = BotDesk(world, capital="160000", loss="50000")
    desk.fill(desk.by_bot("BUY", desk.future, "310.00"), "310.00")
    assert "mandate_max_capital" in failed(desk.by_bot("BUY", desk.under, "310.00", "100"))


def test_nothing_at_all_is_opened_while_an_end_is_not_counted(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.end(call, "0")
    assert "mandate_contracts_settled" in failed(desk.by_bot("BUY", desk.under, "310.00", "10"))
    desk.settle()
    assert desk.by_bot("BUY", desk.under, "310.00", "10")["outcome"] == "APPROVED"


def test_an_open_option_leaves_less_to_lose_for_everything_else(world: World) -> None:  # fmt: skip
    desk = BotDesk(world, loss="4000")
    desk.fill(desk.by_bot("BUY", desk.call("310", "7.95", "8.05"), "8.00"), "8.00")
    assert "mandate_max_loss" in failed(desk.by_bot("BUY", desk.under, "310.00", "10"))


def test_a_gain_nobody_made_does_not_widen_the_permission(desk: BotDesk) -> None:
    """The person sold the bot's units by hand at 8. That the contract ended at 100 is nobody's."""
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.fill(desk.order("SELL", call, "8.00"), "8.00")
    desk.end(call, "100")
    desk.settle()
    assert desk.result() == 0


def test_a_gain_the_bot_made_counts(desk: BotDesk) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.end(call, "12")
    desk.settle()
    assert desk.result() == 2000


def test_a_sale_reported_after_the_end_was_counted_corrects_the_result(desk: BotDesk) -> None:
    """Bought at 8 and sold at 10, which is heard of only after the end at 12 was counted."""
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    late = desk.by_bot("SELL", call, "8.00")
    desk.end(call, "12")
    desk.settle()
    assert desk.result() == 2000
    desk.fill(late, "10.00")
    desk.settle()
    assert desk.result() == 1000


def test_switched_off_a_bot_may_still_sell_what_it_holds_and_nothing_else(
    desk: BotDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = desk.call("310", "7.95", "8.05")
    desk.fill(desk.by_bot("BUY", call, "8.00"), "8.00")
    desk.fill(desk.order("BUY", call, "8.00"), "8.00")
    monkeypatch.setattr(engine, "CONTRACT_SOURCES", frozenset({models.IntentSource.MANUAL}))
    assert "contract_by_person" in failed(desk.by_bot("BUY", call, "8.00"))
    assert "contract_by_person" in failed(desk.by_bot("SELL", call, "8.00", "1000")), "500 are a person's"  # fmt: skip
    assert "contract_by_person" in failed(desk.by_bot("SELL", call, "8.00", source="AI_ASSISTED"))
    assert desk.by_bot("SELL", call, "8.00")["outcome"] == "APPROVED"
