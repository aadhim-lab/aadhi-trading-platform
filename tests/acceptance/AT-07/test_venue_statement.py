"""AT-07, a statement of the venue against the books, on the whole running platform.

The statement is made from what the simulated venue reported to the order manager, and the
books are the ledger's own, so the two agree only if every fill was booked right. Then one
error at a time is planted in the statement, and all of them together.
"""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-07")
D = Decimal


def found(result: dict[str, Any]) -> list[tuple[str, str | None]]:
    return sorted((b["kind"], b.get("field")) for b in result["breaks"])


@pytest.mark.scenario("AT-07.08")
@pytest.mark.req("V3-12.02")
async def test_every_error_planted_in_a_venue_statement_is_found(
    platform: Any, organisation: Any
) -> None:
    """Five simulated trades, their fees, the holding and the cash agree with the venue's statement. Each of ten planted errors is then found and named, alone and all together, with nothing else reported, and the books are not changed to make the sides agree."""
    ws, p = organisation, platform
    fills = []
    for side, quantity in [("BUY", "0.0005")] * 3 + [("SELL", "0.0005"), ("BUY", "0.001")]:
        order = await p.call(
            "submitOrder", ws.manager, json=await ws.order(side=side, quantity=quantity)
        )
        assert order["state"] == "FILLED", order
        fills += order["fills"]
    await p.deliver()
    assert len(fills) == 5
    statement = ws.venue_statement(fills, cash=D(500000))

    async def compare(given: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = await p.call(
            "reconcileVenueStatement", ws.manager, account_id=ws.account, json=given
        )
        assert result["simulated"] is True
        assert result["status"] == ("EXCEPTION" if result["breaks"] else "RECONCILED")
        return result

    agreed = await compare(statement)
    assert found(agreed) == [], agreed
    assert set(agreed["compared"]) == {"TRADES", "POSITIONS", "CASH"}
    assert (agreed["statement_trades"], agreed["ledger_trades"], agreed["matched_trades"]) == (5, 5, 5)  # fmt: skip
    before = [
        await p.call(name, ws.manager, account_id=ws.account)
        for name in ("listLedgerEntries", "listPositions")
    ]

    def missing(s: dict[str, Any]) -> None:
        del s["trades"][0]

    def invented(s: dict[str, Any]) -> None:
        s["trades"].append({**fills_as_given[0], "venue_execution_id": "NOT-OURS"})

    def twice(s: dict[str, Any]) -> None:
        s["trades"].append(copy.deepcopy(s["trades"][-1]))

    def quantity(s: dict[str, Any]) -> None:
        s["trades"][1]["quantity"] = "0.0006"

    def price(s: dict[str, Any]) -> None:
        s["trades"][1]["price"]["amount"] = str(D(s["trades"][1]["price"]["amount"]) + D("0.01"))

    def fees(s: dict[str, Any]) -> None:
        s["trades"][2]["fees"]["amount"] = str(D(s["trades"][2]["fees"]["amount"]) + D("0.01"))

    def side(s: dict[str, Any]) -> None:
        s["trades"][2]["side"] = "SELL"

    def moment(s: dict[str, Any]) -> None:
        s["trades"][3]["executed_at"] = s["period_start"]

    def position(s: dict[str, Any]) -> None:
        s["positions"][0]["quantity"] = str(D(s["positions"][0]["quantity"]) + D("0.00001"))

    def cash(s: dict[str, Any]) -> None:
        s["cash"][0]["amount"] = str(D(s["cash"][0]["amount"]) - D("0.01"))

    fills_as_given = copy.deepcopy(statement["trades"])
    planted = [
        (quantity, ("TRADE_DIFFERS", "quantity")),
        (price, ("TRADE_DIFFERS", "price")),
        (fees, ("TRADE_DIFFERS", "fees")),
        (side, ("TRADE_DIFFERS", "side")),
        (moment, ("TRADE_DIFFERS", "executed_at")),
        (position, ("POSITION_DIFFERS", "quantity")),
        (cash, ("CASH_DIFFERS", "INR")),
        (twice, ("DUPLICATE_IN_STATEMENT", None)),
        (invented, ("TRADE_NOT_IN_LEDGER", None)),
        (missing, ("TRADE_NOT_IN_STATEMENT", None)),
    ]
    together = copy.deepcopy(statement)
    for plant, expected in planted:
        alone = copy.deepcopy(statement)
        plant(alone)
        result = await compare(alone)
        assert found(result) == [expected], (plant.__name__, result["breaks"])
        assert result["breaks"][0]["detail"]
        plant(together)
    everything = await compare(together)
    assert found(everything) == sorted(expected for _, expected in planted)

    after = [
        await p.call(name, ws.manager, account_id=ws.account)
        for name in ("listLedgerEntries", "listPositions")
    ]
    assert after[0] == before[0], "the books changed to agree with a statement"
    assert [r["quantity"] for r in after[1]["items"]] == [r["quantity"] for r in before[1]["items"]]
    kept = (await p.call("listStatementReconciliations", ws.manager, account_id=ws.account))["items"]  # fmt: skip
    assert len(kept) == 1 + len(planted) + 1


@pytest.mark.scenario("AT-07.09")
@pytest.mark.req("V3-12.02")
async def test_a_trade_made_outside_the_platform_is_reported_once(
    platform: Any, organisation: Any
) -> None:
    """The statement of the venue has a purchase that no order of the platform made. It is listed as outside activity with its size and price, a case is published for it once, and the portfolio says that the books do not agree. A second statement does not report it again, and the books keep only what the platform did."""
    ws, p = organisation, platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order(quantity="0.0005"))
    await p.deliver()
    assert (await p.call("getPortfolio", ws.manager, account_id=ws.account))["reconciliation_status"] != "EXCEPTION"  # fmt: skip
    booked = await p.call("listLedgerEntries", ws.manager, account_id=ws.account)

    ours = order["fills"][0]
    outside = {**ours, "venue_execution_id": "MADE-ELSEWHERE", "quantity": "0.0003"}
    for _ in range(2):
        statement = ws.venue_statement([ours, outside], cash=D(500000))
        await p.call("reconcileVenueStatement", ws.manager, account_id=ws.account, json=statement)
        await p.deliver()
    [seen] = (await p.call("listExternalActivity", ws.manager, account_id=ws.account))["items"]
    assert (seen["kind"], seen["status"], seen["venue_execution_id"]) == ("TRADE", "OPEN", "MADE-ELSEWHERE")  # fmt: skip
    assert (seen["side"], D(seen["quantity"])) == ("BUY", D("0.0003"))
    assert D(seen["price"]["amount"]) == D(ours["price"]["amount"])
    assert cases(p, ws) == [("reconcile.exception/v1", "UNKNOWN_FILL")]
    portfolio = await p.call("getPortfolio", ws.manager, account_id=ws.account)
    assert portfolio["reconciliation_status"] == "EXCEPTION"
    assert await p.call("listLedgerEntries", ws.manager, account_id=ws.account) == booked


@pytest.mark.scenario("AT-07.09")
@pytest.mark.req("V3-12.02")
async def test_money_moved_outside_the_platform_is_reported_until_the_sides_agree(
    platform: Any, organisation: Any
) -> None:
    """Every trade agrees, but the venue holds 10,000 more than the books: a deposit nobody told the platform about. It is reported as a deposit of that amount, and is closed when a later statement agrees with the books again."""
    ws, p = organisation, platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order(quantity="0.0005"))
    await p.deliver()

    async def state(cash: str) -> tuple[Any, str]:
        statement = ws.venue_statement(order["fills"], cash=D(cash))
        await p.call("reconcileVenueStatement", ws.manager, account_id=ws.account, json=statement)
        await p.deliver()
        [seen] = (await p.call("listExternalActivity", ws.manager, account_id=ws.account))["items"]
        portfolio = await p.call("getPortfolio", ws.manager, account_id=ws.account)
        return seen, portfolio["reconciliation_status"]

    seen, books = await state("510000")
    assert (seen["kind"], seen["status"], books) == ("DEPOSIT", "OPEN", "EXCEPTION")
    assert D(seen["amount"]["amount"]) == 10000
    seen, books = await state("500000")
    assert (seen["status"], books) == ("RESOLVED", "RECONCILED")
    assert cases(p, ws) == [
        ("reconcile.exception/v1", "CASH_MISMATCH"), ("reconcile.resolved/v1", "CASH_MISMATCH"),
    ]  # fmt: skip


def cases(p: Any, ws: Any) -> list[tuple[str, str]]:
    """The reconciliation cases the ledger published for this workspace, oldest first."""
    return [
        (topic, kind)
        for topic, kind in p.sql(
            "SELECT envelope->>'event_type', envelope->'payload'->>'kind' FROM ledger.outbox "
            "WHERE tenant_id = %s AND envelope->>'event_type' IN ('reconcile.exception/v1', 'reconcile.resolved/v1') ORDER BY envelope->>'event_time'",
            [ws.tenant_id],
        )
    ]
