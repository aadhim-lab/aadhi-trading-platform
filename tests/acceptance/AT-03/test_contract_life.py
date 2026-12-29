"""AT-03, contracts that end: a future and options from the purchase to the cash settlement."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_risk import monitor

from .._contracts import LOT, Desk

D = Decimal


@pytest.mark.at("AT-03")
@pytest.mark.scenario("AT-03.05")
@pytest.mark.req("V3-02.03", "V3-02.04")
async def test_contracts_are_bought_seen_with_their_largest_loss_and_paid_out_at_their_end(
    platform: Any, organisation: Any
) -> None:
    """Before the order a person sees the most it can lose. A sale whose loss has no limit is
    refused. At the end every position is closed at the published final price, in the books and
    in risk alike, the cash agrees with that price, and the ended contract takes no order."""
    desk = await Desk(organisation).open()
    p = platform
    # Calls well in the money: far out of it an option costs little against its spread, and
    # risk refuses a market that is not tight.
    lower, upper = sorted(desk.chain["rows"], key=lambda r: D(r["strike"]))[:2]
    future = desk.chain["future_instrument_id"]
    near, far = lower["call"]["instrument_id"], upper["call"]["instrument_id"]

    for refused in (future, near):
        order = await desk.trade("SELL", refused)
        assert order["state"] == "RISK_REJECTED" and "INELIGIBLE" in order["reason_codes"]
    seen = await desk.preview("BUY", future)
    worth = LOT * D((await desk.quote(future))["ask"])
    assert abs(D(seen["contract"]["largest_loss"]["amount"]) - worth) < worth / 100
    assert D(seen["contract"]["margin"]["amount"]) < worth / 5
    paid = {}
    for side, one in (("BUY", future), ("BUY", far), ("SELL", near)):
        if one == near:
            seen = (await desk.preview(side, one))["contract"]
            assert D(seen["largest_loss"]["amount"]) == 5 * LOT == D(seen["margin"]["amount"])
        assert (told := await desk.preview(side, one))["would_be_accepted"], [
            check for check in told["risk_checks"] if not check["passed"]
        ]
        order = await desk.trade(side, one)
        assert order["state"] == "FILLED", order
        paid[one] = D(order["average_fill_price"]["amount"])
    expected = {future: LOT, far: LOT, near: -LOT}
    assert await desk.held() == expected == desk.seen_by_risk()
    assert (await desk.trade("SELL", far))["state"] == "RISK_REJECTED", "it covers what was sold"

    p.advance(seconds=(desk.end - p.market_clock()).total_seconds() + 60)
    await p.sign_in(desk.who)
    await monitor.check_all(p.apps["risk"].state.risk)  # as its timer does every half minute
    await p.deliver()
    said = await p.call("listFinalSettlements", desk.who, params={"instrument_ids": ",".join(expected)})  # fmt: skip
    final = {x["instrument_id"]: D(x["price"]) for x in said["items"]}
    assert set(final) == set(expected)
    assert await desk.held() == {} == desk.seen_by_risk()

    books = await p.call("getPortfolio", desk.who, account_id=desk.account)
    made = sum((q * (final[one] - paid[one]) for one, q in expected.items()), D(0))
    start = D(500000)
    [cash] = books["cash"]
    assert abs(D(cash["amount"]) - (start + made - D(books["fees_paid"]["amount"]))) <= D("0.05")
    assert books["simulated"] is True

    body = await organisation.order(
        account_id=desk.account, instrument_id=future, quantity=str(LOT), type="LIMIT",
        limit_price=format(final[future], "f"),
    )  # fmt: skip
    late = await p.ask("submitOrder", desk.who, json=body)
    assert late.json()["state"] == "RISK_REJECTED", late.text
    record = await p.call("getDecisionTimeline", desk.who, decision_id=late.json()["intent"]["decision_id"])  # fmt: skip
    [checks] = [e["payload"]["checks"] for e in record["events"] if e["event_type"] == "RISK_DECIDED"]  # fmt: skip
    # Because the contract has ended, and not only because its price is old.
    assert "instrument_active" in {c["check"] for c in checks if not c["passed"]}
