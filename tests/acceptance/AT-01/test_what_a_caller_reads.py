"""AT-01.12 to AT-01.14: market data, the portfolio and the oversight records, as each caller
may read them. All services run together."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_control import cli
from aadhi_sdk.db import Database

from .._platform import Caller, Platform, Workspace

R = models.Role


async def _pages(
    p: Platform, operation: str, who: Caller, size: int, **params: str
) -> AsyncIterator[list[dict[str, Any]]]:
    cursor = None
    while True:
        asked = {**params, "limit": str(size), **({"cursor": cursor} if cursor else {})}
        page = await p.call(operation, who, params=asked)
        assert len(page["items"]) <= size
        yield page["items"]
        cursor = page.get("next_cursor")
        if not cursor:
            return


@pytest.mark.scenario("AT-01.12")
@pytest.mark.req("V3-13.12")
async def test_oversight_records_come_in_pages_to_those_who_may_see_them(
    platform: Platform, organisation: Workspace
) -> None:
    """Two accounts each have approved and refused orders and reports. A person with one of
    the accounts reads that one's records, the risk officer reads both, another organisation
    none; page by page each record comes once, newest first."""
    p, ws, manager = platform, organisation, organisation.manager
    second = await ws.another_account()
    first, wanted, reports = ws.account, {}, {}
    for account in (first, second):
        ws.account, decided = account, []
        for fields in ({}, {"quantity": "100000000"}, {}):
            order = await p.call("submitOrder", manager, json=await ws.order(**fields))
            decided.append(order["risk_decision_id"])
        wanted[account] = decided
        reports[account] = [
            (await p.call(
                "createReport", manager,
                json={"kind": kind, "format": "CSV", "account_id": account},
            ))["report_id"]
            for kind in ("TRADES", "LEDGER", "JOURNAL")
        ]  # fmt: skip
    ws.account = first
    await p.deliver()
    trader = await p.member(ws.admin, R.TRADER_OPERATOR, accounts=(second,))
    outsider = await (await Workspace.create(p)).open_accounts()

    async def read(
        operation: str, who: Caller, name: Callable[[dict[str, Any]], str], when: str, **params: str
    ) -> list[str]:
        items = [i for size in (2,) async for page in _pages(p, operation, who, size, **params) for i in page]  # fmt: skip
        assert [i[when] for i in items] == sorted((i[when] for i in items), reverse=True)
        assert all(i["simulated"] is True for i in items)
        return [name(i) for i in items]

    async def risk(who: Caller, **params: str) -> list[str]:
        return await read("listRiskEvents", who, lambda i: str(i["risk_decision_id"]), "decided_at", **params)  # fmt: skip

    async def made(who: Caller) -> list[str]:
        return await read("listReports", who, lambda i: str(i["report_id"]), "created_at")

    both = wanted[first] + wanted[second]
    for who, expected in ((manager, both), (ws.officer, both), (trader, wanted[second])):
        assert sorted(await risk(who)) == sorted(expected)
    assert sorted(await risk(ws.officer, account_id=second)) == sorted(wanted[second])
    refused = await risk(ws.officer, outcome="REJECTED")
    assert sorted(refused) == sorted([wanted[first][1], wanted[second][1]])
    assert await risk(trader, account_id=first) == []

    every = reports[first] + reports[second]
    assert sorted(await made(manager)) == sorted(every)
    assert sorted(await made(trader)) == sorted(reports[second])
    for who in (outsider.manager, outsider.officer):
        assert await risk(who) == [] and await made(who) == []
    # A cursor is a place in the caller's own list. It opens nobody else's.
    page = await p.call("listRiskEvents", manager, params={"limit": "2"})
    borrowed = await p.ask(
        "listRiskEvents", outsider.manager, params={"cursor": page["next_cursor"]}
    )
    assert borrowed.status_code == 422 or borrowed.json()["items"] == []


@pytest.mark.scenario("AT-01.13")
@pytest.mark.req("V3-13.02", "V3-02.01")
async def test_market_data_goes_to_those_entitled_and_says_how_fresh_it_is(
    platform: Platform, organisation: Workspace
) -> None:
    """Nobody reads without signing in. Prices an exchange lets one person use for themselves
    do not exist for anybody else, and stop existing for that person when it is withdrawn.
    A price that stopped coming is marked as old, never shown as current."""
    p, who = platform, organisation.manager
    for operation, params in (("listInstruments", {}), ("getQuotes", {"instrument_ids": organisation.instrument})):  # fmt: skip
        assert (await p.ask(operation, None, params=params)).status_code == 401

    found = [i async for page in _pages(p, "listInstruments", who, 3, venue="SIM") for i in page]
    ids = [i["instrument_id"] for i in found]
    assert len(ids) == len(set(ids)) > 6
    assert {i["data_source"] for i in found} == {"SYNTHETIC"}
    searched = (await p.call("listInstruments", who, params={"q": "simbank"}))["items"]
    assert "SIMBANK" in {i["symbol"] for i in searched}

    # Own-use prices, for one personal workspace.
    owner = await p.workspace("INDIVIDUAL")

    async def exchange(caller: Caller) -> list[str]:
        listed = await p.call("listInstruments", caller, params={"venue": "COINDCX"})
        return [i["instrument_id"] for i in listed["items"]]

    async def own_use(allowed: bool) -> None:
        db = Database(p.database.service_dsn("control"), service="control", max_size=2)
        try:
            _, done = await cli.set_own_use_prices(db, email=owner.email, allowed=allowed)
        finally:
            await db.close()
        assert done
        await p.sign_in(owner)

    assert await exchange(owner) == await exchange(who) == []
    await own_use(True)
    theirs = await exchange(owner)
    assert theirs and await exchange(who) == []
    assert (await p.ask("getInstrument", owner, instrument_id=theirs[0])).status_code == 200
    for operation, kw in (
        ("getInstrument", {"instrument_id": theirs[0]}),
        ("getQuotes", {"params": {"instrument_ids": theirs[0]}}),
    ):
        assert (await p.ask(operation, who, **kw)).status_code == 404, operation  # type: ignore[arg-type]
    await own_use(False)
    assert await exchange(owner) == []

    # Freshness.
    async def quote() -> dict[str, Any]:
        answer = await p.call("getQuotes", who, params={"instrument_ids": organisation.instrument})
        [item] = answer["items"]
        return dict(item)

    fresh = await quote()
    assert fresh["stale"] is False and Decimal(fresh["bid"]) < Decimal(fresh["ask"])
    p.feed.silent.add(organisation.instrument)
    p.advance(minutes=5)
    old = await quote()
    assert old["stale"] is True
    p.feed.silent.clear()
    assert (await quote())["stale"] is False


@pytest.mark.scenario("AT-01.14")
@pytest.mark.req("V3-13.04")
async def test_a_portfolio_is_what_the_books_add_up_to(
    platform: Platform, organisation: Workspace
) -> None:
    """After two purchases and a sale, equity and exposure are recomputed here from the
    fills and the current prices. The portfolio says it was compared with the venue, and
    stops saying so when the two differ. Only those with the account read it."""
    p, ws, who = platform, organisation, organisation.manager
    found = await p.call("listInstruments", who, params={"q": "ETHINR", "venue": "SIM"})
    other, cash, held = found["items"][0]["instrument_id"], Decimal(500000), {}
    fills: list[dict[str, Any]] = []
    instrument = ws.instrument
    for target, side in ((instrument, "BUY"), (other, "BUY"), (instrument, "SELL")):
        ws.instrument = target
        body = await ws.order(side=side)
        if side == "SELL":
            body["quantity"] = str(Decimal(body["quantity"]) / 2)
        order = await p.call("submitOrder", who, json=body)
        assert order["state"] == "FILLED", order
        sign = 1 if side == "BUY" else -1
        for fill in order["fills"]:
            quantity = Decimal(fill["quantity"])
            held[target] = held.get(target, Decimal(0)) + sign * quantity
            cash -= sign * quantity * Decimal(fill["price"]["amount"])
            cash -= Decimal(fill["fees"]["total"])
        fills += order["fills"]
    ws.instrument = instrument
    await p.deliver()
    statement = ws.venue_statement(fills, cash=Decimal(500000))
    agreed = await p.call("reconcileVenueStatement", who, account_id=ws.account, json=statement)
    assert agreed["breaks"] == []

    with p.market_standing_still():
        seen = await p.call("getPortfolio", who, account_id=ws.account)
        quotes = await p.call("getQuotes", who, params={"instrument_ids": f"{instrument},{other}"})
        positions = (await p.call("listPositions", who, account_id=ws.account))["items"]
    prices = {q["instrument_id"]: q for q in quotes["items"]}
    assert {i["instrument_id"]: Decimal(i["quantity"]) for i in positions} == held
    worth = sum((Decimal(i["market_value"]["amount"]) for i in positions), Decimal(0))
    for item in positions:
        quote = prices[item["instrument_id"]]
        price = Decimal(item["market_value"]["amount"]) / Decimal(item["quantity"])
        assert Decimal(quote["bid"]) - 1 <= price <= Decimal(quote["ask"]) + 1
    a_paisa = Decimal("0.05")
    assert abs(Decimal(seen["cash"][0]["amount"]) - cash) <= a_paisa
    assert abs(Decimal(seen["equity"]["amount"]) - cash - worth) <= a_paisa
    assert (
        Decimal(seen["gross_exposure"]["amount"])
        == Decimal(seen["net_exposure"]["amount"])
        == worth
    )
    assert (seen["open_positions"], seen["simulated"]) == (2, True)
    assert seen["reconciliation_status"] == "RECONCILED"
    del statement["trades"][0]  # the venue's next statement no longer knows a trade we hold
    await p.call("reconcileVenueStatement", who, account_id=ws.account, json=statement)
    seen = await p.call("getPortfolio", who, account_id=ws.account)
    assert seen["reconciliation_status"] == "EXCEPTION"

    colleague = await p.member(ws.admin, R.TRADER_OPERATOR)
    stranger = (await Workspace.create(p)).manager
    for caller in (colleague, stranger):
        answer = await p.ask("getPortfolio", caller, account_id=ws.account)
        assert answer.status_code in {403, 404}
