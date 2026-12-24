"""Cost analysis end to end through its API, on memory and on PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id
from aadhi_tca.ports import InstrumentTerms
from aadhi_tca.service import DENOMINATOR_POLICY, NOTICE

from .conftest import (
    ACCOUNT,
    BTCUSDT,
    DCXBTC,
    NIFTYFUT,
    OTHER_ACCOUNT,
    RELIANCE,
    SENSEXETF,
    SIMBANK,
    T0,
    TCS,
    TENANT_A,
    TENANT_B,
    World,
)

D = Decimal


def trade_id(event: models.EventEnvelope) -> str:
    return str(event.payload["trade_id"])


def order_id(event: models.EventEnvelope) -> str:
    return str(event.payload["order_id"])


def costs(report: dict[str, Any]) -> dict[str, Decimal]:
    return {k: D(v) for k, v in report["explicit_costs"].items() if k not in ("currency", "fee_schedule_version") and v is not None}  # fmt: skip


def amount(value: dict[str, str] | None) -> Decimal:
    assert value is not None
    return D(value["amount"])


# -- imported trades --------------------------------------------------------------------


@pytest.mark.req("V3-28.10", "V3-28.04")
def test_an_imported_buy_gets_estimated_charges_that_say_they_are_estimates(world: World) -> None:
    buy = world.imported(RELIANCE, "BUY", "10", "2331.50")
    assert world.apply(buy) == {
        "received": 1, "applied": 1, "duplicates": 0, "skipped": 0, "calculated": 1, "revised": 0,
    }  # fmt: skip
    report = world.tca(trade_id(buy))
    assert report["subject_id"] == trade_id(buy) and report["account_id"] == ACCOUNT
    assert report["stage"] == "EXECUTION_OBSERVED" and report["coverage"] == "FILL_ONLY"
    assert D(report["executed_quantity"]) == 10 and D(report["fill_vwap"]) == D("2331.5")
    assert amount(report["turnover"]) == D("23315.00")
    # Delivery buy on NSE at the published rates: see tests/test_calculation.py.
    assert costs(report) == {
        "brokerage": D("0"), "exchange_fees": D("0.72"), "taxes": D("23.45"),
        "stamp_duty": D("3.50"), "regulatory_fees": D("0.02"), "depository": D("0"),
        "total": D("27.69"),
    }  # fmt: skip
    assert D(report["explicit_cost_bps"]) == D("11.8765")
    assert report["cost_source"] == "SCHEDULE_ESTIMATE"
    assert report["fee_schedule"]["version"] == "zerodha-equity@2026-12-23"
    assert report["fee_schedule"]["basis"] == "SOURCED"
    assert report["fee_schedule"]["source_url"] == "https://zerodha.com/charges"
    assert report["explicit_costs"]["fee_schedule_version"] == "zerodha-equity@2026-12-23"
    assert any("not been confirmed by the account owner" in a for a in report["assumptions"])
    assert report["simulated"] is False and report["source_confidence"] == "USER_IMPORTED"
    # Nothing is known about the market or the intention, and nothing is made up.
    for name in ("reference_price", "arrival_slippage", "implementation_shortfall", "implementation_shortfall_bps"):  # fmt: skip
        assert report[name] is None
    assert {"field": "implementation_shortfall", "reason": "NOT_PROVIDED"} in report["absences"]
    assert report["reference_kind"] == "NONE"

    (event,) = world.outbox()
    assert event.event_type == "tca.calculated/v1" and event.producer == "tca"
    assert event.tenant_id == TENANT_A and event.payload["tca_id"] == report["tca_id"]
    assert event.causation_id == buy.event_id

    assert world.apply(buy)["duplicates"] == 1
    assert len(world.outbox()) == 1 and world.tca(trade_id(buy)) == report


@pytest.mark.req("V3-28.10")
def test_a_same_day_sale_makes_the_buy_intraday_and_revises_its_analysis(world: World) -> None:
    """Buy 100 at 500 (turnover 50,000), then sell 60 at 504 the same day. 60 of the 100
    bought is now intraday: 30,000 intraday and 20,000 delivery turnover."""
    buy = world.imported(RELIANCE, "BUY", "100", "500")
    world.apply(buy)
    first = world.tca(trade_id(buy))
    assert D(first["intraday_quantity"]) == 0 and costs(first)["brokerage"] == 0

    sell = world.imported(RELIANCE, "SELL", "60", "504")
    assert world.apply(sell) == {
        "received": 1, "applied": 1, "duplicates": 0, "skipped": 0, "calculated": 1, "revised": 1,
    }  # fmt: skip
    revised = world.tca(trade_id(buy))
    assert revised["supersedes_tca_id"] == first["tca_id"] and revised["tca_id"] != first["tca_id"]
    assert D(revised["intraday_quantity"]) == 60
    # brokerage 30000 * 0.03% = 9.00; stamp 20000 * 0.015% + 30000 * 0.003% = 3.90;
    # exchange 50000 * 0.00307% = 1.535; SEBI 0.05; STT 20000 * 0.1% = 20;
    # GST 18% of (9 + 1.535 + 0.05) = 1.9053
    assert costs(revised) == {
        "brokerage": D("9.00"), "exchange_fees": D("1.54"), "taxes": D("21.91"),
        "stamp_duty": D("3.90"), "regulatory_fees": D("0.05"), "depository": D("0"),
        "total": D("36.40"),
    }  # fmt: skip
    sold = world.tca(trade_id(sell))
    # All 60 sold were bought today: intraday, so no depository charge.
    assert D(sold["intraday_quantity"]) == 60 and costs(sold)["depository"] == 0
    assert costs(sold)["brokerage"] == D("9.07")  # 30240 * 0.03%
    assert [e.event_type for e in world.outbox()] == [
        "tca.calculated/v1", "tca.revised/v1", "tca.calculated/v1",
    ] or [e.event_type for e in world.outbox()] == [
        "tca.calculated/v1", "tca.calculated/v1", "tca.revised/v1",
    ]  # fmt: skip
    assert len(world.listed()) == 2, "the superseded analysis is history, not a third order"


@pytest.mark.req("V3-28.10")
def test_a_sale_from_holdings_carries_one_depository_charge_for_the_day(world: World) -> None:
    first = world.imported(TCS, "SELL", "5", "4000")
    second = world.imported(TCS, "SELL", "5", "4010")
    world.apply(first, second)
    assert costs(world.tca(trade_id(first)))["depository"] == D("13.00")
    assert costs(world.tca(trade_id(second)))["depository"] == 0
    # The next day is charged again.
    later = world.imported(TCS, "SELL", "5", "4020", at=T0 + timedelta(days=1))
    world.apply(later)
    assert costs(world.tca(trade_id(later)))["depository"] == D("13.00")


@pytest.mark.req("V3-28.10")
def test_the_rows_of_one_broker_order_are_one_subject(world: World) -> None:
    a = world.imported(SENSEXETF, "BUY", "30", "800.00", order="B-77")
    b = world.imported(SENSEXETF, "BUY", "70", "800.50", order="B-77")
    assert world.apply(a, b)["calculated"] == 1
    report = world.tca(trade_id(b))
    assert report == world.tca(trade_id(a)) and report["subject_id"] == trade_id(a)
    assert D(report["executed_quantity"]) == 100 and D(report["fill_vwap"]) == D("800.35")
    assert costs(report)["exchange_fees"] == D("3.00")  # BSE: 80035 * 0.00375%
    assert len(world.listed()) == 1


@pytest.mark.req("V3-28.10", "V3-28.01")
def test_a_corrected_row_replaces_the_trade_it_corrects(world: World) -> None:
    wrong = world.imported(RELIANCE, "BUY", "10", "2331.50")
    world.apply(wrong)
    before = world.tca(trade_id(wrong))
    right = world.imported(
        RELIANCE, "BUY", "10", "2341.50", supersedes=trade_id(wrong),
        order=wrong.payload["broker_order_id"], at=T0 + timedelta(minutes=1),
    )  # fmt: skip
    assert world.apply(right) == {
        "received": 1, "applied": 1, "duplicates": 0, "skipped": 0, "calculated": 0, "revised": 1,
    }  # fmt: skip
    after = world.tca(trade_id(right))
    assert after == world.tca(trade_id(wrong)), "the old trade ID leads to the corrected analysis"
    assert after["supersedes_tca_id"] == before["tca_id"]
    assert D(after["executed_quantity"]) == 10 and amount(after["turnover"]) == D("23415.00")
    assert len(world.listed()) == 1
    assert amount(world.summary()["cohorts"][0]["turnover"]) == D("23415.00")


@pytest.mark.req("V3-28.10")
def test_a_trade_that_cannot_be_analysed_waits_and_is_analysed_later(world: World) -> None:
    unknown = new_id("instrument")
    early = world.imported(unknown, "BUY", "3", "150")
    orphan = world.imported(TCS, "BUY", "1", "3900", supersedes=new_id("trade"))
    assert world.apply(early, orphan) == {
        "received": 2, "applied": 0, "duplicates": 0, "skipped": 2, "calculated": 0, "revised": 0,
    }  # fmt: skip
    assert world.listed() == [] and world.outbox() == []
    assert world.client.get(f"/v1/tca/orders/{trade_id(early)}", headers=world.user()).status_code == 404  # fmt: skip

    # The instrument is registered; the next delivery for the account picks the trade up.
    world.market.instruments[unknown] = InstrumentTerms(unknown, "INR", D(1), "EQUITY", "NSE", "NEWCO")  # fmt: skip
    other = world.imported(RELIANCE, "BUY", "1", "2500")
    assert world.apply(other) == {
        "received": 1, "applied": 2, "duplicates": 0, "skipped": 0, "calculated": 2, "revised": 0,
    }  # fmt: skip
    assert amount(world.tca(trade_id(early))["turnover"]) == D("450")
    assert len(world.listed()) == 2


@pytest.mark.req("V3-28.10")
def test_where_no_fee_schedule_applies_costs_are_absent_not_zero(world: World) -> None:
    future = world.imported(NIFTYFUT, "BUY", "2", "24010.5")
    world.apply(future)
    report = world.tca(trade_id(future))
    assert report["cost_source"] == "NONE" and report["fee_schedule"] is None
    assert report["explicit_cost_bps"] is None and report["intraday_quantity"] is None
    assert {"field": "explicit_costs", "reason": "NOT_PROVIDED"} in report["absences"]
    assert amount(report["turnover"]) == D("2401050.0")  # 2 * 24010.5 * 50
    summary = world.summary()
    assert summary["cohorts"][0]["explicit_cost_bps"] is None
    assert summary["totals"][0]["explicit_cost_bps"] is None
    assert summary["totals"][0]["orders_without_costs"] == 1
    assert summary["cohorts"][0]["orders_without_costs"] == 1
    world.apply(world.imported(RELIANCE, "BUY", "10", "2331.50"))
    (total,) = world.summary()["totals"]
    assert total["orders_without_costs"] == 1 and D(total["explicit_costs"]["total"]) == D("27.69")
    assert D(total["explicit_cost_bps"]) == D("11.8765"), (
        "only turnover with known costs is divided"
    )


# -- paper orders -----------------------------------------------------------------------


@pytest.mark.req("V3-28.05", "V3-28.10")
def test_a_filled_paper_order_gets_its_full_shortfall(world: World) -> None:
    world.market.set_price(SIMBANK, T0, "1500")
    placed = world.order(SIMBANK, "BUY", "40")
    oid = order_id(placed)
    world.apply(placed)
    waiting = world.tca(oid)
    assert waiting["coverage"] == "INSUFFICIENT_DATA", "a working order has no horizon yet"
    assert waiting["implementation_shortfall"] is None and D(waiting["executed_quantity"]) == 0

    world.apply(
        world.fill(oid, SIMBANK, "BUY", "15", "1501.20", fees={"brokerage": "6.00", "taxes": "1.08"}),
        world.fill(oid, SIMBANK, "BUY", "25", "1502.00", fees={"brokerage": "10.00", "taxes": "1.80", "stamp_duty": "5.63"}),
        world.order(SIMBANK, "BUY", "40", state="FILLED", filled="40", sequence=4, order_id=oid),
    )  # fmt: skip
    report = world.tca(oid)
    assert report["coverage"] == "FULL_SHORTFALL" and report["absences"] == []
    assert report["reference_kind"] == "ARRIVAL_LAST" and D(report["reference_price"]) == 1500
    assert D(report["fill_vwap"]) == D("1501.7")
    # 15 * 1.20 + 25 * 2.00 = 68.00 paid above the benchmark, plus 24.51 of recorded fees.
    assert amount(report["arrival_slippage"]) == D("68.00")
    assert amount(report["opportunity_cost"]) == 0
    assert costs(report) == {"brokerage": D("16.00"), "taxes": D("2.88"), "stamp_duty": D("5.63"), "total": D("24.51")}  # fmt: skip
    assert report["cost_source"] == "RECORDED" and report["fee_schedule"] is None
    assert amount(report["implementation_shortfall"]) == D("92.51")
    assert D(report["implementation_shortfall_bps"]) == D("15.4183")  # 92.51 / 60000
    assert report["simulated"] is True and report["source_confidence"] == "SYNTHETIC"
    assert report["supersedes_tca_id"] is not None
    kinds = [e.event_type for e in world.outbox()]
    assert kinds[0] == "tca.calculated/v1" and set(kinds[1:]) == {"tca.revised/v1"}


@pytest.mark.req("V3-28.05")
def test_a_partly_filled_then_cancelled_order_keeps_its_unfilled_part(world: World) -> None:
    cancelled_at = T0 + timedelta(minutes=30)
    world.market.set_price(SIMBANK, T0, "200")
    world.market.set_price(SIMBANK, cancelled_at, "203")
    placed = world.order(SIMBANK, "BUY", "100")
    oid = order_id(placed)
    world.apply(
        placed,
        world.fill(oid, SIMBANK, "BUY", "25", "200.10", fees={"brokerage": "2.00"}),
        world.fill(oid, SIMBANK, "BUY", "35", "200.40", fees={"brokerage": "3.00"}),
    )
    assert world.tca(oid)["coverage"] == "INSUFFICIENT_DATA"
    assert amount(world.tca(oid)["arrival_slippage"]) == D("16.50")
    assert {"field": "horizon_price", "reason": "NOT_YET_AVAILABLE"} in world.tca(oid)["absences"]

    world.apply(
        world.order(SIMBANK, "BUY", "100", state="CANCELED", filled="60", sequence=5,
                    order_id=oid, updated=cancelled_at)
    )  # fmt: skip
    report = world.tca(oid)
    assert report["coverage"] == "FULL_SHORTFALL"
    assert D(report["intended_quantity"]) == 100 and D(report["executed_quantity"]) == 60
    assert D(report["horizon_price"]) == 203
    assert amount(report["opportunity_cost"]) == D("120")  # 40 unfilled * (203 - 200)
    assert amount(report["implementation_shortfall"]) == D("141.50")
    assert D(report["implementation_shortfall_bps"]) == D("70.7500")


@pytest.mark.req("V3-28.05", "V3-28.04")
def test_an_order_that_filled_nothing_stays_in_the_analysis(world: World) -> None:
    expired_at = T0 + timedelta(hours=6)
    world.market.set_price(SIMBANK, T0, "500")
    world.market.set_price(SIMBANK, expired_at, "512.25")
    missed = world.order(SIMBANK, "BUY", "10", state="EXPIRED", sequence=3, updated=expired_at)
    filled = world.order(SIMBANK, "BUY", "10", state="FILLED", filled="10", sequence=3)
    world.apply(missed, filled, world.fill(order_id(filled), SIMBANK, "BUY", "10", "500.50"))
    report = world.tca(order_id(missed))
    assert report["coverage"] == "FULL_SHORTFALL" and report["fill_vwap"] is None
    assert amount(report["arrival_slippage"]) == 0
    assert amount(report["opportunity_cost"]) == D("122.50")
    assert D(report["implementation_shortfall_bps"]) == D("245.0000")
    assert report["explicit_cost_bps"] is None, (
        "nothing traded, so there is no turnover to divide by"
    )

    (cohort,) = world.summary()["cohorts"]
    assert cohort["orders"] == 2 and cohort["orders_with_shortfall"] == 2
    assert D(cohort["fill_rate"]) == D("0.5")
    # (245 + 10) / 2: the missed order is in the average.
    assert D(cohort["average_shortfall_bps"]) == D("127.5000")
    assert "filled partly or not at all" in world.summary()["denominator_policy"]


@pytest.mark.req("V3-28.05")
def test_without_a_benchmark_no_shortfall_is_reported(world: World) -> None:
    placed = world.order(SIMBANK, "SELL", "10", state="FILLED", filled="10", sequence=3)
    oid = order_id(placed)
    world.apply(placed, world.fill(oid, SIMBANK, "SELL", "10", "99.25", fees={"brokerage": "8.10"}))
    report = world.tca(oid)
    assert (SIMBANK, T0) in world.market.asked, "the benchmark was asked for"
    assert report["coverage"] == "INSUFFICIENT_DATA"
    assert report["reference_price"] is None and report["reference_kind"] == "NONE"
    for name in ("arrival_slippage", "opportunity_cost", "implementation_shortfall", "implementation_shortfall_bps"):  # fmt: skip
        assert report[name] is None
    assert {"field": "reference_price", "reason": "NOT_YET_AVAILABLE"} in report["absences"]
    assert costs(report)["total"] == D("8.10"), "what is known is still reported"
    (cohort,) = world.summary()["cohorts"]
    assert cohort["orders"] == 1 and cohort["orders_with_shortfall"] == 0
    assert cohort["average_shortfall_bps"] is None

    # When the price becomes available the analysis is completed, not left as it was.
    world.market.set_price(SIMBANK, T0, "100")
    world.apply(world.order(SIMBANK, "SELL", "10", state="FILLED", filled="10", sequence=4, order_id=oid))  # fmt: skip
    assert amount(world.tca(oid)["implementation_shortfall"]) == D("15.60")


@pytest.mark.req("V3-28.10")
def test_an_order_that_never_reached_the_market_is_not_analysed(world: World) -> None:
    refused = world.order(SIMBANK, "BUY", "10", state="RISK_REJECTED", sequence=2)
    assert world.apply(refused)["calculated"] == 0
    assert world.listed() == [] and world.market.asked == []
    assert world.client.get(f"/v1/tca/orders/{order_id(refused)}", headers=world.user()).status_code == 404  # fmt: skip


@pytest.mark.req("V3-28.10")
def test_fills_that_arrive_before_their_order_are_completed_when_it_arrives(world: World) -> None:
    world.market.set_price(SIMBANK, T0, "100")
    oid = new_id("order")
    world.apply(world.fill(oid, SIMBANK, "BUY", "10", "101"))
    assert world.tca(oid)["coverage"] == "FILL_ONLY"
    world.apply(world.order(SIMBANK, "BUY", "10", state="FILLED", filled="10", sequence=3, order_id=oid))  # fmt: skip
    assert world.tca(oid)["coverage"] == "FULL_SHORTFALL"
    # A state older than the one already applied changes nothing.
    stale = world.order(SIMBANK, "BUY", "10", state="WORKING", sequence=2, order_id=oid)
    assert world.apply(stale) == {
        "received": 1, "applied": 1, "duplicates": 0, "skipped": 0, "calculated": 0, "revised": 0,
    }  # fmt: skip
    assert world.tca(oid)["coverage"] == "FULL_SHORTFALL"


@pytest.mark.req("V3-28.10")
def test_fees_in_another_currency_are_not_added_to_the_cost(world: World) -> None:
    oid = new_id("order")
    foreign = world.fill(oid, BTCUSDT, "BUY", "0.5", "60000", currency="USDT", fee_currency="INR", fees={"brokerage": "10"})  # fmt: skip
    assert world.apply(foreign)["skipped"] == 1
    assert world.listed() == []


# -- summary ----------------------------------------------------------------------------


@pytest.mark.req("V3-28.04", "V3-28.10")
def test_the_summary_groups_like_with_like_and_never_adds_currencies(world: World) -> None:
    world.market.set_price(BTCUSDT, T0, "60000")
    crypto = world.order(BTCUSDT, "BUY", "0.5", state="FILLED", filled="0.5", sequence=3)
    world.apply(
        crypto,
        world.fill(order_id(crypto), BTCUSDT, "BUY", "0.5", "60010", currency="USDT", fees={"brokerage": "30.005", "fx": "4.50"}),
    )  # fmt: skip
    world.apply(
        world.imported(RELIANCE, "BUY", "10", "2331.50"),
        world.imported(TCS, "BUY", "2", "3900"),
        world.imported(TCS, "SELL", "200", "3900", at=T0 + timedelta(days=2)),
    )
    summary = world.summary()
    assert summary["orders"] == 4 and summary["simulated"] is True
    assert summary["denominator_policy"] == DENOMINATOR_POLICY and summary["notice"] == NOTICE
    by_name = {c["cohort"]: c for c in summary["cohorts"]}
    assert set(by_name) == {
        "NSE EQUITY BUY DELIVERY INR 10,000 to under 100,000",
        "NSE EQUITY BUY DELIVERY INR under 10,000",
        "NSE EQUITY SELL DELIVERY INR 100,000 to under 1,000,000",
        "SIM CRYPTO_SPOT BUY PAPER USDT 10,000 to under 100,000",
    }
    imported = by_name["NSE EQUITY BUY DELIVERY INR under 10,000"]
    assert imported["fill_rate"] is None and imported["orders_with_shortfall"] == 0
    paper = by_name["SIM CRYPTO_SPOT BUY PAPER USDT 10,000 to under 100,000"]
    assert D(paper["fill_rate"]) == 1 and paper["total_explicit_costs"] == {"amount": "34.505", "currency": "USDT"}  # fmt: skip

    totals = {t["currency"]: t for t in summary["totals"]}
    assert set(totals) == {"INR", "USDT"}
    assert (
        D(totals["USDT"]["turnover"]) == D("30005.0") and D(totals["USDT"]["estimated_costs"]) == 0
    )
    assert D(totals["USDT"]["explicit_costs"]["fx"]) == D("4.50")
    inr = totals["INR"]
    reports = [r for r in world.listed() if r["explicit_costs"]["currency"] == "INR"]
    assert D(inr["explicit_costs"]["total"]) == sum(costs(r)["total"] for r in reports)
    assert D(inr["estimated_costs"]) == D(inr["explicit_costs"]["total"]), (
        "every rupee is an estimate"
    )
    assert D(inr["turnover"]) == D("23315.00") + D("7800") + D("780000")
    assert [s["version"] for s in summary["fee_schedules"]] == ["zerodha-equity@2026-12-23"]

    only_imports = world.summary(**{"from": (T0 + timedelta(days=1)).isoformat()})
    assert only_imports["orders"] == 1 and only_imports["simulated"] is False
    assert world.summary(to=T0.isoformat())["orders"] == 0


@pytest.mark.req("V3-28.10")
def test_listing_pages_through_the_current_analyses_newest_first(world: World) -> None:
    events = [world.imported(RELIANCE, "BUY", "1", "2500", at=T0 + timedelta(days=n)) for n in range(5)]  # fmt: skip
    world.apply(*events)
    first = world.get("/v1/tca/orders", params={"account_id": ACCOUNT, "limit": 2})
    second = world.get("/v1/tca/orders", params={"account_id": ACCOUNT, "limit": 2, "cursor": first["next_cursor"]})  # fmt: skip
    last = world.get("/v1/tca/orders", params={"account_id": ACCOUNT, "limit": 2, "cursor": second["next_cursor"]})  # fmt: skip
    seen = [r["subject_id"] for page in (first, second, last) for r in page["items"]]
    assert seen == [trade_id(e) for e in reversed(events)] and last["next_cursor"] is None
    bad = world.client.get("/v1/tca/orders", params={"account_id": ACCOUNT, "cursor": "nope"}, headers=world.user())  # fmt: skip
    assert bad.status_code == 422


# -- who may do what ----------------------------------------------------------------------


@pytest.mark.req("V3-13.15", "V3-28.10")
def test_only_the_owning_service_delivers_and_only_for_its_tenant(world: World) -> None:
    event = world.imported(RELIANCE, "BUY", "1", "2500")
    body = {"events": [event.to_wire()]}
    as_user = world.client.post(
        "/internal/v1/tca/events", json=body, headers=world.user() | world.key()
    )
    assert as_user.status_code == 403
    assert world.deliver(event, by="oms").status_code == 403, (
        "the order manager does not own import events"
    )
    assert world.deliver(event, tenant=TENANT_B).status_code == 403, (
        "the event names another tenant"
    )
    forged = event.model_copy(update={"producer": "oms"})
    assert world.deliver(forged, by="ingress").status_code == 403
    unknown = event.model_copy(update={"event_type": "ledger.posted/v1"})
    assert world.deliver(unknown, by="ingress").status_code == 422
    assert (
        world.client.post("/internal/v1/tca/events", json=body, headers=world.key()).status_code
        == 401
    )
    assert world.outbox() == []


@pytest.mark.req("V3-13.15", "V3-28.10")
def test_an_analysis_is_visible_only_to_its_tenant_and_its_account(world: World) -> None:
    mine = world.imported(RELIANCE, "BUY", "1", "2500")
    theirs = world.imported(RELIANCE, "BUY", "2", "2600", account=OTHER_ACCOUNT)
    world.apply(mine)
    world.apply(theirs)
    path = f"/v1/tca/orders/{trade_id(theirs)}"
    assert world.client.get(path, headers=world.user()).status_code == 404
    assert world.client.get(path, headers=world.user(accounts=(OTHER_ACCOUNT,))).status_code == 200
    for route in ("/v1/tca/orders", "/v1/tca/summary"):
        denied = world.client.get(route, params={"account_id": OTHER_ACCOUNT}, headers=world.user())
        assert denied.status_code == 404
    # Another tenant with the same account ID in its token sees nothing at all.
    stranger = world.user(tenant=TENANT_B, accounts=(ACCOUNT,))
    assert world.client.get(f"/v1/tca/orders/{trade_id(mine)}", headers=stranger).status_code == 404
    assert (
        world.get("/v1/tca/orders", params={"account_id": ACCOUNT}, headers=stranger)["items"] == []
    )
    assert (
        world.get("/v1/tca/summary", params={"account_id": ACCOUNT}, headers=stranger)["orders"]
        == 0
    )
    # A service reads only with the scope for it.
    assert world.client.get(path, headers=world.service_caller("research")).status_code == 200
    assert world.client.get(path, headers=world.service_caller("oms")).status_code == 403
    assert world.client.get(path).status_code == 401
    assert len(world.outbox(TENANT_B)) == 0


def test_the_history_of_analyses_cannot_be_rewritten_in_the_database(pg_world: World, tca_database: Any) -> None:  # fmt: skip
    world = pg_world
    buy = world.imported(RELIANCE, "BUY", "100", "500")
    world.apply(buy)
    world.apply(world.imported(RELIANCE, "SELL", "60", "504"))
    with psycopg.connect(tca_database.service_dsn("tca"), autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM tca.analyses").fetchone() == (0,), (
            "no tenant, no rows"
        )
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", [TENANT_A])
        rows = conn.execute("SELECT is_current FROM tca.analyses ORDER BY is_current").fetchall()
        assert rows == [(False,), (True,), (True,)], "the superseded analysis is kept"
        for statement in (
            "UPDATE tca.analyses SET record = '{}'::jsonb",
            "UPDATE tca.analyses SET is_current = true WHERE NOT is_current",
            "DELETE FROM tca.analyses",
            "TRUNCATE tca.analyses",
        ):
            with pytest.raises(psycopg.Error):
                conn.execute(statement)


def test_the_database_address_is_read_from_a_secret_file(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The server passes secrets as files named by ``<NAME>_FILE``."""
    from aadhi_tca import main

    for name in ("AADHI_DATABASE_URL", "AADHI_TCA_DATABASE_URL", "AADHI_DATABASE_URL_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AADHI_ENV", "production")
    assert type(main._default_store()).__name__ == "_UnavailableStore"
    file = tmp_path / "database_url"
    file.write_text("postgresql://svc_tca:pw@db/aadhi\n")
    monkeypatch.setenv("AADHI_DATABASE_URL_FILE", str(file))
    assert main.secret("AADHI_DATABASE_URL") == "postgresql://svc_tca:pw@db/aadhi"
    assert type(main._default_store()).__name__ == "PostgresStore"


@pytest.mark.req("V3-28.10")
def test_a_correction_that_moves_a_trade_to_another_day_leaves_one_analysis(world: World) -> None:
    wrong = world.imported(RELIANCE, "BUY", "10", "2331.50")
    world.apply(wrong)
    right = world.imported(
        RELIANCE, "BUY", "10", "2331.50", supersedes=trade_id(wrong), at=T0 + timedelta(days=1),
    )  # fmt: skip
    world.apply(right)
    (only,) = world.listed()
    assert only["subject_id"] == trade_id(right) and only["supersedes_tca_id"] is None
    assert world.summary()["orders"] == 1


@pytest.mark.req("V3-28.05")
def test_fills_for_more_than_the_order_give_no_shortfall(world: World) -> None:
    world.market.set_price(SIMBANK, T0, "100")
    placed = world.order(SIMBANK, "BUY", "10", state="FILLED", filled="10", sequence=3)
    oid = order_id(placed)
    world.apply(placed, world.fill(oid, SIMBANK, "BUY", "10", "101"))
    assert world.tca(oid)["coverage"] == "FULL_SHORTFALL"
    assert world.apply(world.fill(oid, SIMBANK, "BUY", "5", "101"))["revised"] == 1
    report = world.tca(oid)
    assert report["coverage"] == "FILL_ONLY" and report["implementation_shortfall"] is None
    assert any("more than the order's quantity" in a for a in report["assumptions"])


# -- figures a price provider forbids passing on ----------------------------------------------

LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


@pytest.mark.req("V3-14.05", "V3-28.10")
def test_an_analysis_of_a_restricted_instrument_carries_the_line(world: World) -> None:
    world.market.set_price(DCXBTC, T0, "8000000")
    restricted = world.order(DCXBTC, "BUY", "0.5", state="FILLED", filled="0.5", sequence=3)
    plain = world.order(SIMBANK, "BUY", "10", state="FILLED", filled="10", sequence=3)
    world.apply(
        restricted,
        world.fill(order_id(restricted), DCXBTC, "BUY", "0.5", "8001000"),
        plain,
        world.fill(order_id(plain), SIMBANK, "BUY", "10", "1500"),
    )
    report = world.tca(order_id(restricted))
    assert report["price_source"] == "COINDCX" and report["sharing_notice"] == LINE
    other = world.tca(order_id(plain))
    assert other["price_source"] is None and other["sharing_notice"] is None
    events = {e.payload["subject_id"]: e.payload for e in world.outbox()}
    assert events[order_id(restricted)]["sharing_notice"] == LINE
    summary = world.summary()
    assert summary["price_sources"] == ["COINDCX"] and summary["sharing_notice"] == LINE


@pytest.mark.req("V3-14.05")
def test_a_summary_without_restricted_figures_carries_no_line(world: World) -> None:
    plain = world.order(SIMBANK, "BUY", "10", state="FILLED", filled="10", sequence=3)
    world.apply(plain, world.fill(order_id(plain), SIMBANK, "BUY", "10", "1500"))
    summary = world.summary()
    assert summary["price_sources"] == [] and summary["sharing_notice"] is None
