"""AT-06.15, books that do not reconcile: a venue statement shows cash the platform's books
do not have. Until a later statement agrees with the books, the account takes no new
exposure. The ledger finds the difference and says when it is over; risk only listens.
Everything here is simulated."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

pytestmark = [pytest.mark.at("AT-06"), pytest.mark.req("V3-12.02")]


async def statement(platform: Any, ws: Any, day: int, cash: str) -> dict[str, Any]:
    """Hand in a statement for one past day on which nothing was traded."""
    finding: dict[str, Any] = await platform.call(
        "reconcileVenueStatement", ws.manager, account_id=ws.account,
        json={
            "venue": "PAPER", "origin": "USER_PROVIDED",
            "period_start": f"2020-01-{day:02}T00:00:00Z", "period_end": f"2020-01-{day + 1:02}T00:00:00Z",
            "trades": [], "cash": [{"amount": cash, "currency": "INR"}],
        },
    )  # fmt: skip
    ws.own(finding["statement_reconciliation_id"])
    return finding


async def placed(platform: Any, ws: Any, **fields: Any) -> dict[str, Any]:
    order: dict[str, Any] = await platform.call("submitOrder", ws.manager, json=await ws.order(**fields))  # fmt: skip
    ws.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
    return order


@pytest.mark.scenario("AT-06.15")
async def test_an_account_whose_books_do_not_reconcile_takes_no_new_exposure_until_it_is_cleared(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    bought = await placed(p, ws)
    assert bought["state"] == "FILLED", bought
    resting = await ws.resting_order()
    for _ in range(2):
        await p.deliver()

    # The statement shows cash the books do not have: somebody moved money outside the platform.
    first = await statement(p, ws, 1, "123456.78")
    assert first["status"] == "EXCEPTION" and first["external_activity_ids"], first
    [difference] = [b for b in first["breaks"] if b["kind"] == "CASH_DIFFERS"]
    for _ in range(3):
        await p.deliver()
    shown = await p.call("getPortfolio", ws.manager, account_id=ws.account)
    assert shown["reconciliation_status"] == "EXCEPTION"

    # Nothing new that adds exposure, and what was resting to add exposure is cancelled.
    refused = await placed(p, ws)
    assert refused["state"] == "RISK_REJECTED" and refused["venue_order_id"] is None
    assert "INCOMPLETE_EVIDENCE" in refused["reason_codes"] and refused["simulated"] is True
    decision = await p.call("reserveRisk", await p.service("oms", ws.tenant_id), json=await ws.intent())  # fmt: skip
    assert [c["check"] for c in decision["checks"] if not c["passed"]] == ["books_reconciled"]
    seen = await p.call("getOrder", ws.manager, order_id=resting["order_id"])
    assert seen["state"] == "CANCELED"
    # Getting out stays possible, and another account of the workspace is not held back.
    sold = await placed(p, ws, side="SELL", quantity=bought["intent"]["quantity"])
    assert sold["state"] == "FILLED", sold
    assert (await ws.reserve(account_id=await ws.another_account()))["outcome"] == "APPROVED"

    # A statement that still differs lifts nothing. One that agrees with the books does.
    await statement(p, ws, 2, "123456.78")
    for _ in range(2):
        await p.deliver()
    assert (await placed(p, ws))["state"] == "RISK_REJECTED"
    agreed = await statement(p, ws, 3, str(Decimal(difference["ledger"])))
    assert agreed["status"] == "RECONCILED", agreed
    for _ in range(3):
        await p.deliver()
    again = await placed(p, ws)
    assert again["state"] == "FILLED", again
    # Risk resolved nothing by itself: every case it holds was closed by the ledger's word.
    cases = p.sql(
        "SELECT status, resolved_at IS NOT NULL FROM risk.reconciliation_cases WHERE tenant_id = %s",
        [ws.tenant_id],
    )
    assert cases and all(row == ("RESOLVED", True) for row in cases), cases
