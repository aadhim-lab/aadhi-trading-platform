"""The track record of the bots (V3-08.09, ADR 0097): every started bot, after costs, next to
holding and to cash, judged by a mark that was fixed before."""

from __future__ import annotations

import asyncio
import itertools
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_adapter_paper.venue import estimate_fees
from aadhi_contracts import models
from aadhi_oms.bots import track
from aadhi_oms.bots.track import V, judge, worst_fall_pct
from aadhi_oms.orders.ports import Unavailable
from aadhi_sdk.calendars import get_calendar
from hypothesis import given
from hypothesis import strategies as st

from .test_bots import DCA, BotWorld, spec_of
from .test_bots import world as _world

pytestmark = [pytest.mark.at("AT-17"), pytest.mark.req("V3-08.09")]
D = Decimal
CAPITAL = D(100_000)


world = _world  # the fixture


def viewer(world: BotWorld, *scopes: str, account: str | None = None) -> dict[str, str]:
    token = world.h._factory.token(
        tenant_id=world.tenant, roles=[models.Role.RETAIL_TRADER],
        account_ids=[account or world.account], scopes=list(scopes), mfa=True,
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


def read(world: BotWorld, who: dict[str, str] | None = None, **params: str) -> dict[str, Any]:
    answer = world.client.get("/v1/bot-track-record", headers=who or viewer(world, track.VIEW_SCOPE), params=params)  # fmt: skip
    assert answer.status_code == 200, answer.text
    assert answer.headers["x-aadhi-simulated"] == "true"
    found: dict[str, Any] = answer.json()
    return found


def measured(world: BotWorld, bot_id: str) -> bool:
    return bool(asyncio.run(track.mark(world.bots, world.tenant, bot_id)))


def marks(world: BotWorld, bot_id: str) -> list[dict[str, Any]]:
    return world.h.rows(world.tenant, "SELECT * FROM bot_marks WHERE bot_id = %s ORDER BY day", bot_id)  # fmt: skip


def bought(world: BotWorld) -> str:
    """A bot that was started at a price of 100 and bought for 5000."""
    world.history(*["100"] * 30)
    bot_id = str(world.started(DCA)["bot_id"])
    world.step(bot_id, "100")
    world.tick(bot_id)
    assert world.get(bot_id)["holdings"]
    return bot_id


def test_a_bot_is_shown_with_its_loss_next_to_holding_and_cash(world: BotWorld) -> None:
    bot_id = bought(world)
    world.bar("80")
    assert measured(world, bot_id)
    shown = world.get(bot_id)
    [item] = read(world)["items"]

    [held] = shown["holdings"]
    value = D(held["quantity"]) * D("79.95")
    expected = D(shown["cash"]["amount"]) + value - estimate_fees(value, "INR").total - CAPITAL
    assert D(item["result"]["amount"]) == expected.quantize(D("0.01"))
    assert expected < -900, "a fall of a fifth on 5000 is a loss, and it is shown"
    # All of the capital in the same share, bought at 100 and sold at 79.95, with both costs.
    bought_for = CAPITAL - estimate_fees(CAPITAL, "INR").total
    brings = bought_for * D("0.7995")
    holding = brings - estimate_fees(brings, "INR").total - CAPITAL
    assert abs(D(item["holding_result"]["amount"]) - holding) <= D("0.01")
    assert D(item["against_holding"]["amount"]) == D(item["result"]["amount"]) - D(item["holding_result"]["amount"])  # fmt: skip
    assert D(item["worst_fall_pct"]) > 0 and item["trades"] == 1 and item["days_measured"] == 1
    assert item["verdict"] == "TOO_EARLY" and "1 of 30 days" in item["reason"]
    assert item["real_prices"] is False and item["simulated"] is True


def test_stopped_bots_stay_in_it_and_bots_never_started_are_only_counted(world: BotWorld) -> None:
    world.history(*["100"] * 30)
    stopped = world.started(DCA)["bot_id"]
    world.act(stopped, "stop")
    world.create(DCA)
    assert measured(world, stopped)
    world.h.clock.advance(hours=1)
    world.bar("150")
    assert not measured(world, stopped), "what it did is over, so its comparison ends there"
    found = read(world)
    [item] = found["items"]
    assert item["bot_id"] == stopped and item["ended_at"] == item["as_of"]
    assert D(item["result"]["amount"]) == 0
    # Holding would only have paid its costs by then, and did not gain from the later rise.
    assert -100 < D(item["holding_result"]["amount"]) < 0
    assert found["never_started"] == 1 and found["pass_mark"]["bots_compared"] == 1


def test_only_the_workspace_with_the_permission_sees_it_and_only_its_own_accounts(world: BotWorld) -> None:  # fmt: skip
    bot_id = bought(world)
    assert measured(world, bot_id)
    hidden = read(world, viewer(world))
    assert hidden["available"] is False and hidden["items"] == [] and hidden["never_started"] == 0
    assert hidden["pass_mark"]["bots_compared"] == 0
    other = world.h.user(world.tenant)  # no scope and no account
    assert read(world, other)["available"] is False
    elsewhere = viewer(world, track.VIEW_SCOPE, account=world.h.open()[1])
    assert read(world, elsewhere)["items"] == []
    assert read(world, account_id=world.account)["items"][0]["bot_id"] == bot_id
    assert world.client.get("/v1/bot-track-record").status_code == 401

    async def rows(tenant: str) -> int:
        async with world.h.db.tenant(tenant) as conn:
            return len(await (await conn.execute("SELECT 1 FROM bot_marks WHERE bot_id = %s", [bot_id])).fetchall())  # fmt: skip

    assert asyncio.run(rows(world.tenant)) == 1
    assert asyncio.run(rows(world.h.open()[0])) == 0


def test_a_day_is_brought_up_to_date_and_then_stands(world: BotWorld) -> None:
    bot_id = bought(world)
    assert measured(world, bot_id)
    world.bar("90")
    assert measured(world, bot_id)
    first = marks(world, bot_id)
    world.h.clock.advance(days=1)
    world.bar("120")
    assert measured(world, bot_id)
    after = marks(world, bot_id)
    assert after[:-1] == first[: len(after) - 1] and len(after) in (2, 3)
    assert after[-1]["start_prices"] == first[0]["start_prices"], "the start price is kept"
    with (
        pytest.raises(psycopg.errors.RaiseException),
        psycopg.connect(world.h.risk.database.service_dsn("oms")) as conn,
    ):
        conn.execute("TRUNCATE bot_marks")
    for change in (
        "UPDATE bot_marks SET value = 999999 WHERE bot_id = %s AND day = %s",
        "DELETE FROM bot_marks WHERE bot_id = %s AND day = %s",
    ):
        with pytest.raises(psycopg.errors.RaiseException):
            world.h.rows(world.tenant, change + " RETURNING bot_id", bot_id, first[0]["day"])
    assert marks(world, bot_id) == after


def test_a_price_that_cannot_be_read_gives_no_figure_and_the_next_look_tries_again(world: BotWorld) -> None:  # fmt: skip
    bot_id = bought(world)
    world.prices.down = True
    asyncio.run(track.measure(world.bots))
    assert marks(world, bot_id) == []
    [item] = read(world)["items"]
    assert item["verdict"] == "NOT_KNOWN" and item.get("result") is None
    world.prices.down = False
    asyncio.run(track.measure(world.bots))
    assert len(marks(world, bot_id)) == 1


def test_an_old_price_is_not_a_day(world: BotWorld) -> None:
    """Around the clock markets need a current quote. A market with hours may use its last
    close, and only while it is closed."""
    bot_id = bought(world)
    world.h.market.stale.add(world.instrument)
    for _ in range(3):
        asyncio.run(track.measure(world.bots))
        world.h.clock.advance(days=1)
    assert marks(world, bot_id) == []
    found = world.h.market.instruments[world.instrument]
    world.h.market.instruments[world.instrument] = found.model_copy(update={"calendar": "XNSE"})
    calendar = get_calendar("XNSE")
    while not calendar.is_open(world.h.clock()):
        world.h.clock.advance(hours=1)
    world.bar("90")
    asyncio.run(track.measure(world.bots))
    assert marks(world, bot_id) == [], "open, and no current price"
    session = calendar.session_at(world.h.clock())
    assert session is not None
    late = (session.close - timedelta(minutes=5) - world.h.clock()).total_seconds()
    world.h.clock.advance(seconds=late)
    world.bar("80")
    world.h.clock.advance(hours=1)
    assert measured(world, bot_id), "closed, so the last close stands"
    [kept] = marks(world, bot_id)
    assert kept["value"] is not None
    world.h.clock.advance(days=4)
    while calendar.is_open(world.h.clock()):
        world.h.clock.advance(hours=1)
    with pytest.raises(Unavailable):
        measured(world, bot_id)  # the market went on without a price we know


def test_a_sale_that_fills_after_the_stop_still_counts(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """The cancel fails, the bot is measured while it holds, and then its sale fills."""
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    world.history("101", "101")
    bot_id = world.started(grid)["bot_id"]
    world.tick(bot_id)
    world.step(bot_id, "99")
    world.step(bot_id, "99")
    shown = world.get(bot_id)
    assert shown["holdings"] and shown["open_orders"], shown

    async def fails(*_: Any, **__: Any) -> None:
        raise Unavailable("the venue")

    with monkeypatch.context() as patched:
        patched.setattr(world.h.oms, "cancel", fails)
        world.act(bot_id, "stop")
        assert measured(world, bot_id)
        world.bar("106")
        world.h.pump()
        # Measured after the fill and before the bot's own book knows of it.
        world.h.clock.advance(seconds=5)
        world.h.market.set_price(world.instrument, "107.95", "108.05")
        assert measured(world, bot_id)
        world.tick(bot_id)
    world.tick(bot_id)
    shown = world.get(bot_id)
    assert shown["state"] == "STOPPED" and not shown["holdings"] and not shown["open_orders"]
    assert measured(world, bot_id)
    [item] = read(world)["items"]
    gained = D(shown["cash"]["amount"]) - CAPITAL
    assert gained > 0 and D(item["result"]["amount"]) == gained.quantize(D("0.01"))
    assert not measured(world, bot_id), "and then it is over"


def test_a_split_after_it_bought_is_not_read_as_a_loss(world: BotWorld) -> None:
    bot_id = bought(world)
    now = world.h.clock()
    world.prices.splits[world.instrument] = [(now.replace(second=0, microsecond=0), D(2))]
    world.bar("50")
    assert measured(world, bot_id)
    [item] = read(world)["items"]
    assert item["verdict"] == "NOT_KNOWN" and "split" in item["reason"]
    assert item.get("result") is None
    # Holding is counted in the new shares: bought at 50 of today's, worth 50.
    assert abs(D(item["holding_result_pct"])) < D("0.3")


def test_measuring_changes_nothing_of_the_bot(world: BotWorld) -> None:
    bot_id = bought(world)
    query = "SELECT * FROM bots WHERE bot_id = %s"
    before, orders = world.h.rows(world.tenant, query, bot_id), world.orders(bot_id)
    asyncio.run(track.measure(world.bots))
    assert world.h.rows(world.tenant, query, bot_id) == before
    assert world.orders(bot_id) == orders


# -- the pass mark -------------------------------------------------------------------------


def days(change: str, count: int = 40, wobble: str = "0") -> list[Decimal]:
    """Daily worth that goes up by ``change`` a day, one day more and the next less."""
    steps = [D(change) + (D(wobble) if n % 2 else -D(wobble)) for n in range(count)]
    return [CAPITAL + s for s in itertools.accumulate(steps)]


def verdict(values: list[Decimal], **changes: Any) -> models.BotTrackVerdict:
    given_: dict[str, Any] = {
        "capital": CAPITAL, "values": values, "leads": [v - CAPITAL for v in values],
        "holding": CAPITAL, "known": True, "trades": 100,
        "compared": 1, "real_prices": True,
    } | changes  # fmt: skip
    return judge(**given_)[0]


def test_the_pass_mark_is_the_one_that_was_written_down() -> None:
    """Changing a number needs a new version, so this test names both."""
    fixed = (track.PASS_MARK, track.MIN_DAYS, track.MIN_TRADES, track.CHANCE)
    assert fixed == ("bot-pass-mark@1", 30, 100, 0.05)


def test_each_way_to_miss_the_pass_mark_has_its_own_name() -> None:
    good = days("100", wobble="50")
    assert verdict(good) is V.EARNED_SO_FAR
    assert verdict(good[:29]) is V.TOO_EARLY
    assert verdict(good, trades=99) is V.TOO_EARLY
    assert verdict(days("-100", wobble="50")) is V.NO_GAIN
    assert verdict(days("0", count=40)) is V.NO_GAIN, "exactly the capital is no gain"
    assert verdict(good, holding=good[-1]) is V.BEHIND_HOLDING
    assert verdict(good, holding=None) is V.NOT_KNOWN
    assert verdict(good, known=False) is V.NOT_KNOWN
    assert verdict(good, real_prices=False) is V.GENERATED_PRICES
    assert verdict(days("100", wobble="5000")) is V.COULD_BE_LUCK
    assert verdict(days("100")) is V.COULD_BE_LUCK, "days that are all alike are no real market"


def test_a_rising_market_alone_does_not_pass() -> None:
    """A bot that only holds, with a little luck, is ahead of cash by far and of holding by a
    hair. It fails on its lead over holding."""
    market = days("500", wobble="100")
    noise = [D(n) for n in (40, -30, 25, -45, 10)] * 8
    values = [m + n for m, n in zip(market, noise, strict=True)]
    leads = [v - m for v, m in zip(values, market, strict=True)]
    assert verdict(values, leads=leads, holding=market[-1]) is V.COULD_BE_LUCK
    assert verdict(market, leads=leads[:29], holding=CAPITAL) is V.TOO_EARLY


def test_the_more_bots_are_compared_the_more_is_asked() -> None:
    values = days("100", wobble="280")
    assert verdict(values, compared=1) is V.EARNED_SO_FAR
    assert verdict(values, compared=50) is V.COULD_BE_LUCK


amounts = st.decimals(min_value=1, max_value=1_000_000, places=2)


@given(values=st.lists(amounts, min_size=1, max_size=60), trades=st.integers(0, 300), compared=st.integers(1, 200), holding=st.none() | amounts)  # fmt: skip
def test_nothing_that_lost_or_trails_ever_passes(values: list[Decimal], trades: int, compared: int, holding: Decimal | None) -> None:  # fmt: skip
    got = verdict(values, trades=trades, compared=compared, holding=holding)
    if got is V.EARNED_SO_FAR:
        assert len(values) >= 30 and trades >= 100
        assert holding is not None and values[-1] > max(CAPITAL, holding)
    fall = worst_fall_pct(CAPITAL, values)
    assert 0 <= fall <= 100
    assert fall >= ((CAPITAL - min(values)) * 100 / CAPITAL).quantize(D("0.01")) - D("0.01")


@given(price=amounts, capital=amounts)
def test_holding_at_an_unchanged_price_costs_exactly_the_charges(price: Decimal, capital: Decimal) -> None:  # fmt: skip
    worth = track.held_worth(capital, {"a": price}, {"a": price}, "INR")
    first = estimate_fees(capital, "INR").total
    assert worth <= capital
    assert abs(capital - worth - first - estimate_fees(capital - first, "INR").total) <= D("0.02")


def test_the_look_back_reaches_over_a_closed_weekend() -> None:
    assert max(back for _, _, back in track._LOOKS) >= timedelta(days=4)
