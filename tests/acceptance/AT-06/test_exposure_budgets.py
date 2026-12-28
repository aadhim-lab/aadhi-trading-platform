"""AT-06.21, budgets inside the exposure limit: a venue may take only its share of the
account's gross limit. The share counts every instrument of the venue, is checked by the
risk service on the whole platform's own path for an order, and never holds back a sale.
Everything here is simulated."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import Any

import pytest
from aadhi_risk.testing import limits

pytestmark = [pytest.mark.at("AT-06"), pytest.mark.req("V3-11.04")]


def failed(decision: dict[str, Any]) -> set[str]:
    return {check["check"] for check in decision["checks"] if not check["passed"]}


@pytest.mark.scenario("AT-06.21")
async def test_a_venue_takes_no_more_than_its_share_of_the_exposure_limit(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    bought = await p.call("submitOrder", ws.manager, json=await ws.order())
    ws.own(bought["order_id"], bought["intent"]["intent_id"], bought["intent"]["decision_id"])
    assert bought["state"] == "FILLED" and bought["simulated"] is True, bought
    await p.deliver()
    held = Decimal(bought["filled_quantity"]) * Decimal(bought["average_fill_price"]["amount"])

    # Another instrument of the same simulated venue, in the same currency.
    listed = await p.call("listInstruments", ws.manager, params={"venue": "SIM", "limit": 100})
    first = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    other = next(
        i for i in listed["items"]
        if i["instrument_id"] != ws.instrument and i["asset_class"] == first["asset_class"]
        and i["quote_currency"] == first["quote_currency"] and i["status"] == "ACTIVE"
    )  # fmt: skip
    quote = (await p.call("getQuotes", ws.manager, params={"instrument_ids": other["instrument_id"]}))["items"][0]  # fmt: skip
    step = Decimal(other["min_quantity"])
    lots = (held / Decimal(quote["ask"]) / step).to_integral_value(ROUND_CEILING)
    as_large = {"instrument_id": other["instrument_id"], "limit_price": quote["ask"], "quantity": str(lots * step)}  # fmt: skip

    # With no budget set, the venue may take the whole limit.
    free = await ws.reserve(**as_large)
    assert free["outcome"] == "APPROVED", failed(free)
    assert {"venue_budget", "asset_class_budget", "currency_budget", "correlated_budget"} <= {c["check"] for c in free["checks"]}  # fmt: skip
    oms = await p.service("oms", ws.tenant_id)
    await p.call(
        "releaseRiskReservation", oms, reservation_id=free["reservation"]["reservation_id"],
        json={"reason": "CANCELED"},
    )  # fmt: skip

    # The venue's share is now one and a half times what is held: a second position as
    # large as the first does not fit.
    gross = Decimal(limits()["max_gross_exposure"]["amount"])
    share = (held * 150 / gross).quantize(Decimal("0.0001"), ROUND_CEILING)
    set_ = await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json=limits(budgets={"max_venue_exposure_pct": str(share)}), headers={"If-Match": '"1"'},
    )  # fmt: skip
    assert Decimal(set_["budgets"]["max_venue_exposure_pct"]) == share and set_["version"] == 2

    refused = await ws.reserve(**as_large)
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"venue_budget"}, refused
    assert refused["reason_codes"] == ["RISK_LIMIT"] and refused["policy_version"] == 2
    order = await p.call(
        "submitOrder", ws.manager,
        json=await ws.order(instrument_id=other["instrument_id"], quantity=as_large["quantity"]),
    )  # fmt: skip
    ws.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
    assert order["state"] == "RISK_REJECTED" and order["venue_order_id"] is None, order
    assert "RISK_LIMIT" in order["reason_codes"] and order["simulated"] is True

    # Getting out is never held back by a budget.
    sale = await ws.reserve(side="SELL", quantity=bought["filled_quantity"], limit_price=None, type="MARKET")  # fmt: skip
    assert sale["outcome"] == "APPROVED", failed(sale)
    await p.call(
        "releaseRiskReservation", oms, reservation_id=sale["reservation"]["reservation_id"],
        json={"reason": "CANCELED"},
    )  # fmt: skip

    # Only a new version of the policy changes the share.
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json=limits(budgets={"max_venue_exposure_pct": "100"}), headers={"If-Match": '"2"'},
    )  # fmt: skip
    again = await ws.reserve(**as_large)
    assert again["outcome"] == "APPROVED" and again["policy_version"] == 3, failed(again)
