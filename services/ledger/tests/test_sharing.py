"""Figures worked out from a price provider that forbids passing them on carry its line."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from .conftest import ACCOUNT, DCXBTC, SIMBANK, T0, World
from .test_service import make_report, open_account, read_csv

pytestmark = pytest.mark.req("V3-14.05", "V3-13.12")

LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


def content(world: World, report: dict[str, object]) -> str:
    response = world.client.get(f"/v1/reports/{report['report_id']}/content", headers=world.user())
    assert response.status_code == 200, response.text
    return response.text


def trade_both(world: World) -> None:
    open_account(world, cash="100000000")
    world.apply(
        world.fill(SIMBANK, "BUY", "10", "1500", at=T0),
        world.fill(SIMBANK, "SELL", "10", "1510", at=T0 + timedelta(hours=1)),
        world.fill(DCXBTC, "BUY", "0.5", "8000000", at=T0 + timedelta(days=2)),
        world.fill(DCXBTC, "SELL", "0.2", "8100000", at=T0 + timedelta(days=2, hours=1)),
    )


def test_a_position_and_the_portfolio_say_when_their_figures_may_not_be_passed_on(
    world: World,
) -> None:
    trade_both(world)
    world.clock.advance(days=3)
    world.market.set_price(DCXBTC, "8200000", restricted=True, as_of=world.clock.now)
    by_instrument = {p["instrument_id"]: p for p in world.positions(include_closed=True)}
    assert by_instrument[DCXBTC]["price_source"] == "COINDCX"
    assert by_instrument[DCXBTC]["sharing_notice"] == LINE
    assert by_instrument[SIMBANK]["price_source"] is None
    assert by_instrument[SIMBANK]["sharing_notice"] is None
    portfolio = world.portfolio()
    assert portfolio["price_sources"] == ["COINDCX"] and portfolio["sharing_notice"] == LINE
    assert portfolio["simulated"] is True


def test_an_account_without_such_figures_carries_no_line(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMBANK, "BUY", "10", "1500"))
    portfolio = world.portfolio()
    assert portfolio["price_sources"] == [] and portfolio["sharing_notice"] is None
    report = make_report(world, "TRADES")
    assert report["price_sources"] == [] and report["sharing_notice"] is None
    assert "Sharing" not in read_csv(content(world, report))[0]
    assert "Not for sharing" not in content(world, report)


@pytest.mark.parametrize("kind", ["TRADES", "PNL", "LEDGER", "JOURNAL"])
def test_every_report_with_such_figures_carries_the_line_in_both_formats(
    world: World, kind: str
) -> None:
    trade_both(world)
    as_csv = make_report(world, kind, "CSV")
    assert as_csv["price_sources"] == ["COINDCX"] and as_csv["sharing_notice"] == LINE
    header, rows = read_csv(content(world, as_csv))
    assert header["Sharing"] == LINE and header["Simulated"] == "yes"
    assert any(row["instrument_id"] == DCXBTC for row in rows)
    as_json = make_report(world, kind, "JSON")
    document = json.loads(content(world, as_json))
    assert document["sharing_notice"] == LINE and document["price_sources"] == ["COINDCX"]
    assert world.get(f"/v1/reports/{as_csv['report_id']}")["sharing_notice"] == LINE
    listed = {r["report_id"]: r for r in world.get("/v1/reports")["items"]}
    assert listed[as_json["report_id"]]["sharing_notice"] == LINE


@pytest.mark.parametrize("kind", ["TRADES", "PNL", "LEDGER", "JOURNAL"])
def test_a_report_of_a_period_without_such_figures_carries_no_line(world: World, kind: str) -> None:
    """The line states a fact about the rows, so a period with none of them has no line."""
    trade_both(world)
    period = {"from": T0.isoformat(), "to": (T0 + timedelta(days=1)).isoformat()}
    report = make_report(world, kind, "JSON", **period)
    document = json.loads(content(world, report))
    assert document["rows"] and all(DCXBTC not in row for row in document["rows"])
    assert document["sharing_notice"] is None and document["price_sources"] == []
    assert report["sharing_notice"] is None


def test_a_position_booked_before_sources_were_kept_is_marked_from_its_quote(
    world: World,
) -> None:
    """The quote says its own source, so a current value never goes out without the line."""
    open_account(world, cash="100000000")
    marked = world.market.instruments[DCXBTC]
    world.market.instruments[DCXBTC] = type(marked)(
        marked.instrument_id, marked.currency, marked.multiplier, marked.asset_class,
        marked.venue, marked.symbol, marked.calendar,
    )  # fmt: skip
    world.apply(world.fill(DCXBTC, "BUY", "0.5", "8000000"))
    assert world.positions()[0]["price_source"] is None
    world.market.instruments[DCXBTC] = marked
    world.market.set_price(DCXBTC, "8200000", restricted=True)
    assert world.positions()[0]["sharing_notice"] == LINE
    assert world.portfolio()["sharing_notice"] == LINE


def test_ledger_entries_and_settlement_dates_carry_the_line(world: World) -> None:
    trade_both(world)
    entries = world.get(f"/v1/accounts/{ACCOUNT}/ledger", params={"limit": 200})
    assert entries["price_sources"] == ["COINDCX"] and entries["sharing_notice"] == LINE
    marked = [e for e in entries["items"] if e["instrument_id"] == DCXBTC]
    assert marked and all(
        e["price_source"] == "COINDCX" and e["sharing_notice"] == LINE for e in marked
    )
    plain = [e for e in entries["items"] if e["instrument_id"] == SIMBANK]
    assert plain and all(e["price_source"] is None and e["sharing_notice"] is None for e in plain)
    settlements = world.get(f"/v1/accounts/{ACCOUNT}/settlements")
    assert settlements["price_sources"] == ["COINDCX"] and settlements["sharing_notice"] == LINE
    by_instrument = {s["instrument_id"]: s for s in settlements["items"]}
    assert by_instrument[DCXBTC]["sharing_notice"] == LINE
    assert by_instrument[SIMBANK]["sharing_notice"] is None


def test_pages_without_such_figures_carry_no_line(world: World) -> None:
    open_account(world)
    world.apply(world.fill(SIMBANK, "BUY", "10", "1500"))
    for path in ("ledger", "settlements"):
        page = world.get(f"/v1/accounts/{ACCOUNT}/{path}")
        assert page["items"] and page["price_sources"] == [] and page["sharing_notice"] is None
