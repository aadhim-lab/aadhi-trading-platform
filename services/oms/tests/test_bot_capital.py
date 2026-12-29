"""A bot inside its permission's capital, and beside the account's other orders. The order
manager, risk service, Passport and venue are the real ones (see ``test_bots``)."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots.book import Book, Holding
from aadhi_oms.bots.core import _rules
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_research.strategy.sdk import OrderRequest
from aadhi_risk.testing import limits
from aadhi_sdk import testing

from .test_bots import DCA, GRID_5, BotWorld, _early_in_the_minute, spec_of

pytestmark = [pytest.mark.at("AT-05", "AT-06")]


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[BotWorld]:
    harness = OmsHarness(database)
    _early_in_the_minute(harness)
    made = BotWorld(harness)
    yield made
    made.h.rows(made.tenant, "UPDATE bots SET state = 'STOPPED', book = jsonb_set(book, '{working}', '{}') RETURNING bot_id")  # fmt: skip
    harness.close()


def _capital_check(world: BotWorld, order: dict[str, Any]) -> tuple[Decimal, Decimal]:
    """What risk counted against the permission for an order it approved, and the most."""
    decided = next(
        d for d in world.h.risk_client.get("/v1/risk/events", headers=world.officer).json()["items"]
        if d["intent_id"] == order["intent"]["intent_id"]
    )  # fmt: skip
    (check,) = [c for c in decided["checks"] if c["check"] == "mandate_max_capital"]
    assert check["passed"] is True
    return Decimal(check["observed"]), Decimal(check["limit"])


def _collar(world: BotWorld, percent: str) -> None:
    changed = world.h.risk_client.put(
        f"/v1/risk/policies/{world.account}",
        headers=world.officer | world.h.key() | {"If-Match": '"1"'},
        json=limits(price_collar_pct=percent),
    )
    assert changed.status_code == 200, changed.text


def _by_hand(world: BotWorld, **terms: str) -> dict[str, Any]:
    sent = world.h.client.post(
        "/v1/orders", headers=world.trader | world.h.key(),
        json=world.h.request(world.account, world.instrument, **terms),
    )  # fmt: skip
    assert sent.status_code in (200, 201, 202), sent.text
    order: dict[str, Any] = sent.json()
    return order


ONCE = spec_of("DCA", {"amount": "100000", "every_bars": 1, "max_buys": 1})


@pytest.mark.req("V3-13.07", "V3-01.05")
@pytest.mark.parametrize("collar", ["5", "20"])
def test_a_bot_that_may_use_its_whole_permission_buys_what_fits_in_it(world: BotWorld, collar: str) -> None:  # fmt: skip
    """Risk counts a market purchase at the worst price the account allows. A bot with all the
    capital of its permission was refused every time and stopped after five refusals."""
    _collar(world, collar)
    version_id = world.registry.add(ONCE)
    all_of_it = world.mandate(version_id, max_capital={"amount": "100000", "currency": "INR"})
    world.history("100", "100")
    bot = world.started(ONCE, version_id=version_id, mandate_id=all_of_it)
    assert world.tick(bot["bot_id"]) == "ORDERED"
    (order,) = world.orders(bot["bot_id"])
    assert order["state"] == "FILLED"
    counted, most = _capital_check(world, order)
    # As much as fits, but for half a percent that the price may move before the order.
    assert most * Decimal("0.99") < counted <= most == 100000
    assert "made smaller to stay inside the capital" in world.runs(bot["bot_id"])[-1]["summary"]


@pytest.mark.req("V3-13.07", "V3-01.05")
def test_a_permission_that_is_used_up_leaves_purchases_out_and_the_bot_running(world: BotWorld) -> None:  # fmt: skip
    """The price of what it holds has grown past the permission: that is no fault of the bot."""
    spec = spec_of("DCA", {"amount": "9000", "every_bars": 1, "max_buys": 50})
    version_id = world.registry.add(spec)
    mandate_id = world.mandate(version_id, max_capital={"amount": "20000", "currency": "INR"})
    world.history("100", "100")
    bot = world.started(
        spec, version_id=version_id, mandate_id=mandate_id,
        parameters={"capital": {"amount": "20000", "currency": "INR"}},
    )  # fmt: skip
    for close in ("100", "101", "130", "140", "141", "142", "143", "144", "145"):
        world.step(bot["bot_id"], close)
    orders = world.orders(bot["bot_id"])
    assert [o["state"] for o in orders] == ["FILLED"] * len(orders) and len(orders) == 2
    shown = world.get(bot["bot_id"])
    assert shown["state"] == "RUNNING"
    assert "no room for a further purchase" in world.runs(bot["bot_id"])[-1]["summary"]


@pytest.mark.req("V3-13.07", "V3-01.05")
def test_purchases_of_one_candle_share_the_room_of_the_permission(world: BotWorld) -> None:
    """Two instruments, and shares the account held before: risk counts all of them."""
    second = world.h.market.add()
    spec = spec_of("DCA", {"amount": "40000", "every_bars": 1, "max_buys": 1})
    version_id = world.registry.add(spec)
    mandate_id = world.mandate(version_id, world.instrument, second, max_capital={"amount": "100000", "currency": "INR"})  # fmt: skip
    for instrument in (world.instrument, second):
        world.history("100", "100", instrument=instrument)
    by_hand = _by_hand(world, quantity="300")
    assert by_hand["state"] == "FILLED"
    bot = world.started(spec, version_id=version_id, mandate_id=mandate_id, instrument_ids=[world.instrument, second])  # fmt: skip
    assert world.tick(bot["bot_id"]) == "ORDERED"
    first, other = world.orders(bot["bot_id"])
    assert first["state"] == other["state"] == "FILLED"
    assert Decimal(first["intent"]["quantity"]) > Decimal(other["intent"]["quantity"]) > 0
    counted, most = _capital_check(world, other)
    assert most * Decimal("0.99") < counted <= most


def test_nothing_is_bought_while_risk_does_not_answer(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    world.history("100", "100")
    bot = world.started(DCA)

    async def silent(intent: models.OrderIntent) -> models.RiskPreview:
        raise Unavailable("risk")

    with monkeypatch.context() as patch:
        patch.setattr(world.h.oms.risk, "preview", silent)
        world.tick(bot["bot_id"])
        assert world.orders(bot["bot_id"]) == []
    assert world.get(bot["bot_id"])["state"] == "RUNNING"
    assert world.tick(bot["bot_id"]) == "ORDERED"  # the same candle, once risk is back


@pytest.mark.req("V3-01.05")
def test_a_grid_sells_and_buys_on_the_way_up_and_down_without_meeting_itself(world: BotWorld) -> None:  # fmt: skip
    """A sale of one level and the purchase of the next stand at the same price. The grid once
    sent both; risk refused the second as trading with itself, and the bot stopped."""
    world.history("101", "101")
    bot_id = world.started(GRID_5)["bot_id"]
    world.tick(bot_id)
    # Low and close of each candle: a purchase fills at the low, and the bot decides at the close.
    for low, close in (("94", "101"), ("99", "106"), ("94", "104"), ("89", "97"), ("89", "109"), ("92", "108")):  # fmt: skip
        price = Decimal(low)
        world.h.market.set_price(world.instrument, str(price - 1), str(price))
        world.h.pump()
        world.bar(close)
        world.tick(bot_id)
        waiting = [o["intent"] for o in world.orders(bot_id) if o["state"] == "WORKING"]
        buys = [Decimal(o["limit_price"]) for o in waiting if o["side"] == "BUY"]
        sales = [Decimal(o["limit_price"]) for o in waiting if o["side"] == "SELL"]
        assert not buys or not sales or max(buys) < min(sales)
    assert world.get(bot_id)["state"] == "RUNNING"
    orders = world.orders(bot_id)
    assert not [o for o in orders if o["state"] in ("RISK_REJECTED", "REJECTED")]
    # From 92 to 108 within one candle: the sale at 100 goes out at the lowest price risk takes,
    # 5 percent below the market and a little above that.
    assert Decimal("103.15") in {Decimal(o["intent"]["limit_price"]) for o in orders}
    assert len([o for o in orders if o["intent"]["side"] == "SELL" and o["state"] == "FILLED"]) >= 4  # fmt: skip


@pytest.mark.req("V3-01.05")
def test_a_sale_waits_until_the_purchase_it_would_meet_has_left_the_market(world: BotWorld) -> None:  # fmt: skip
    """A plan that takes a purchase out of the market and sells at or below its price."""
    world.history("101", "101")
    bot_id = world.started(GRID_5)["bot_id"]
    world.tick(bot_id)
    (row,) = world.h.rows(world.tenant, "SELECT * FROM bots WHERE bot_id = %s", bot_id)
    book = Book.from_json(row["book"])
    tag = next(w.tag for w in book.working.values() if w.price == 100)
    above, below = next(i for i, w in book.working.items() if w.price == 100), 95
    book.holdings[world.instrument] = Holding(Decimal(10), Decimal(1000), Decimal(101))
    rules = {world.instrument: _rules(world.h.market.instruments[world.instrument])}
    closes = {world.instrument: Decimal(101)}

    def waits(kind: str, price: int | None) -> list[str]:
        asked = OrderRequest(world.instrument, "SELL", kind, quantity=Decimal(10), price=None if price is None else Decimal(price))  # fmt: skip
        plan = world.bots._plan(row, book, [asked], [tag], closes, rules, world.h.clock())
        waited: list[str] = plan["orders"][0]["waits_for"]
        return waited

    assert waits("LIMIT", 100) == waits("LIMIT", below) == waits("MARKET", None) == [above]
    assert waits("LIMIT", 105) == waits("STOP", 95) == []


@pytest.mark.req("V3-01.05")
def test_a_sale_placed_by_hand_keeps_a_purchase_out_and_the_bot_running(world: BotWorld) -> None:
    world.history("100", "100")
    bought = _by_hand(world, quantity="10")
    assert bought["state"] == "FILLED"
    bot = world.started(DCA)
    # A sale that waits right at the offer: a purchase now would trade with it.
    _by_hand(world, side="SELL", quantity="10", type="LIMIT", limit_price="100.05")  # fmt: skip
    assert world.tick(bot["bot_id"]) == "NO_ACTION"
    assert world.orders(bot["bot_id"]) == [] and world.get(bot["bot_id"])["state"] == "RUNNING"
    assert "does not trade with itself" in world.runs(bot["bot_id"])[-1]["summary"]


@pytest.mark.req("V3-13.07", "V3-01.05")
@pytest.mark.parametrize(
    ("capital", "reserved", "price"),
    [("41800", False, "100"), ("41800", False, "101"), ("40000", True, "100"), ("60000", True, "100")],
)  # fmt: skip
def test_a_pass_that_is_cut_off_at_risk_sends_the_same_order_again(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch, capital: str, reserved: bool, price: str
) -> None:
    """The size is settled once. Asked again, risk would count the order's own reservation, or
    another price, and the same order would come back with another size."""
    spec = spec_of("DCA", {"amount": "40000", "every_bars": 1, "max_buys": 1})
    version_id = world.registry.add(spec)
    mandate_id = world.mandate(version_id, max_capital={"amount": capital, "currency": "INR"})
    world.history("100", "100")
    bot_id = world.started(spec, version_id=version_id, mandate_id=mandate_id)["bot_id"]
    risk = world.h.oms.risk
    assert risk is not None
    real = risk.reserve

    async def cut_off(intent: models.OrderIntent, key: str) -> models.RiskDecision:
        if reserved:
            await real(intent, key)
        raise RuntimeError("the process ended here")

    with monkeypatch.context() as patch:
        patch.setattr(risk, "reserve", cut_off)
        world.tick(bot_id)
    (before,) = world.orders(bot_id)
    assert before["state"] == "CREATED"
    world.h.market.set_price(world.instrument, str(Decimal(price) - Decimal("0.05")), price)
    for _ in range(3):
        world.tick(bot_id)
    (after,) = world.orders(bot_id)
    # At a higher price the same order may no longer fit. Then risk refuses it, and the bot goes on.
    assert after["state"] == ("FILLED" if price == "100" else "RISK_REJECTED")
    assert after["intent"]["quantity"] == before["intent"]["quantity"]
    assert world.get(bot_id)["state"] == "RUNNING"
    if capital != "60000":
        assert "made smaller to stay inside" in " ".join(r["summary"] for r in world.runs(bot_id))
