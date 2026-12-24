"""AT-03, data integrity: corporate actions a person records from their own statements.

Prices are not adjusted by any service yet, so nothing here is evidence for AT-03.04."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from .._platform import tradebook

D = Decimal


@pytest.mark.at("AT-03")
@pytest.mark.req("V3-02.02", "V3-07.03", "V3-12.01")
@pytest.mark.scenario("AT-03.09")
async def test_a_recorded_action_carries_the_holding_and_can_be_undone(
    platform: Any, organisation: Any
) -> None:
    """Ten imported shares become twenty at a two-for-one split and thirty after a bonus of
    one for two, at the same total cost. A dividend is booked as income on the shares then
    held, and an action from before the purchase changes nothing. Another workspace with the
    same shares keeps its ten, and after the actions are removed the first has its ten back."""
    p, ws = platform, organisation
    other = await (await type(ws).create(p)).open_accounts()
    for one in (ws, other):
        job = await p.call(
            "createImport", one.manager, file=tradebook(10),
            data={"account_id": one.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
        )  # fmt: skip
        await p.call("confirmImport", one.manager, import_id=job["import_id"])
    await p.deliver()

    async def held(one: Any) -> tuple[Decimal, Decimal, str]:
        found = await p.call("listPositions", one.manager, account_id=one.imported)
        [position] = found["items"]
        return (
            D(position["quantity"]),
            D(position["cost_basis"]["amount"]),
            position["instrument_id"],
        )

    quantity, cost, share = await held(ws)
    assert (quantity, cost) == (10, D("23315"))
    recorded = []

    async def record(**terms: Any) -> None:
        made = await p.call(
            "recordCorporateAction", ws.manager, json={"instrument_id": share, **terms}
        )
        recorded.append(made["corporate_action_id"])
        await p.deliver()

    await record(type="SPLIT", ex_date="2026-10-01", ratio_new=5, ratio_old=1)
    assert (await held(ws))[:2] == (10, cost), "bought after it"
    await record(type="SPLIT", ex_date="2026-11-10", ratio_new=2, ratio_old=1)
    assert (await held(ws))[:2] == (20, cost)
    await record(type="BONUS", ex_date="2026-11-20", ratio_new=1, ratio_old=2)
    assert (await held(ws))[:2] == (30, cost)
    await record(type="DIVIDEND", ex_date="2026-11-25", cash_per_share="5.50")
    assert (await held(ws))[:2] == (30, cost)
    entries = await p.call("listLedgerEntries", ws.manager, account_id=ws.imported)
    paid = [e for e in entries["items"] if "dividend" in e["ledger_account"]]
    assert [(D(e["amount"]["amount"]), e["direction"]) for e in paid] == [(D("165"), "CREDIT")]

    assert (await held(other))[:2] == (10, cost), "it belongs to one workspace"
    listed = await p.call("listCorporateActions", other.manager, params={"instrument_id": share})
    assert listed["items"] == []

    for action in reversed(recorded):
        await p.call("removeCorporateAction", ws.manager, corporate_action_id=action)
        await p.deliver()
    assert (await held(ws))[:2] == (10, cost)
