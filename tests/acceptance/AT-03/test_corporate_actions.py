"""AT-03, data integrity: corporate actions.

A split or bonus issue is one record with one exact factor. The ledger applies that factor
to the shares held; the data service applies it to price history when the adjusted view is
asked for. In the beta no instrument has both a holding from before a split and a price
history: imported shares have no prices, and nobody could hold a simulated share before its
simulated split. So AT-03.04 is shown in two halves that meet at the factor on the record."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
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


@pytest.mark.at("AT-03")
@pytest.mark.req("V3-07.03", "V3-02.02", "V3-12.01")
@pytest.mark.scenario("AT-03.04")
async def test_a_split_adjusts_price_history_and_the_holding_by_the_same_factor(
    platform: Any, organisation: Any
) -> None:
    """Price history: the simulated share with a two-for-one split is served as traded by
    default, with the price halving on the ex-date, and restated without the jump when the
    adjusted view is asked for. Holdings: a recorded two-for-one split doubles imported
    shares at the same cost, and the adjusted view of that security names that record, for
    that workspace only. Either way, shares times price is the same before and after."""
    p, ws = platform, organisation
    found = await p.call("listInstruments", ws.manager, params={"q": "SIMRETAIL", "venue": "SIM"})
    retail = found["items"][0]["instrument_id"]
    asked = {"instrument_id": retail, "interval": "1d", "from": "2024-07-08T00:00:00Z", "to": "2024-07-20T00:00:00Z"}  # fmt: skip

    raw = await p.call("getCandles", ws.manager, params=asked)
    assert raw["adjustment"] == "NONE" and raw["adjusted_as_of"] is None
    adjusted = await p.call("getCandles", ws.manager, params={**asked, "adjustment": "SPLITS"})
    assert [c["start"] for c in adjusted["items"]] == [c["start"] for c in raw["items"]]
    schedule = await p.call("listCorporateActions", ws.manager, params={"instrument_id": retail})
    changes = [a for a in schedule["items"] if a["type"] != "DIVIDEND"]
    assert [a["type"] for a in changes] == ["SPLIT", "BONUS"]
    assert adjusted["adjusted_as_of"]["corporate_action_ids"] == [a["corporate_action_id"] for a in changes]  # fmt: skip
    split = changes[0]
    assert (split["ex_date"], split["origin"], split["simulated"]) == ("2024-07-15", "SCHEDULED", True)  # fmt: skip

    def close(page: dict[str, Any], day: str) -> Decimal:
        return D(next(c for c in page["items"] if c["start"].startswith(day))["close"])

    def opened(page: dict[str, Any], day: str) -> Decimal:
        return D(next(c for c in page["items"] if c["start"].startswith(day))["open"])

    assert D("0.4") < opened(raw, "2024-07-15") / close(raw, "2024-07-12") < D("0.6")
    assert D("0.9") < opened(adjusted, "2024-07-15") / close(adjusted, "2024-07-12") < D("1.1")
    # One share on the Friday is, after both actions, three of today's shares.
    later = Fraction(1)
    for action in changes:
        later *= Fraction(action["factor_numerator"], action["factor_denominator"])
    assert later == 3
    worth_then = Fraction(close(raw, "2024-07-12")) * 100
    worth_restated = Fraction(close(adjusted, "2024-07-12")) * 100 * later
    assert abs(worth_then - worth_restated) <= Fraction(D("0.00005")) * 100 * later

    # The other half: shares a person holds from before a split they record.
    other = await (await type(ws).create(p)).open_accounts()
    for one in (ws, other):
        job = await p.call(
            "createImport", one.manager, file=tradebook(10),
            data={"account_id": one.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
        )  # fmt: skip
        await p.call("confirmImport", one.manager, import_id=job["import_id"])
    await p.deliver()

    async def held(one: Any) -> tuple[Decimal, Decimal, str]:
        [position] = (await p.call("listPositions", one.manager, account_id=one.imported))["items"]
        return D(position["quantity"]), D(position["cost_basis"]["amount"]), position["instrument_id"]  # fmt: skip

    before, cost, share = await held(ws)
    history = {"instrument_id": share, "interval": "1d", "from": "2026-10-01T00:00:00Z",
               "to": "2026-12-01T00:00:00Z", "adjustment": "SPLITS"}  # fmt: skip
    plain = await p.call("getCandles", ws.manager, params=history)
    assert plain["items"] == [] and plain["adjusted_as_of"]["corporate_action_ids"] == []

    recorded = await p.call(
        "recordCorporateAction", ws.manager,
        json={"instrument_id": share, "type": "SPLIT", "ex_date": "2026-11-10", "ratio_new": 2, "ratio_old": 1},
    )  # fmt: skip
    await p.deliver()
    factor = Fraction(recorded["factor_numerator"], recorded["factor_denominator"])
    assert factor == Fraction(split["factor_numerator"], split["factor_denominator"]) == 2
    after, cost_after, _ = await held(ws)
    assert (Fraction(after), cost_after) == (Fraction(before) * factor, cost)
    mine = await p.call("getCandles", ws.manager, params=history)
    assert mine["adjusted_as_of"]["corporate_action_ids"] == [recorded["corporate_action_id"]]
    assert mine["adjusted_as_of"]["hash"] != plain["adjusted_as_of"]["hash"]
    theirs = await p.call("getCandles", other.manager, params=history)
    assert theirs["adjusted_as_of"] == plain["adjusted_as_of"], "it belongs to one workspace"
    assert (await held(other))[:2] == (before, cost)

    # Nothing was rewritten: the price as traded is served as it was before any of this.
    assert await p.call("getCandles", ws.manager, params=asked) == raw
    await p.call("removeCorporateAction", ws.manager, corporate_action_id=recorded["corporate_action_id"])  # fmt: skip
    await p.deliver()
    assert (await held(ws))[:2] == (before, cost)
    assert (await p.call("getCandles", ws.manager, params=history))["adjusted_as_of"] == plain["adjusted_as_of"]  # fmt: skip
