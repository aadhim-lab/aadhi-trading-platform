"""A bot's sale that is larger than the largest order its account allows (ADR 0090). The order
manager, risk service, Passport and venue are the real ones (see ``test_bots``)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots.core import MAX_PIECES, Bots
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_risk.testing import limits
from aadhi_sdk import testing
from hypothesis import given
from hypothesis import strategies as st

from .test_bots import TREND, BotWorld, _early_in_the_minute, spec_of

pytestmark = [pytest.mark.at("AT-05", "AT-06"), pytest.mark.req("V3-02.12", "V3-13.07")]


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[BotWorld]:
    harness = OmsHarness(database)
    _early_in_the_minute(harness)
    made = BotWorld(harness)
    yield made
    made.h.rows(made.tenant, "UPDATE bots SET state = 'STOPPED', book = jsonb_set(book, '{working}', '{}') RETURNING bot_id")  # fmt: skip
    harness.close()


def _largest_order(world: BotWorld, amount: str, version: int = 1) -> None:
    changed = world.h.risk_client.put(
        f"/v1/risk/policies/{world.account}",
        headers=world.officer | world.h.key() | {"If-Match": f'"{version}"'},
        json=limits(max_order_notional=amount),
    )
    assert changed.status_code == 200, changed.text


def _sales(world: BotWorld, bot_id: str, *states: str) -> list[Decimal]:
    return [
        Decimal(o["intent"]["quantity"]) for o in world.orders(bot_id)
        if o["intent"]["side"] == "SELL" and o["state"] in states
    ]  # fmt: skip


def _held(world: BotWorld, bot_id: str) -> Decimal:
    return sum((Decimal(h["quantity"]) for h in world.get(bot_id)["holdings"]), Decimal(0))


def test_what_has_risen_past_the_largest_order_is_still_sold(world: BotWorld) -> None:
    """478 bought at about 104 are worth more than the largest order of 100,000 at 210. Before,
    the sale was refused on every candle, its stop already cancelled, until the bot halted."""
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk={"stop_loss_pct": "20", "take_profit_pct": "60"})  # fmt: skip
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    for close in ("104", "106"):
        world.step(bot_id, close)
    bought = _held(world, bot_id)
    assert bought * 210 > 100_000
    assert world.step(bot_id, "210") == "ORDERED"
    assert _held(world, bot_id) == 0, "all of it left on the candle that said so"
    sold = _sales(world, bot_id, "FILLED")
    assert len(sold) == 2 and sum(sold) == bought
    assert not _sales(world, bot_id, "RISK_REJECTED")
    assert "in several orders" in " ".join(r["summary"] for r in world.runs(bot_id))


def test_what_was_bought_in_many_orders_has_a_stop_for_all_of_it(world: BotWorld) -> None:
    """Three purchases of 9,000 with a largest order of 10,000. The stop is sent in pieces, which
    stay as they are while nothing changes, are replaced together when the stop moves, and
    together sell everything."""
    _largest_order(world, "10000")
    spec = spec_of(
        "DCA", {"amount": "9000", "every_bars": 1, "max_buys": 3}, risk={"trailing_stop_pct": "10"}
    )
    world.history("100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    for _ in range(4):
        world.step(bot_id, "100")
    held = _held(world, bot_id)
    assert held * 100 > 20_000, "far more than one order may be"
    resting = _sales(world, bot_id, "WORKING")
    assert len(resting) == 3 and sum(resting) == held
    before = len(world.orders(bot_id))
    world.step(bot_id, "100")
    assert len(world.orders(bot_id)) == before, "what rests is what the rules want"

    world.step(bot_id, "104")
    moved = [o for o in world.orders(bot_id) if o["state"] == "WORKING"]
    assert {Decimal(o["intent"]["stop_price"]) for o in moved} == {Decimal("93.6")}
    assert sum(Decimal(o["intent"]["quantity"]) for o in moved) == held

    world.step(bot_id, "92")
    world.step(bot_id, "92")
    assert _held(world, bot_id) == 0
    assert not _sales(world, bot_id, "RISK_REJECTED")
    assert world.get(bot_id)["state"] == "RUNNING"


def test_a_pass_that_is_cut_off_between_two_pieces_sells_each_once(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = spec_of(
        "TREND_FOLLOWING", TREND["params"], risk={"stop_loss_pct": "20", "take_profit_pct": "60"}
    )
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    for close in ("104", "106"):
        world.step(bot_id, close)
    bought = _held(world, bot_id)
    risk = world.h.oms.risk
    assert risk is not None
    real, asked = risk.reserve, 0

    async def cut_off(intent: models.OrderIntent, key: str) -> models.RiskDecision:
        nonlocal asked
        asked += 1
        if asked == 2:
            raise RuntimeError("the process ended here")
        return await real(intent, key)

    _largest_order(world, "40000")
    with monkeypatch.context() as patch:
        patch.setattr(risk, "reserve", cut_off)
        world.step(bot_id, "180")
    for _ in range(4):
        world.tick(bot_id)
    assert asked == 2 and _held(world, bot_id) == 0
    sold = _sales(world, bot_id, "FILLED")
    assert len(sold) > 2 and sum(sold) == bought


def _started_with_a_position(world: BotWorld) -> str:
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk={"stop_loss_pct": "20", "take_profit_pct": "60"})  # fmt: skip
    world.history("100", "100", "100", "100", "100")
    bot_id = str(world.started(spec)["bot_id"])
    world.tick(bot_id)
    for close in ("104", "106"):
        world.step(bot_id, close)
    return bot_id


def test_a_sale_refused_in_pieces_counts_as_one_refusal(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Risk answers the preview and then fails. Each piece counted would halt the bot at once."""
    bot_id = _started_with_a_position(world)
    held = _held(world, bot_id)
    _largest_order(world, "11000")

    async def down(intent: models.OrderIntent, key: str) -> models.RiskDecision:
        raise Unavailable("risk")

    with monkeypatch.context() as patch:
        patch.setattr(world.h.oms.risk, "reserve", down)
        world.step(bot_id, "180")
    assert world.get(bot_id)["state"] == "RUNNING"
    assert len(_sales(world, bot_id, "RISK_REJECTED")) == 1 and _held(world, bot_id) == held
    world.step(bot_id, "181")
    assert _held(world, bot_id) == 0, "and all of it is sold once risk is back"


def test_a_sale_moved_to_the_price_limit_is_measured_at_its_new_price(world: BotWorld) -> None:
    """Grid sales at 100 and 105 while the market is at 150: risk takes no price that low, and at
    the price it takes, the sale is larger than the largest order."""
    spec = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "9000"})
    world.history("101", "101")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    world.h.market.set_price(world.instrument, "93", "94")
    world.h.pump()
    world.bar("101")
    bought = sum(
        Decimal(o["filled_quantity"]) for o in world.orders(bot_id) if o["intent"]["side"] == "BUY"
    )
    assert bought > 0
    world.h.market.set_price(world.instrument, "149", "150")
    world.h.pump()
    _largest_order(world, "9900")
    world.bar("150")
    for _ in range(3):
        world.tick(bot_id)
        world.bar("150")
    assert not _sales(world, bot_id, "RISK_REJECTED")
    assert world.get(bot_id)["state"] == "RUNNING" and sum(_sales(world, bot_id, "FILLED")) == bought  # fmt: skip


def test_the_most_pieces_stay_and_the_units_without_an_order_are_named(world: BotWorld) -> None:
    """A largest order far too small for the holding. The pieces are not sent again on every
    candle, nothing is refused, and what is left gets its order once the limit is raised."""
    bot_id = _started_with_a_position(world)
    held = _held(world, bot_id)
    _largest_order(world, "2000")
    with_id = world.orders(bot_id)[-1]
    assert with_id["intent"]["type"] == "STOP"
    world.h.run(world.h.oms.cancel(world.tenant, with_id["order_id"]))
    world.h.pump()
    world.step(bot_id, "107")
    resting = _sales(world, bot_id, "WORKING")
    left = held - sum(resting)
    assert len(resting) == MAX_PIECES and left > 0
    said = " ".join(r["summary"] for r in world.runs(bot_id))
    assert f"{left:f} units did not fit in {MAX_PIECES} orders" in said
    before = len(world.orders(bot_id))
    for close in ("108", "109"):
        world.step(bot_id, close)
    assert len(world.orders(bot_id)) == before and world.get(bot_id)["state"] == "RUNNING"
    _largest_order(world, "100000", version=2)
    world.step(bot_id, "108")
    assert sum(_sales(world, bot_id, "WORKING")) == held
    assert len(world.orders(bot_id)) == before + 1
    assert not _sales(world, bot_id, "RISK_REJECTED")


def test_a_refused_sale_leaves_the_sale_of_another_instrument_alone(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The units of the second instrument that had no order get theirs, although risk refuses the
    stop of the first one in the same pass."""
    first, second = world.instrument, world.h.market.add()
    spec = spec_of("DCA", {"amount": "9000", "every_bars": 1, "max_buys": 3}, risk={"stop_loss_pct": "10"})  # fmt: skip
    for one in (first, second):
        world.history("100", "100", instrument=one)
    version_id = world.registry.add(spec)
    mandate_id = world.mandate(version_id, first, second)
    bot_id = world.started(spec, version_id=version_id, mandate_id=mandate_id, instrument_ids=[first, second])["bot_id"]  # fmt: skip

    def candle() -> None:
        for one in (first, second):
            world.bar("100", instrument=one, advance=one == first)
        world.tick(bot_id)
        world.h.pump()

    def stops(instrument: str) -> list[dict[str, Any]]:
        return [
            o for o in world.orders(bot_id)
            if o["state"] == "WORKING" and o["intent"]["instrument_id"] == instrument
        ]  # fmt: skip

    def withdraw(*instruments: str) -> None:
        for order in [o for one in instruments for o in stops(one)]:
            world.h.run(world.h.oms.cancel(world.tenant, order["order_id"]))
        world.h.pump()

    world.tick(bot_id)
    world.h.pump()
    for _ in range(3):
        candle()
    _largest_order(world, "1000")
    withdraw(first, second)
    candle()
    assert len(stops(first)) == len(stops(second)) == MAX_PIECES
    withdraw(first)
    _largest_order(world, "100000", version=2)
    risk = world.h.oms.risk
    assert risk is not None
    real = risk.reserve

    async def refuses_the_first(intent: models.OrderIntent, key: str) -> models.RiskDecision:
        if intent.instrument_id == first:
            raise Unavailable("risk")
        return await real(intent, key)

    monkeypatch.setattr(risk, "reserve", refuses_the_first)
    candle()
    assert stops(first) == []
    held = {h["instrument_id"]: Decimal(h["quantity"]) for h in world.get(bot_id)["holdings"]}
    assert sum(Decimal(o["intent"]["quantity"]) for o in stops(second)) == held[second]


def test_what_twenty_orders_do_not_sell_is_sold_on_the_next_candles(world: BotWorld) -> None:
    bot_id = _started_with_a_position(world)
    _largest_order(world, "2000")
    world.step(bot_id, "180")
    said = " ".join(r["summary"] for r in world.runs(bot_id))
    assert _held(world, bot_id) > 0
    assert "looked at again on the next candle" in said and "limit is raised" not in said
    for _ in range(4):
        world.step(bot_id, "180")
    assert _held(world, bot_id) == 0 and not _sales(world, bot_id, "RISK_REJECTED")


def test_a_sale_in_pieces_is_told_to_research_once(world: BotWorld) -> None:
    bot_id = _started_with_a_position(world)
    held = _held(world, bot_id)
    _largest_order(world, "11000")
    world.signals.told.clear()
    world.step(bot_id, "180")
    assert len(_sales(world, bot_id, "FILLED")) > 5
    world.h.run(world.bots.told())
    sales = [signal for signal, _ in world.signals.told if signal["side"] == "SELL"]
    assert [Decimal(s["quantity"]) for s in sales] == [held]


@given(
    quantity=st.integers(1, 100_000),
    price=st.decimals("0.05", "5000", places=2),
    limit=st.integers(100, 1_000_000),
    lot=st.sampled_from([1, 5, 25]),
    notional=st.sampled_from([0, 100, 500]),
)
def test_pieces_add_up_and_none_is_too_large_or_too_small(
    quantity: int, price: Decimal, limit: int, lot: int, notional: int
) -> None:
    units = Decimal(quantity * lot)
    least = {"lot_size": Decimal(lot), "quantity": Decimal(lot), "notional": Decimal(notional), "price": price}  # fmt: skip
    left: dict[str, Any] | None = {"quantity": format(units, "f"), "client_order_id": "bot-x-1-0", "tag": "stop:a", "type": "STOP"}  # fmt: skip
    bots = Bots.__new__(Bots)
    bots.oms = SimpleNamespace(clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))  # type: ignore[assignment]
    sent: list[dict[str, Any]] = []
    while left is not None:
        worth = Decimal(left["quantity"]) * price
        over = None
        if worth > limit:
            over = models.RiskCheck(check="max_order_notional", passed=False, limit=format(limit, "f"), observed=format(worth, "f"))  # fmt: skip
        piece, _, left = bots._in_pieces(left, over, least)
        assert piece is not None
        sent.append(piece)
    sizes = [Decimal(p["quantity"]) for p in sent]
    assert sum(sizes) == units or (sum(sizes) < units and len(sent) == MAX_PIECES)
    assert len(sent) <= MAX_PIECES
    assert all(size > 0 and size % lot == 0 for size in sizes)
    assert len({p["client_order_id"] for p in sent}) == len({p["tag"] for p in sent}) == len(sent)
    if len(sent) > 1:
        assert all(s * price <= limit for s in sizes[:-1])
        assert all(s * price >= notional for s in sizes)
