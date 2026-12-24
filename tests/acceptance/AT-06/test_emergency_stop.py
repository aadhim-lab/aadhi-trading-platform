"""AT-06, the emergency stop on the whole platform: it is stored once, outlives a restart,
needs nothing but the risk service, and is lifted only by an authorised person who confirms
that the books are reconciled. Everything here is simulated."""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = [pytest.mark.at("AT-06"), pytest.mark.req("V3-11.12", "V3-13.11")]

LIFT = {"approval_note": "Checked and reconciled.", "reconciliation_confirmed": True}


async def stop_workspace(platform: Any, ws: Any, key: str) -> Any:
    return await platform.ask(
        "createHalt", ws.officer,
        json={"scope": "TENANT", "reason": "Acceptance test"},
        headers={"Idempotency-Key": key},
    )  # fmt: skip


async def refused_as_halted(platform: Any, ws: Any, order: dict[str, Any] | None = None) -> bool:
    """A new order is recorded as refused by risk, never sent to the venue, and the reason
    given is the halt. The order is built beforehand when market data cannot be reached."""
    placed = await platform.call("submitOrder", ws.manager, json=order or await ws.order())
    ws.own(placed["order_id"], placed["intent"]["intent_id"], placed["intent"]["decision_id"])
    return (
        placed["state"] == "RISK_REJECTED"
        and placed["reason_codes"][0] == "HALTED"
        and placed["venue_order_id"] is None
        and placed["simulated"] is True
    )


async def preview_says_halted(platform: Any, ws: Any) -> bool:
    seen = await platform.call(
        "previewRisk", await platform.service("oms", ws.tenant_id), json=await ws.intent()
    )
    return seen["would_be_accepted"] is False and seen["reason_codes"] == ["HALTED"]


async def state_of(platform: Any, ws: Any, order: dict[str, Any]) -> str:
    seen = await platform.call("getOrder", ws.manager, order_id=order["order_id"])
    return str(seen["state"])


@pytest.mark.scenario("AT-06.09")
async def test_a_halt_sent_twice_is_one_halt_and_it_outlives_a_restart(
    platform: Any, organisation: Any
) -> None:
    """The same stop sent twice is stored once. The resting order is cancelled, and a new
    process of the order manager, which remembers nothing, still refuses new orders."""
    ws = organisation
    order = await ws.resting_order()
    first = await stop_workspace(platform, ws, "acceptance-stop-once-0001")
    again = await stop_workspace(platform, ws, "acceptance-stop-once-0001")
    assert first.status_code == 201, first.text
    assert again.is_success and again.json()["halt_id"] == first.json()["halt_id"]
    ws.own(first.json()["halt_id"])
    [(stored,)] = platform.sql(
        "SELECT count(*) FROM risk.halts WHERE tenant_id = %s AND status = 'ACTIVE'",
        [ws.tenant_id],
    )
    assert stored == 1
    assert first.json()["status"] == "ACTIVE" and first.json()["created_by"] == ws.officer.user_id

    assert first.json()["signature"] and first.json()["signing_key_id"], "signed by risk"

    for _ in range(2):
        await platform.work()
    assert await state_of(platform, ws, order) == "CANCELED"
    assert await refused_as_halted(platform, ws) and await preview_says_halted(platform, ws)

    await platform.restart_oms()
    assert await refused_as_halted(platform, ws)
    assert await state_of(platform, ws, order) == "CANCELED"


@pytest.mark.scenario("AT-06.10")
async def test_only_an_authorised_person_who_confirms_reconciliation_lifts_a_halt(
    platform: Any, organisation: Any
) -> None:
    """Stopping is easy and lifting is not: the person who trades cannot lift the stop, and
    a risk officer must confirm that orders and positions are reconciled. Lifting brings
    nothing back by itself: the cancelled order stays cancelled."""
    ws = organisation
    order = await ws.resting_order()
    halt = await ws.halt(ws.manager)
    for _ in range(2):
        await platform.work()

    by_trader = await platform.ask("resumeHalt", ws.manager, halt_id=halt["halt_id"], json=LIFT)
    assert by_trader.status_code == 403, by_trader.text
    unconfirmed = await platform.ask(
        "resumeHalt", ws.officer, halt_id=halt["halt_id"],
        json={**LIFT, "reconciliation_confirmed": False},
    )  # fmt: skip
    assert unconfirmed.status_code in (400, 422), unconfirmed.text
    assert await refused_as_halted(platform, ws)

    lifted = await platform.call("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=LIFT)
    assert lifted["status"] == "RESUMED" and lifted["resumed_by"] == ws.officer.user_id
    for _ in range(2):
        await platform.work()
    assert await state_of(platform, ws, order) == "CANCELED"
    accepted = await platform.call("submitOrder", ws.manager, json=await ws.order())
    ws.own(accepted["order_id"], accepted["intent"]["intent_id"], accepted["intent"]["decision_id"])
    assert accepted["simulated"] is True


@pytest.mark.req("V3-10.06")
@pytest.mark.scenario("AT-06.11")
async def test_a_halt_is_not_lifted_while_an_order_has_an_unknown_outcome(
    platform: Any, organisation: Any
) -> None:
    """An order whose outcome is not known may still fill. Until it is reconciled the halt
    stays, whoever asks."""
    ws = organisation
    oms = await platform.service("oms", ws.tenant_id)
    held = await ws.reserve()
    reservation = held["reservation"]["reservation_id"]
    ws.own(reservation, held["risk_decision_id"])
    await platform.call(
        "markRiskReservationUnknown", oms, reservation_id=reservation,
        json={"evidence_ref": "acceptance"},
    )  # fmt: skip
    halt = await ws.halt(ws.manager)

    early = await platform.ask("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=LIFT)
    assert early.status_code == 409 and "UNKNOWN_ORDER" in early.text, early.text
    assert await refused_as_halted(platform, ws)

    await platform.call(
        "releaseRiskReservation", oms, reservation_id=reservation,
        json={"reason": "CANCELED", "evidence_ref": "reconciled"},
    )  # fmt: skip
    lifted = await platform.call("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=LIFT)
    assert lifted["status"] == "RESUMED"


@pytest.mark.req("V3-04.16", "V3-04.06")
@pytest.mark.scenario("AT-06.12")
async def test_the_stop_needs_nothing_but_the_risk_service(
    platform: Any, organisation: Any
) -> None:
    """The service that knows about people's plans, usage and alerts is gone, and so are
    market data and research. The person who trades still stops their own account, the stop
    holds at once, and the resting order is cancelled."""
    ws = organisation
    order = await ws.resting_order()
    next_order = await ws.order()
    gone = {"control", "data", "research", "assistant"}
    platform.down |= gone
    try:
        halt = await ws.halt(ws.manager)
        assert halt["status"] == "ACTIVE"
        [(active,)] = platform.sql(
            "SELECT count(*) FROM risk.halts WHERE tenant_id = %s AND status = 'ACTIVE'",
            [ws.tenant_id],
        )
        assert active == 1
        for _ in range(2):
            await platform.work()
        assert await state_of(platform, ws, order) == "CANCELED"
        assert await refused_as_halted(platform, ws, next_order)
    finally:
        platform.down -= gone
    assert await refused_as_halted(platform, ws) and await preview_says_halted(platform, ws)
