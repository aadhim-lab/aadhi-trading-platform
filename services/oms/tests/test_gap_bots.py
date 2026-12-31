"""Price gap bots on the real order manager, risk service and Passport (ADR 0094)."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_sdk import testing

from .test_bots import BotWorld, _early_in_the_minute, spec_of

pytestmark = [pytest.mark.req("V3-22.06", "V3-09.13"), pytest.mark.at("AT-05", "AT-06")]
D = Decimal
GAPS = spec_of("ARBITRAGE", {"stock_pct": "50", "trade_pct": "10", "min_net_pct": "0.1"}, risk={"stop_loss_pct": "10"})  # fmt: skip


class GapWorld(BotWorld):
    """One share on two simulated exchanges."""

    def __init__(self, harness: OmsHarness) -> None:
        super().__init__(harness)
        self.here = self.list("SIMBANK", "SIM")
        self.there = self.list("SIMBANK", "SIM2")
        self.calm()

    def list(self, symbol: str, venue: str, **changes: Any) -> str:
        market = self.h.market
        name: str = market.add(symbol)
        market.instruments[name] = market.instruments[name].model_copy(update={"venue": venue, **changes})  # fmt: skip
        market.liquidity[name] = {"bid_size": "1000", "ask_size": "1000"}
        return name

    def calm(self) -> None:
        for name in (self.here, self.there):
            self.h.market.set_price(name, "99.95", "100.05")

    def gap(self) -> None:
        """Three percent dearer on the second exchange."""
        self.h.market.set_price(self.there, "102.95", "103.05")

    def look(self, bot_id: str, seconds: int = 15) -> str:
        self.h.clock.advance(seconds=seconds)
        return self.tick(bot_id)

    def bot(self, **changes: Any) -> str:
        """A running bot that has bought its first holdings."""
        bot_id: str = self.started(GAPS, instrument_ids=[self.here, self.there], **changes)["bot_id"]  # fmt: skip
        assert self.look(bot_id) == "ORDERED"
        assert self.look(bot_id) == "IDLE"
        return bot_id

    def held(self, bot_id: str) -> dict[str, Decimal]:
        return {h["instrument_id"]: D(h["quantity"]) for h in self.get(bot_id)["holdings"]}


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[GapWorld]:
    harness = OmsHarness(database)
    _early_in_the_minute(harness)
    made = GapWorld(harness)
    yield made
    made.h.rows(made.tenant, "UPDATE bots SET state = 'STOPPED', book = jsonb_set(book, '{working}', '{}') RETURNING bot_id")  # fmt: skip


def test_it_buys_where_it_is_cheaper_and_sells_as_much_where_it_is_dearer(world: GapWorld) -> None:
    bot_id = world.bot()
    before = world.held(bot_id)
    assert before == {world.here: 249, world.there: 249}  # half the money, on both exchanges
    world.gap()
    assert world.look(bot_id) == "IDLE"  # seen once
    assert world.look(bot_id) == "ORDERED"
    buy, sell = world.orders(bot_id)[-2:]
    assert (buy["intent"]["side"], buy["intent"]["instrument_id"]) == ("BUY", world.here)
    assert (sell["intent"]["side"], sell["intent"]["instrument_id"]) == ("SELL", world.there)
    assert buy["filled_quantity"] == sell["filled_quantity"] == 99  # a tenth of the money
    assert {o["intent"]["time_in_force"] for o in (buy, sell)} == {"IOC"}
    assert world.held(bot_id) == {world.here: 249 + 99, world.there: 249 - 99}

    world.calm()
    world.look(bot_id)
    bot = world.get(bot_id)
    told = bot["price_gaps"]
    assert (told["trades"], told["failed_sales"], told["gaps_seen"]) == (1, 0, 1)
    assert told["simulated"] and "made by us" in told["statement"]
    # What it brought is worked out with the charges of a real broker, not of the venue.
    gross = 99 * (D("102.95") - D("100.05"))
    assert 0 < D(told["result_after_real_costs"]["amount"]) < gross
    assert all(way["simulated"] and way["reason"] for way in told["routes"])


def test_each_order_has_its_own_risk_decision_and_signed_record(world: GapWorld) -> None:
    bot_id = world.bot()
    world.gap()
    world.look(bot_id)
    world.look(bot_id)
    for order in world.orders(bot_id):
        kinds = [kind for kind, _ in world.h.timeline(world.tenant, order["intent"]["decision_id"])]
        assert kinds[0] == "CANDIDATE_ADMITTED"
        assert "RISK_DECIDED" in kinds
        assert order["risk_decision_id"]


def test_a_gap_that_is_gone_at_the_second_look_is_left(world: GapWorld) -> None:
    bot_id = world.bot()
    count = len(world.orders(bot_id))
    world.gap()
    world.look(bot_id)
    assert "next look" in next(r["reason"] for r in world.get(bot_id)["price_gaps"]["routes"] if r["pays"])  # fmt: skip
    world.calm()
    world.look(bot_id)
    assert len(world.orders(bot_id)) == count
    assert world.get(bot_id)["price_gaps"]["gaps_gone"] == 1


def test_a_gap_smaller_than_the_costs_is_left(world: GapWorld) -> None:
    bot_id = world.bot()
    count = len(world.orders(bot_id))
    world.h.market.set_price(world.there, "100.20", "100.30")  # 0.15 percent
    for _ in range(3):
        assert world.look(bot_id) == "IDLE"
    assert len(world.orders(bot_id)) == count
    best = world.get(bot_id)["price_gaps"]["routes"][0]
    assert D(best["gap_pct"]) > 0 > D(best["net_pct"])


def test_the_sale_is_only_as_large_as_the_purchase_that_filled(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    world.gap()
    world.look(bot_id)
    # Between the decision and the order most of what was on offer is taken by others.
    real = world.bots._plan

    def then_thin(*args: Any, **kwargs: Any) -> Any:
        plan = real(*args, **kwargs)
        monkeypatch.setattr(world.h.venue, "_quotes", _thin(world, "40"))
        return plan

    monkeypatch.setattr(world.bots, "_plan", then_thin)
    world.look(bot_id)
    buy, sell = world.orders(bot_id)[-2:]
    assert buy["filled_quantity"] == 40
    assert D(sell["intent"]["quantity"]) == sell["filled_quantity"] == 40


def _thin(world: GapWorld, size: str, *, no_bid_above: str | None = None) -> Any:
    async def quotes(tenant: str, instrument_id: str) -> models.Quote:
        found = (await world.h.market.quotes(tenant, [instrument_id]))[instrument_id]
        changes: dict[str, Any] = {"ask_size": D(size)}
        if no_bid_above is not None:
            changes["bid"] = min(found.bid, D(no_bid_above))
        return found.model_copy(update=changes)

    return quotes


def test_when_the_sale_fails_the_rest_is_sold_next_and_it_waits_longer(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    before = sum(world.held(bot_id).values())
    world.gap()
    world.look(bot_id)
    real = world.h.venue._quotes
    monkeypatch.setattr(world.h.venue, "_quotes", _thin(world, "1000", no_bid_above="99.95"))
    world.look(bot_id)  # the purchase fills and the dearer price has gone
    assert sum(world.held(bot_id).values()) == before + 99
    monkeypatch.setattr(world.h.venue, "_quotes", real)
    world.calm()
    assert world.look(bot_id) == "ORDERED"
    assert sum(world.held(bot_id).values()) == before
    world.look(bot_id)
    told = world.get(bot_id)["price_gaps"]
    assert (told["trades"], told["failed_sales"]) == (1, 1)
    assert D(told["result_after_real_costs"]["amount"]) < 0  # said as it is
    assert D(told["asked_pct"]) > D("0.1")  # and it asks for more from now on
    count = len(world.orders(bot_id))
    world.gap()
    world.look(bot_id)
    assert "than the bot asks for" in world.get(bot_id)["price_gaps"]["routes"][0]["reason"]
    world.h.market.set_price(world.there, "108.95", "109.05")  # wide enough for the higher bar
    for _ in range(3):
        world.look(bot_id)
    assert len(world.orders(bot_id)) == count
    assert "Left alone" in world.get(bot_id)["price_gaps"]["routes"][0]["reason"]
    world.look(bot_id, seconds=600)
    world.look(bot_id)
    assert len(world.orders(bot_id)) == count + 2


def test_a_purchase_that_does_not_fill_is_followed_by_no_sale(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    held = world.held(bot_id)
    world.gap()
    world.look(bot_id)
    real = world.bots._plan

    def then_dearer(*args: Any, **kwargs: Any) -> Any:
        plan = real(*args, **kwargs)
        world.h.market.set_price(world.here, "102.95", "103.05")
        return plan

    monkeypatch.setattr(world.bots, "_plan", then_dearer)
    world.look(bot_id)
    assert world.held(bot_id) == held
    assert world.orders(bot_id)[-1]["intent"]["side"] == "BUY"
    assert "nothing was sold" in world.get(bot_id)["recent_activity"][0]["summary"]
    world.look(bot_id)
    assert world.get(bot_id)["price_gaps"]["trades"] == 0


def test_a_pass_cut_off_between_the_two_orders_sells_what_was_bought_once(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    world.gap()
    world.look(bot_id)
    real, calls = world.h.oms.create, []

    async def dies(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise Unavailable("the process ended here")
        return await real(*args, **kwargs)

    monkeypatch.setattr(world.h.oms, "create", dies)
    world.look(bot_id)
    monkeypatch.setattr(world.h.oms, "create", real)
    world.look(bot_id)
    assert world.held(bot_id) == {world.here: 249 + 99, world.there: 249 - 99}
    assert len(world.orders(bot_id)) == 4


def test_the_stop_sells_everything_and_ends_the_bot(world: GapWorld) -> None:
    bot_id = world.bot()
    for name in (world.here, world.there):
        world.h.market.set_price(name, "75.00", "75.10")  # half the money lost a quarter
    assert world.look(bot_id) == "ORDERED"
    assert world.look(bot_id) == "HALTED"
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and "lost 10%" in bot["state_reason"]


def _stale(world: GapWorld, monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    real = type(world.h.market).quotes.__get__(world.h.market)

    async def quotes(tenant: str, instrument_ids: list[str]) -> dict[str, models.Quote]:
        found = await real(tenant, instrument_ids)
        return {i: q.model_copy(update={"stale": i in names}) for i, q in found.items()}

    monkeypatch.setattr(world.h.market, "quotes", quotes)


def test_the_stop_works_while_one_exchange_has_no_usable_price(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    for name in (world.here, world.there):
        world.h.market.set_price(name, "60.00", "60.10")
    _stale(world, monkeypatch, world.there)
    assert world.look(bot_id) == "ORDERED"
    assert set(world.held(bot_id)) == {world.there}  # sold where there is a price
    count = len(world.orders(bot_id))
    world.look(bot_id)
    bot = world.get(bot_id)
    assert bot["state"] == "RUNNING" and len(world.orders(bot_id)) == count
    assert "still has to sell SIMBANK" in bot["price_gaps"]["stop_note"]
    _stale(world, monkeypatch)
    assert world.look(bot_id) == "ORDERED"
    assert world.look(bot_id) == "HALTED"
    assert world.get(bot_id)["holdings"] == []


def test_it_says_when_the_stop_cannot_be_checked_and_buys_nothing(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    extra = [world.list("SIMTECH", "SIM"), world.list("SIMTECH", "SIM2")]
    for name in extra:
        world.h.market.set_price(name, "99.95", "100.05")
    bot_id = world.started(GAPS, instrument_ids=[world.here, world.there, *extra])["bot_id"]
    world.look(bot_id)
    world.look(bot_id)
    count = len(world.orders(bot_id))
    _stale(world, monkeypatch, world.here, world.there)
    world.h.market.set_price(extra[1], "102.95", "103.05")  # a gap that would pay
    for _ in range(3):
        assert world.look(bot_id) == "IDLE"
    bot = world.get(bot_id)
    assert len(world.orders(bot_id)) == count
    assert "cannot be checked now, because SIMBANK" in bot["price_gaps"]["stop_note"]
    assert "stop cannot be checked" in bot["price_gaps"]["routes"][0]["reason"]
    said = [a for a in bot["recent_activity"] if "The stop cannot be checked now" in a["summary"]]
    assert len(said) == 1  # said when it begins, not at every look
    _stale(world, monkeypatch)
    world.look(bot_id)
    assert world.get(bot_id)["price_gaps"]["stop_note"] is None
    assert len(world.orders(bot_id)) > count  # and it goes on


def test_a_left_over_nobody_buys_is_offered_after_a_growing_pause(world: GapWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = world.bot()
    before = sum(world.held(bot_id).values())
    world.gap()
    world.look(bot_id)
    real = world.h.venue._quotes
    monkeypatch.setattr(world.h.venue, "_quotes", _thin(world, "1000", no_bid_above="50"))
    world.look(bot_id)
    world.calm()
    count = len(world.orders(bot_id))
    for _ in range(44):  # eleven minutes
        world.look(bot_id)
    assert 3 <= len(world.orders(bot_id)) - count <= 6
    monkeypatch.setattr(world.h.venue, "_quotes", real)
    world.look(bot_id, seconds=600)
    assert sum(world.held(bot_id).values()) == before


def test_every_pair_is_compared_and_the_better_gaps_are_taken_in_one_look(world: GapWorld) -> None:
    extra = [world.list("SIMTECH", "SIM"), world.list("SIMTECH", "SIM2")]
    everything = [world.here, world.there, *extra]
    bot_id = world.started(GAPS, instrument_ids=everything)["bot_id"]
    world.look(bot_id)
    world.look(bot_id)
    asked = D(world.get(bot_id)["price_gaps"]["asked_pct"])
    assert asked == D("0.15")  # more is asked for when more routes are compared
    world.gap()
    world.h.market.set_price(extra[0], "104.95", "105.05")
    world.look(bot_id)
    routes = world.get(bot_id)["price_gaps"]["routes"]
    assert len(routes) == 4
    assert routes[0]["sell_instrument_id"] == extra[0]  # what leaves the most comes first
    world.look(bot_id)
    assert [o["intent"]["side"] for o in world.orders(bot_id)[-4:]] == ["BUY", "SELL"] * 2


def test_when_its_permission_has_ended_it_opens_nothing_new(world: GapWorld) -> None:
    bot_id = world.bot()
    count = len(world.orders(bot_id))
    world.gap()
    world.h.clock.advance(days=31)
    for _ in range(3):
        world.look(bot_id)
    assert len(world.orders(bot_id)) == count
    assert world.get(bot_id)["stand_by_reason"]


def test_a_halt_stops_it(world: GapWorld) -> None:
    bot_id = world.bot()
    count = len(world.orders(bot_id))
    world.gap()
    world.look(bot_id)
    halt = {"scope": "ACCOUNT", "scope_id": world.account, "reason": "test"}
    made = world.h.risk_client.post("/v1/risk/halts", headers=world.officer | world.h.key(), json=halt)  # fmt: skip
    assert made.status_code in (200, 201), made.text
    assert world.look(bot_id) == "HALTED"
    assert len(world.orders(bot_id)) == count


def test_a_bot_without_a_second_listing_is_refused(world: GapWorld) -> None:
    bot = world.create(GAPS, instrument_ids=[world.here, world.there, world.instrument], expect=422)
    assert "no second listing" in bot["detail"]
