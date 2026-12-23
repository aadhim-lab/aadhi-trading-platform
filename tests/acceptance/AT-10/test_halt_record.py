"""AT-10, operations: what a halt leaves on record."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest


@pytest.mark.at("AT-10")
@pytest.mark.req("V3-11.10", "V3-11.12")
@pytest.mark.scenario("AT-10.06")
async def test_a_halt_records_who_when_why_and_what_it_stopped(
    platform: Any, organisation: Any
) -> None:
    """Two approved orders are open when a manager halts the account. The halt names the
    manager, the time, the reason, the scope and the two orders it caught; lifting it adds
    who, when and why and changes none of that; and both are published as events."""
    ws = organisation
    for _ in range(2):
        assert (await ws.reserve())["outcome"] == "APPROVED"
    started = platform.market_clock()
    halt = await ws.halt(ws.manager)
    assert halt["created_by"] == ws.manager.user_id
    assert started <= datetime.fromisoformat(halt["created_at"]) <= platform.market_clock()
    assert halt["reason"] == "Acceptance test"
    assert (halt["scope"], halt["scope_id"]) == ("ACCOUNT", ws.account)
    assert halt["open_orders_at_halt"] == 2 and halt["status"] == "ACTIVE"
    refused = await ws.reserve()
    assert refused["outcome"] == "REJECTED" and "HALTED" in refused["reason_codes"]

    lifted = await platform.call(
        "resumeHalt", ws.officer, halt_id=halt["halt_id"],
        json={"approval_note": "Positions checked.", "reconciliation_confirmed": True},
    )  # fmt: skip
    assert lifted["resumed_by"] == ws.officer.user_id and lifted["resumed_at"]
    assert lifted["resume_note"] == "Positions checked."
    [kept] = (await platform.call("listHalts", ws.officer))["items"]
    unchanged = ("halt_id", "created_by", "created_at", "reason", "scope", "scope_id",
                 "open_orders_at_halt", "kill_epoch", "signature")  # fmt: skip
    assert {k: kept[k] for k in unchanged} == {k: halt[k] for k in unchanged}
    events = platform.sql(
        "SELECT envelope->'payload'->>'status' FROM risk.outbox "
        "WHERE topic = 'risk.halt/v1' AND tenant_id = %s ORDER BY outbox_id",
        [ws.tenant_id],
    )
    assert events == [("ACTIVE",), ("RESUMED",)]
