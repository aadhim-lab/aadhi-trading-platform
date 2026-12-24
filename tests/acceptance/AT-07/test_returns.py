"""AT-07, financial accuracy: the returns and reports a person reads."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models

pytestmark = pytest.mark.at("AT-07")

STARTING_CASH = Decimal(500000)


def money(value: dict[str, Any]) -> Decimal:
    return Decimal(value["amount"])


@pytest.mark.scenario("AT-07.11")
@pytest.mark.req("V3-12.04", "V3-06.12")
async def test_returns_follow_their_formulas_and_starting_cash_is_not_profit(
    platform: Any, organisation: Any
) -> None:
    """Buy, wait for the price to move, sell half. Every figure is worked out here from the
    recorded fills and the served price: realised is the sale against first-in cost,
    unrealised is the price against what is left, net takes off the fees, and equity is
    the starting cash plus net, to the last digit."""
    ws, who = organisation, organisation.manager

    async def portfolio() -> dict[str, Any]:
        await platform.deliver()
        found: dict[str, Any] = await platform.call("getPortfolio", who, account_id=ws.account)
        return found

    before = await portfolio()
    assert money(before["equity"]) == STARTING_CASH
    for figure in ("realized_pnl", "unrealized_pnl", "net_pnl", "fees_paid"):
        assert money(before[figure]) == 0, f"starting cash counted in {figure}"

    bought = await platform.call("submitOrder", who, json=await ws.order())
    platform.advance(minutes=30)
    half = str(Decimal(bought["filled_quantity"]) / 2)
    sold = await platform.call("submitOrder", who, json=await ws.order(side="SELL", quantity=half))
    assert (bought["state"], sold["state"]) == ("FILLED", "FILLED"), sold

    # The market goes on while two answers are fetched. Compare two made at the same price.
    async def positions() -> list[dict[str, Any]]:
        found = await platform.call("listPositions", who, account_id=ws.account)
        return list(found["items"])

    for _ in range(5):
        after = await portfolio()
        [position], again = await positions(), await portfolio()
        if after["unrealized_pnl"] == again["unrealized_pnl"]:
            break
    fills = bought["fills"] + sold["fills"]
    cost = {
        side: sum(Decimal(f["quantity"]) * money(f["price"]) for f in fills if f["side"] == side)
        for side in ("BUY", "SELL")
    }
    fees = sum(Decimal(f["fees"]["total"]) for f in fills)
    left = Decimal(position["quantity"])
    assert left == Decimal(half)
    entry = cost["BUY"] / Decimal(bought["filled_quantity"])
    realized = cost["SELL"] - entry * Decimal(half)
    unrealized = left * (money(position["market_price"]) - entry)
    assert realized != 0 and unrealized != 0, "the price moved, so the test means something"
    assert money(position["realized_pnl"]) == realized
    assert money(position["unrealized_pnl"]) == unrealized
    assert money(after["realized_pnl"]) == realized
    assert money(after["fees_paid"]) == fees
    [cash] = after["cash"]
    assert money(cash) == STARTING_CASH - cost["BUY"] + cost["SELL"] - fees
    assert money(after["net_pnl"]) == realized + unrealized - fees
    assert money(after["equity"]) == STARTING_CASH + money(after["net_pnl"])
    assert after["simulated"] is True and after["prices_as_of"] and after["as_of"]


@pytest.mark.scenario("AT-07.12")
@pytest.mark.req("V3-12.06")
async def test_a_report_is_a_frozen_snapshot_behind_an_expiring_link(
    platform: Any, organisation: Any
) -> None:
    """A report made before a trade is the same bytes after it, matches its recorded hash
    and names its layout version and time. A colleague without the account and another
    organisation cannot fetch it, and once expired nobody can."""
    ws, who = organisation, organisation.manager

    async def make() -> dict[str, Any]:
        report: dict[str, Any] = await platform.call(
            "createReport", who,
            json={"kind": "LEDGER", "format": "JSON", "account_id": ws.account},
        )  # fmt: skip
        return report

    async def fetch(caller: Any, report: dict[str, Any]) -> Any:
        return await platform.ask("downloadReport", caller, report_id=report["report_id"])

    report = await make()
    first = await fetch(who, report)
    assert first.is_success and first.json()["simulated"] is True
    assert hashlib.sha256(first.content).hexdigest() == report["content_sha256"]
    assert report["schema"].endswith("/v1") and report["created_at"] < report["expires_at"]

    await platform.call("submitOrder", who, json=await ws.order())
    await platform.deliver()
    assert (await fetch(who, report)).content == first.content
    newer = await make()
    assert newer["row_count"] > report["row_count"]
    assert newer["content_sha256"] != report["content_sha256"]

    colleague = await platform.member(ws.admin, models.Role.RESEARCHER)
    outsider = await type(ws).create(platform)
    for caller in (colleague, outsider.manager):
        assert (await fetch(caller, report)).status_code in {403, 404}

    platform.sql(  # time passes
        "UPDATE ledger.reports SET record = jsonb_set(record, '{report,expires_at}', to_jsonb(%s::text)) "
        "WHERE report_id = %s",
        [report["created_at"], report["report_id"]],
    )
    gone = await fetch(who, report)
    assert gone.status_code in {404, 409, 410}, gone.text
    shown = await platform.call("getReport", who, report_id=report["report_id"])
    assert not shown.get("download_url")
