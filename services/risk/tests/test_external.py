"""Trades placed outside the platform and imported count in the exposure limits are checked on."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk import external
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .conftest import World, failed

D = Decimal
URL = "/internal/v1/risk/events"


def trade(world: World, **fields: Any) -> models.ImportedTrade:
    base: dict[str, Any] = {
        "trade_id": new_id("trade"),
        "account_id": world.account,
        "import_id": new_id("import"),
        "source_row": 2,
        "row_sha256": "a" * 64,
        "instrument_id": world.instrument,
        "side": "BUY",
        "quantity": "100",
        "price": {"amount": "100.00", "currency": "INR"},
        "executed_at": world.h.clock().isoformat(),
        "source_confidence": "USER_IMPORTED",
    }
    return models.ImportedTrade.model_validate(base | fields)


def envelope(world: World, payload: models.ImportedTrade, **changes: Any) -> dict[str, Any]:
    event = new_event(
        "import.trade/v1", payload, producer="ingress", correlation_id="import",
        sequence=0, tenant_id=world.tenant, event_time=world.h.clock(), simulated=False,
    )  # fmt: skip
    wire: dict[str, Any] = event.to_wire()
    return wire | changes


def deliver(world: World, *events: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    sender = headers or world.h.service(world.tenant, "ingress")
    return world.client.post(URL, headers=sender | world.key(), json={"events": list(events)})


def position(world: World, account: str | None = None) -> tuple[Decimal, Decimal] | None:
    rows = world.sql("SELECT quantity, average_cost FROM positions WHERE account_id = %s AND instrument_id = %s", [account or world.account, world.instrument])  # fmt: skip
    return (rows[0][0], rows[0][1]) if rows else None


@pytest.mark.req("V3-01.12")
def test_a_trade_placed_elsewhere_counts_against_the_limits(world: World) -> None:
    world.set_policy()  # a position may be worth 200,000
    assert world.reserve(quantity="1000", limit_price="100.00")["outcome"] == "APPROVED"
    world.step(world.sql("SELECT reservation_id FROM reservations WHERE account_id = %s", [world.account])[0][0], "release", reason="CANCELED")  # fmt: skip

    bought = trade(world, quantity="1500", price={"amount": "98.00", "currency": "INR"})
    answer = deliver(world, envelope(world, bought))
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"received": 1, "applied": 1, "duplicates": 0, "parked": 0}
    assert position(world) == (D("1500"), D("98"))

    # 1,500 held at a mark of 100 is 150,000: another 1,000 would pass the position limit.
    refused = world.reserve(quantity="1000", limit_price="100.00")
    assert refused["outcome"] == "REJECTED" and "max_position_notional" in failed(refused)
    fits = world.reserve(quantity="400", limit_price="100.00")
    assert (fits["outcome"], fits["reason_codes"], failed(fits)) == ("APPROVED", ["OK"], set())
    # Selling what was bought elsewhere reduces the position, so it is allowed.
    assert world.reserve(side="SELL", quantity="900", limit_price="100.05")["outcome"] == "APPROVED"  # fmt: skip


@pytest.mark.req("V3-01.12")
def test_a_trade_delivered_twice_counts_once(world: World) -> None:
    bought = trade(world)
    first = envelope(world, bought)
    assert deliver(world, first).json()["applied"] == 1
    assert deliver(world, first).json() == {"received": 1, "applied": 0, "duplicates": 1, "parked": 0}  # fmt: skip
    # The same trade under a new event is still the same trade.
    assert deliver(world, envelope(world, bought)).json()["duplicates"] == 1
    assert position(world) == (D("100"), D("100"))
    sold = trade(world, side="SELL", quantity="40", price={"amount": "110.00", "currency": "INR"})
    both = deliver(world, envelope(world, sold), first)
    assert both.json() == {"received": 2, "applied": 1, "duplicates": 1, "parked": 0}
    assert position(world) == (D("60"), D("100"))
    assert world.sql("SELECT realized_pnl FROM positions WHERE account_id = %s", [world.account])[0][0] == D("400")  # fmt: skip


@pytest.mark.req("V3-01.12")
def test_a_correction_takes_the_earlier_trade_out_again(world: World) -> None:
    wrong = trade(world, quantity="100")
    deliver(world, envelope(world, wrong))
    right = trade(world, quantity="10", supersedes=wrong.trade_id)
    assert deliver(world, envelope(world, right)).json()["applied"] == 1
    assert position(world) is not None and position(world)[0] == D("10")  # type: ignore[index]
    assert world.sql("SELECT status FROM external_trades WHERE trade_id = %s", [wrong.trade_id])[0][0] == "REVERSED"  # fmt: skip
    # A correction can arrive before the trade it corrects. The late trade then changes nothing.
    late = trade(world, side="SELL", quantity="7")
    fixed = trade(world, side="SELL", quantity="3", supersedes=late.trade_id)
    assert deliver(world, envelope(world, fixed)).json()["applied"] == 1
    assert deliver(world, envelope(world, late)).json() == {"received": 1, "applied": 0, "duplicates": 1, "parked": 0}  # fmt: skip
    assert position(world)[0] == D("7")  # type: ignore[index]


@pytest.mark.req("V3-01.12")
def test_a_trade_that_cannot_be_valued_is_kept_and_stops_new_exposure_until_it_is_counted(world: World) -> None:  # fmt: skip
    world.set_policy()
    known = world.h.market.instruments.pop(world.instrument)
    quote = world.h.market.prices[world.instrument]
    held = trade(world, quantity="50")
    answer = deliver(world, envelope(world, held))
    assert answer.json() == {"received": 1, "applied": 0, "duplicates": 0, "parked": 1}
    assert position(world) is None
    world.h.market.instruments[world.instrument] = known
    world.h.market.prices[world.instrument] = quote
    blind = world.reserve(quantity="1")
    assert blind["outcome"] == "REJECTED" and failed(blind) == {"external_trades_counted"}
    assert blind["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
    # The retry counts it once the instrument is known, and trading goes on.
    assert asyncio.run(external.retry_parked(world.h.risk)) == 1
    assert asyncio.run(external.retry_parked(world.h.risk)) == 0
    assert position(world) == (D("50"), D("100"))
    assert world.reserve(quantity="1")["outcome"] == "APPROVED"


@pytest.mark.req("V3-01.12")
def test_a_parked_trade_is_also_tried_again_on_the_next_delivery(world: World) -> None:
    known = world.h.market.instruments.pop(world.instrument)
    deliver(world, envelope(world, trade(world, quantity="50")))
    world.h.market.instruments[world.instrument] = known
    again = deliver(world, envelope(world, trade(world, quantity="5")))
    assert again.json() == {"received": 1, "applied": 2, "duplicates": 0, "parked": 0}
    assert position(world)[0] == D("55")  # type: ignore[index]


@pytest.mark.req("V3-01.12")
def test_when_the_data_service_is_away_nothing_is_guessed_and_the_sender_tries_again(world: World) -> None:  # fmt: skip
    event = envelope(world, trade(world))
    world.h.market.down = True
    assert deliver(world, event).status_code == 503
    assert position(world) is None
    assert world.sql("SELECT count(*) FROM external_trades WHERE account_id = %s", [world.account])[0][0] == 0  # fmt: skip
    world.h.market.down = False
    assert deliver(world, event).json()["applied"] == 1


@pytest.mark.req("V3-01.12")
def test_only_the_import_service_delivers_and_only_for_its_own_tenant(world: World) -> None:
    event = envelope(world, trade(world))
    assert deliver(world, event, headers=world.trader).status_code == 403
    assert deliver(world, event, headers=world.officer).status_code == 403
    assert deliver(world, event, headers=world.oms).status_code == 403
    assert world.client.post(URL, headers=world.key(), json={"events": [event]}).status_code == 401
    other = new_id("tenant")
    assert deliver(world, event, headers=world.h.service(other, "ingress")).status_code == 403
    assert deliver(world, event | {"tenant_id": other}).status_code == 403
    assert deliver(world, event | {"producer": "oms"}).status_code == 403
    assert deliver(world, event | {"event_type": "trade.fill/v1"}).status_code == 422
    assert deliver(world, event | {"payload": {"trade_id": "x"}}).status_code == 422
    assert position(world) is None
    # A trade delivered for one tenant is not a position of another.
    assert deliver(world, event).status_code == 200

    async def seen(tenant: str) -> int:
        async with world.h.db.tenant(tenant) as conn:
            row = await (await conn.execute("SELECT count(*) AS n FROM external_trades")).fetchone()
            return int(row["n"]) if row else -1

    assert asyncio.run(seen(world.tenant)) == 1 and asyncio.run(seen(other)) == 0
