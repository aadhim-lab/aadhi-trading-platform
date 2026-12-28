"""Bots that buy futures and options, on the real order manager, risk service and Passport
(ADR 0080). Everything is simulated. Bots may not trade contracts yet: the tests let them."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots import contracts, worker
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_risk import expiry
from aadhi_risk.triggers import Day
from aadhi_sdk import testing

from .test_bots import MINUTE, BotWorld, Candles, _early_in_the_minute, spec_of

pytestmark = [pytest.mark.req("V3-02.03", "V3-02.04"), pytest.mark.at("AT-05", "AT-06")]
D = Decimal

ALWAYS = {"left": {"price": "close"}, "op": "GT", "right": {"value": "0"}}
AT_100 = {
    "all": [{"left": {"price": "close"}, "op": op, "right": {"value": "100"}} for op in ("GTE", "LTE")]
}  # fmt: skip
UNDER_90 = {"left": {"price": "close"}, "op": "LT", "right": {"value": "90"}}


def rules(kind: str = "CALL", entry: dict[str, Any] = ALWAYS, share: str = "5", **more: Any) -> dict[str, Any]:  # fmt: skip
    return spec_of(
        "TREND_FOLLOWING", {"entry": entry, "exit": UNDER_90, "allocation_pct": share},
        contracts={"kind": kind, "min_days": 5, "close_days": 1}, **more,
    )  # fmt: skip


class ContractCandles(Candles):
    async def contracts(self, tenant_id: str, underlying_id: str, asset_class: str) -> list[models.Instrument]:  # fmt: skip
        if self.down:
            raise Unavailable("data")
        now = self.h.clock()
        return [
            i for i in self.h.market.instruments.values()
            if i.underlying_instrument_id == underlying_id and i.asset_class.value == asset_class
            and i.expiry is not None and i.expiry > now
        ]  # fmt: skip

    async def final_settlements(self, tenant_id: str, instrument_ids: list[str]) -> dict[str, models.FinalSettlement]:  # fmt: skip
        return await self.h.market.final_settlements(tenant_id, instrument_ids) or {}


class ContractWorld(BotWorld):
    def __init__(self, harness: OmsHarness) -> None:
        super().__init__(harness)
        self.prices = self.bots.prices = ContractCandles(harness)  # type: ignore[assignment]
        self.h.market.history[self.instrument] = [Day(high=D("101"), low=D("99"), close=D("100"))] * 21  # fmt: skip
        now = harness.clock()
        self.near, self.next = now + timedelta(days=6), now + timedelta(days=30)
        self.calls = {end: self.add("CALL", end) for end in (self.near, self.next)}

    def add(self, kind: str, end: datetime, strike: str = "100", bid: str = "7.95", ask: str = "8.05") -> str:  # fmt: skip
        future = kind == "FUTURE"
        made = self.h.market.add(f"{kind[0]}{strike}-{end:%d%b}", bid=bid, ask=ask, lot_size="100")
        self.h.market.instruments[made] = self.h.market.instruments[made].model_copy(
            update={
                "asset_class": models.AssetClass("FUTURE" if future else "OPTION"), "expiry": end,
                "underlying_instrument_id": self.instrument, "calendar": "24x7",
                "listed_at": self.h.clock() - timedelta(days=30), "min_quantity": D(100),
                "option_type": None if future else models.OptionType(kind),
                "strike": None if future else D(strike),
            }
        )  # fmt: skip
        return made

    def quote(self, contract: str, price: str) -> None:
        self.h.market.set_price(contract, str(D(price) - D("0.05")), str(D(price) + D("0.05")))

    def minute(self, bot_id: str, close: str = "100", **prices: str) -> str:
        """One more minute: a candle of the underlying and of every contract, then a pass."""
        self.bar(close)
        start = self.prices.series[self.instrument][-1].start
        for contract, listed in self.h.market.instruments.items():
            if listed.underlying_instrument_id != self.instrument:
                continue
            bid, ask = self.h.market.prices[contract]
            middle = (bid + ask) / 2
            self.prices.series.setdefault(contract, []).append(
                models.Candle.model_validate(
                    {"start": start, "open": middle, "high": middle, "low": middle, "close": middle, "volume": "100000"}
                )
            )  # fmt: skip
        return self.tick(bot_id)

    def held(self, bot_id: str) -> dict[str, str]:
        return {h["instrument_id"]: h["quantity"] for h in self.get(bot_id)["holdings"]}

    def final(self, contract: str, price: str) -> None:
        listed = self.h.market.instruments[contract]
        assert listed.expiry is not None
        self.h.market.finals[contract] = models.FinalSettlement.model_validate(
            {
                "instrument_id": contract, "trading_date": listed.expiry.date().isoformat(),
                "settled_at": listed.expiry.isoformat(), "price": price, "currency": "INR",
                "underlying_price": "100", "data_source": "SYNTHETIC", "simulated": True,
            }
        )  # fmt: skip

    def permission_result(self, mandate_id: str) -> Decimal:
        async def read() -> Decimal:
            async with self.h.risk.db.tenant(self.tenant) as conn:
                row = await (await conn.execute("SELECT realized_pnl FROM mandates WHERE mandate_id = %s", [mandate_id])).fetchone()  # fmt: skip
            assert row is not None
            return D(row["realized_pnl"])

        return asyncio.run(read())

    def said(self, bot_id: str) -> list[str]:
        return [r["summary"] for r in self.runs(bot_id)]


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[ContractWorld]:  # fmt: skip
    harness = OmsHarness(database)
    _early_in_the_minute(harness)
    made = ContractWorld(harness)
    yield made
    made.h.rows(made.tenant, "UPDATE bots SET state = 'STOPPED', book = jsonb_set(jsonb_set(book, '{working}', '{}'), '{contracts}', '{}') RETURNING bot_id")  # fmt: skip
    harness.close()


def bought(world: ContractWorld, **changes: Any) -> str:
    """A running bot that holds the nearest call."""
    bot_id = str(world.started(rules(**changes))["bot_id"])
    assert world.minute(bot_id) == "ORDERED"
    world.minute(bot_id)
    assert world.held(bot_id) == {world.calls[world.near]: "600"}
    return bot_id


def test_the_contract_and_the_reason_are_on_record_before_the_order(world: ContractWorld) -> None:
    bot_id = bought(world)
    (order,) = world.orders(bot_id)
    assert (
        order["intent"]["instrument_id"] == world.calls[world.near] and order["state"] == "FILLED"
    )
    planned = next(r for r in world.runs(bot_id) if r["plan"] and r["plan"]["orders"])
    assert "the strike nearest to the price" in planned["plan"]["orders"][0]["reason"]
    assert "Chosen:" in planned["summary"]
    candidate = next(p for kind, p in world.h.timeline(world.tenant, order["decision_id"]) if kind == "CANDIDATE_ADMITTED")  # fmt: skip
    assert candidate["instrument_ids"] == [order["intent"]["instrument_id"]]


def test_the_next_contract_is_bought_only_after_the_old_one_is_sold(world: ContractWorld) -> None:
    bot_id = bought(world)
    world.h.clock.advance(days=5, minutes=10)
    assert world.minute(bot_id) == "ORDERED"
    sides = [(o["intent"]["side"], o["intent"]["instrument_id"]) for o in world.orders(bot_id)]
    assert sides == [("BUY", world.calls[world.near]), ("SELL", world.calls[world.near])]
    assert world.minute(bot_id) == "ORDERED"
    world.minute(bot_id)
    assert list(world.held(bot_id)) == [world.calls[world.next]]


def test_a_sale_whose_end_is_unknown_holds_everything_up(
    world: ContractWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot_id = bought(world)
    told = world.h.oms.get

    async def unknown(tenant_id: str, order_id: str) -> Any:
        """The venue has not said what became of the sale."""
        order = await told(tenant_id, order_id)
        if order is None or order.intent.side.value != "SELL":
            return order
        return order.model_copy(update={"state": type(order.state)("UNKNOWN"), "fills": []})

    monkeypatch.setattr(world.h.oms, "get", unknown)
    world.h.clock.advance(days=5, minutes=10)
    world.minute(bot_id)
    world.minute(bot_id)
    world.minute(bot_id)
    assert len(world.orders(bot_id)) == 2, "no second sale and no purchase"
    world.final(world.calls[world.near], "3")
    world.h.clock.advance(days=1)
    world.minute(bot_id)
    assert contracts.WAITS_FOR_THE_END in world.said(bot_id)
    assert world.held(bot_id) and len(world.orders(bot_id)) == 2
    monkeypatch.setattr(world.h.oms, "get", told)  # now it is known: the sale was filled
    world.minute(bot_id)
    assert not any("has ended and was settled" in s for s in world.said(bot_id)), (
        "sold, not settled"
    )
    world.minute(bot_id)
    assert list(world.held(bot_id)) == [world.calls[world.next]]


def test_the_end_of_a_contract_is_booked_once_and_nothing_is_bought_before(world: ContractWorld) -> None:  # fmt: skip
    world.add("CALL", world.next, strike="105", bid="3.95", ask="4.05")
    bot_id = bought(world, entry=AT_100)
    cash = D(world.get(bot_id)["cash"]["amount"])
    world.h.clock.advance(days=7)  # the bot was not looked at while the contract could be sold
    world.minute(bot_id)
    world.minute(bot_id)
    assert len(world.orders(bot_id)) == 1 and world.said(bot_id).count(contracts.WAITS_FOR_THE_END) == 1  # fmt: skip
    world.final(world.calls[world.near], "3")
    asyncio.run(expiry.settle(world.h.risk.risk, world.tenant))
    world.minute(bot_id, "101")
    assert sum("has ended and was settled at 3 INR" in s for s in world.said(bot_id)) == 1
    # 600 units at 3, less 0.15% tax on their value.
    (row,) = world.h.rows(world.tenant, "SELECT book FROM bots WHERE bot_id = %s", bot_id)
    assert D(row["book"]["realised"]) == cash + D("1797.30") - 100000
    world.minute(bot_id, "101")
    assert len([s for s in world.said(bot_id) if "has ended and was settled" in s]) == 1
    assert list(world.held(bot_id)) == [world.calls[world.next]], (
        "it goes on, although the entry rule does not hold at 101"
    )


def test_a_worthless_end_costs_the_whole_premium_in_the_book_and_in_the_permission(world: ContractWorld) -> None:  # fmt: skip
    bot_id = bought(world, entry=AT_100)
    world.act(bot_id, "pause")
    cash = D(world.get(bot_id)["cash"]["amount"])
    world.h.clock.advance(days=7)
    world.final(world.calls[world.near], "0")
    asyncio.run(worker.pump(world.bots))
    asyncio.run(worker.pump(world.bots))
    bot = world.get(bot_id)
    assert bot["state"] == "PAUSED" and bot["holdings"] == []
    assert D(bot["cash"]["amount"]) == cash and D(bot["realized_pnl"]["amount"]) == cash - 100000
    assert sum("ended worthless" in s for s in world.said(bot_id)) == 1
    asyncio.run(expiry.settle(world.h.risk.risk, world.tenant))
    assert world.permission_result(bot["mandate_id"]) == -4830, "600 at 8.05, before charges"


def test_a_bot_that_stops_says_which_contract_it_leaves_behind(world: ContractWorld) -> None:
    bot_id = bought(world)
    stopped = world.act(bot_id, "stop")
    assert "It still holds C100" in stopped["state_reason"]
    assert "settled in cash at its end" in stopped["state_reason"]
    world.h.clock.advance(days=7)
    world.final(world.calls[world.near], "3")
    asyncio.run(worker.pump(world.bots))
    after = world.get(bot_id)
    assert after["state"] == "STOPPED" and after["holdings"] == []
    assert "still holds" not in (after["state_reason"] or ""), "it holds nothing any more"


@pytest.mark.parametrize(
    ("sold", "price", "counted"),
    [("600", "100", 0), ("200", "100", 400), ("600", "3", 600)],
    ids=["all sold, no gain", "part sold, gain on the rest", "a loss counts in full"],
)
def test_no_gain_is_booked_on_units_a_person_sold(
    world: ContractWorld, sold: str, price: str, counted: int
) -> None:
    bot_id = bought(world, entry=AT_100)
    world.act(bot_id, "pause")
    call = world.calls[world.near]
    paid = 100000 - D(world.get(bot_id)["cash"]["amount"])
    order = world.h.request(world.account, call, side="SELL", quantity=sold, limit_price="7.90")
    placed = world.client.post("/v1/orders", json=order, headers=world.trader | world.h.key())
    assert placed.status_code == 202, placed.text
    world.h.pump()
    world.h.clock.advance(days=7)
    world.final(call, price)
    asyncio.run(worker.pump(world.bots))
    bot = world.get(bot_id)
    value = counted * D(price)
    left = (value * (1 - D("0.0015"))).quantize(D("0.01")) - (paid * counted / 600)
    assert abs(D(bot["realized_pnl"]["amount"]) - left) <= D("0.01")
    assert any("sold by hand" in s for s in world.said(bot_id)) == (price == "100")
    asyncio.run(expiry.settle(world.h.risk.risk, world.tenant))
    assert world.permission_result(bot["mandate_id"]) == counted * (D(price) - D("8.05"))


def test_no_price_two_sources_agree_on_means_no_purchase(world: ContractWorld) -> None:
    bot_id = str(world.started(rules())["bot_id"])
    call = world.calls[world.near]
    world.bar("100")
    start = world.prices.series[world.instrument][-1].start
    world.prices.series[call] = [
        models.Candle.model_validate({"start": start, "open": "4", "high": "4", "low": "4", "close": "4", "volume": "1"})
    ]  # fmt: skip
    world.tick(bot_id)
    assert world.orders(bot_id) == []
    assert any("far apart" in s for s in world.said(bot_id))
    world.bar("100")
    world.tick(bot_id)
    assert world.orders(bot_id) == [] and any("has no price now" in s for s in world.said(bot_id))


def test_outside_the_listed_strikes_nothing_is_bought_and_it_says_why(world: ContractWorld) -> None:
    bot_id = str(world.started(rules())["bot_id"])
    world.minute(bot_id, "104")
    assert world.orders(bot_id) == []
    assert any("left the strikes" in s for s in world.said(bot_id))


def test_a_stop_rests_in_the_contract_at_the_contracts_price(world: ContractWorld) -> None:
    bot_id = bought(world, entry=AT_100, risk={"stop_loss_pct": "30"})
    stop = world.orders(bot_id)[-1]
    assert (stop["intent"]["type"], stop["intent"]["instrument_id"]) == (
        "STOP",
        world.calls[world.near],
    )
    assert D("5.5") < D(stop["intent"]["stop_price"]) < D("5.8")
    world.quote(world.calls[world.near], "5")
    world.h.pump()
    world.minute(bot_id, "99")
    assert world.held(bot_id) == {}


def test_a_split_of_the_underlying_stops_a_bot_with_a_contract(world: ContractWorld) -> None:
    bot_id = bought(world)
    world.prices.splits[world.instrument] = [(world.h.clock() - MINUTE, D(2))]
    world.minute(bot_id)
    assert world.get(bot_id)["state"] == "HALTED"


def test_a_bot_is_not_given_more_than_its_permission_may_lose(world: ContractWorld) -> None:
    refused = world.create(rules(share="50"), expect=422)
    assert "An option can lose all that is paid for it" in refused["detail"]
    for contract in world.calls.values():
        del world.h.market.instruments[contract]
    assert "no simulated futures or options" in world.create(rules(), expect=422)["detail"]


def test_a_future_is_bought_too(world: ContractWorld) -> None:
    future = world.add("FUTURE", world.near, bid="99.95", ask="100.05")
    bot_id = str(world.started(rules("FUTURE", share="15"))["bot_id"])
    world.minute(bot_id)
    world.minute(bot_id)
    assert world.held(bot_id) == {future: "100"}


@pytest.mark.parametrize("kind", ["FUTURE", "CALL"])
def test_the_switch_ends_new_bots_for_contracts(
    world: ContractWorld, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(contracts, "BOTS_MAY_TRADE_CONTRACTS", False)
    assert contracts.NOT_YET in str(world.create(rules(kind), expect=422))


def test_an_instrument_without_contracts_is_refused(world: ContractWorld) -> None:
    for made in world.calls.values():
        del world.h.market.instruments[made]
    assert "no simulated futures or options" in str(world.create(rules(), expect=422))


def test_a_new_bot_says_it_can_hold_less_than_its_test(world: ContractWorld) -> None:
    bot_id = str(world.create(rules())["bot_id"])
    assert any("far less than its test" in s for s in world.said(bot_id))


def test_no_more_is_bought_than_is_on_offer(world: ContractWorld) -> None:
    """Risk refuses an order for more than the quote shows, so a richer bot would buy nothing."""
    world.h.market.liquidity[world.calls[world.near]] = {"bid_size": "300", "ask_size": "300"}
    bot_id = str(world.started(rules())["bot_id"])
    world.minute(bot_id)
    world.minute(bot_id)
    assert world.held(bot_id) == {world.calls[world.near]: "300"}
    assert any("Only 300 units were on offer" in s for s in world.said(bot_id))
