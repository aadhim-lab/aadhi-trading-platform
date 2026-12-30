"""AT-21.11: alerts of TradingView, through the whole platform.

TradingView signs nothing, so what it sends is known by a secret address. The tests send the
text of an alert to that address, as TradingView does, and look at what came of it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from aadhi_ingress.signals.ports import Away

from .._browser import Site, expect
from .._outside import Sender, TradingView
from .._platform import Platform, Workspace

pytestmark = [
    pytest.mark.at("AT-21"),
    pytest.mark.req("V3-28.03"),
    pytest.mark.scenario("AT-21.11"),
]


@pytest.fixture
async def charts(platform: Platform) -> TradingView:
    ws = await (await Workspace.create(platform)).open_accounts()
    return await TradingView.registered(ws)


def kept(charts: TradingView) -> int:
    counted = charts.ws.platform.sql(
        "SELECT count(*) FROM ingress.signals WHERE source_id = %s", [charts.source["source_id"]]
    )
    return int(counted[0][0])


async def listed(charts: TradingView) -> list[dict[str, Any]]:
    params = {"source_id": charts.source["source_id"]}
    found = await charts.ws.platform.call("listSignals", charts.ws.manager, params=params)
    items: list[dict[str, Any]] = found["items"]
    return items


async def test_an_alert_becomes_an_idea_and_no_order(charts: TradingView) -> None:
    ws, p = charts.ws, charts.ws.platform
    tables = ("oms.orders", "risk.reservations", "oms.fills")
    before = [p.sql(f"SELECT count(*) FROM {table}") for table in tables]
    receipt = await charts.send()
    assert receipt["status"] == "ACCEPTED_AS_CANDIDATE", receipt
    assert (receipt["side"], receipt["quantity"]) == ("BUY", "2")
    assert receipt["instrument_id"] == ws.instrument
    # Delayed prices are of the same instrument, and a strategy alert writes the side its way.
    delayed = await charts.send(exchange="NSE_DLY", ticker="reliance", side="BUY", quantity="1")
    assert delayed["status"] == "ACCEPTED_AS_CANDIDATE", delayed
    for _ in range(3):
        await p.work()
        await p.deliver()
    assert [p.sql(f"SELECT count(*) FROM {table}") for table in tables] == before

    # The forecast is that of the strategy's own tested trades, on the ordinary signed record.
    evidence = await p.call(
        "getOpportunityEvidence", ws.manager, candidate_id=receipt["candidate_id"]
    )
    assert evidence["candidate"]["strategy_version"] == charts.version
    assert evidence["candidate"]["source_signal_id"] == f"outside:{receipt['signal_id']}"
    assert [s["signal_id"] for s in await listed(charts)] == [
        delayed["signal_id"],
        receipt["signal_id"],
    ]


async def test_only_the_secret_address_lets_an_alert_in(charts: TradingView) -> None:
    ws, p = charts.ws, charts.ws.platform
    source_id = charts.source["source_id"]
    wrong = [
        "x",
        source_id,
        charts.token[:-1],
        charts.token + "x",
        charts.token.swapcase(),
        "₹\x00",
    ]
    answers = [await charts.deliver(charts.alert(), token) for token in wrong]
    assert {a.status_code for a in answers} == {401}
    assert len({a.json()["detail"] for a in answers}) == 1
    assert kept(charts) == 0
    # The secret is kept nowhere: only its fingerprint, which is not an address.
    ((stored,),) = p.sql(
        "SELECT token_sha256 FROM ingress.signal_addresses WHERE source_id = %s", [source_id]
    )
    assert (await charts.deliver(charts.alert(), stored)).status_code == 401
    for table in ("idempotency_keys", "signal_sources", "signals", "outbox"):
        ((found,),) = p.sql(
            f"SELECT count(*) FROM ingress.{table} t WHERE strpos(t::text, %s) > 0", [charts.token]
        )
        assert found == 0, table
    trail = await p.call("listAuditEvents", ws.admin)
    assert charts.token not in json.dumps(trail)
    assert source_id in {e["resource_id"] for e in trail["items"]}

    # It has no key to change, and it ends at once.
    key = {"public_key": "A" * 42 + "B="}
    assert (await p.ask("addSignalKey", ws.manager, source_id=source_id, json=key)).status_code in (409, 422)  # fmt: skip
    await p.call("revokeSignalSource", ws.officer, source_id=source_id)
    assert (await charts.deliver(charts.alert())).status_code == 401
    assert kept(charts) == 0


async def test_the_address_is_shown_once_and_only_to_who_may_trade(platform: Platform) -> None:
    p = platform
    ws = await (await Workspace.create(p)).open_accounts()
    other = await (await Workspace.create(p)).open_accounts()
    sender = await Sender.registered(ws)
    body = TradingView.registration(sender)
    key = {"Idempotency-Key": "the-same-request-twice"}
    first = await p.ask("createTradingViewSource", ws.manager, json=body, headers=key)
    again = await p.ask("createTradingViewSource", ws.manager, json=body, headers=key)
    assert (first.status_code, again.status_code) == (201, 201)
    assert first.json()["token"] and again.json()["token"] == ""
    assert first.json()["source"] == again.json()["source"]
    source = first.json()["source"]
    assert (source["kind"], source["keys"]) == ("TRADINGVIEW", [])
    assert source["instruments"][0]["tradingview_symbol"] == TradingView.SYMBOL

    named = body["instruments"][0]
    refused = [
        (other.manager, {}, 403),
        (ws.officer, {}, 403),
        (await p.service("research", ws.tenant_id), {}, 403),
        (ws.manager, {"max_quantity": "0"}, 422),
        (ws.manager, {"instruments": [named, named]}, 422),
        (ws.manager, {"instruments": [{**named, "tradingview_symbol": "RELIANCE"}]}, 422),
        (ws.manager, {"instruments": [{**named, "instrument_id": "ins_" + "0" * 26}]}, 422),
    ]
    for who, changes, status in refused:
        answer = await p.ask("createTradingViewSource", who, json={**body, **changes})
        assert answer.status_code == status, (changes, answer.text)
    shown = await p.call("listSignalSources", other.manager)
    assert shown["items"] == []


async def test_an_alert_that_goes_no_further_says_why_on_the_screen(charts: TradingView) -> None:
    """Nobody reads the answer to TradingView, so every refusal is kept for the person."""
    alert = charts.alert
    unfilled = "{{strategy.order.action}}"
    cases: list[tuple[dict[str, Any] | bytes, str]] = [
        (b"RELIANCE crossing 2900", "MESSAGE_NOT_READABLE"),
        (b"", "MESSAGE_NOT_READABLE"),
        (b"[]", "MESSAGE_NOT_READABLE"),
        (b'{"a":' * 300, "MESSAGE_NOT_READABLE"),
        (b"\xff\xfe\x00", "MESSAGE_NOT_READABLE"),
        (alert(ticker="REL\x00"), "MESSAGE_NOT_READABLE"),
        (alert(price="2900"), "MESSAGE_NOT_READABLE"),
        (alert(confidence="0.99"), "MESSAGE_NOT_READABLE"),
        # What a caller may never set (AT-09.01), by the name of the field.
        (alert(tenant_id="ten_other"), "MESSAGE_NOT_READABLE"),
        (alert(user_id="usr_other", created_by="usr_other"), "MESSAGE_NOT_READABLE"),
        (alert(roles=["PLATFORM_SUPPORT"], status="APPROVED"), "MESSAGE_NOT_READABLE"),
        (alert(simulated=False, live=True), "MESSAGE_NOT_READABLE"),
        (alert(quantity=2), "MESSAGE_NOT_READABLE"),
        (alert(side=unfilled), "PLACEHOLDER_NOT_FILLED"),
        (alert(sent_at="yesterday"), "TIME_NOT_VALID"),
        (alert(sent_at="2026-02-31T09:15:00Z"), "TIME_NOT_VALID"),
        (alert(sent_at="9999-12-31T23:59:59Z"), "TIME_NOT_VALID"),
        (alert(age=400), "STALE"),
        (alert(age=-120), "SENT_IN_THE_FUTURE"),
        (alert(ticker="TCS"), "INSTRUMENT_NOT_MAPPED"),
        (alert(exchange="BSE"), "INSTRUMENT_NOT_MAPPED"),
        (alert(side="hold"), "SIDE_NEEDED"),
        (alert(quantity="11"), "QUANTITY_OUT_OF_SCOPE"),
        (alert(quantity="-1"), "QUANTITY_NOT_VALID"),
        (alert(side="sell"), "NO_TESTED_FORECAST"),
    ]
    for sent, reason in cases:
        answer = await charts.deliver(sent)
        assert answer.status_code == 202, (sent, answer.text)
        receipt = answer.json()
        assert receipt["reason_code"] == reason, (sent, receipt)
        assert receipt["status"] in ("REJECTED", "QUARANTINED") and receipt["detail"]
        assert receipt["candidate_id"] is None
    on_screen = await listed(charts)
    assert [s["reason_code"] for s in on_screen] == [reason for _, reason in reversed(cases)]
    assert "NSE:TCS" in next(s for s in on_screen if s["instrument_id"] == "NSE:TCS")["detail"]
    opportunities = await charts.ws.platform.call("listOpportunities", charts.ws.manager)
    assert opportunities["items"] == []
    # Larger than any alert: not kept.
    assert (await charts.deliver(b"x" * 2049)).status_code == 422
    assert kept(charts) == len(cases)


async def test_the_same_alert_counts_once(charts: TradingView) -> None:
    alert = charts.alert()
    answers = await asyncio.gather(*(charts.deliver(alert) for _ in range(6)))
    assert {a.status_code for a in answers} <= {202, 503}
    late = (await charts.deliver(alert)).json()
    assert late["status"] == "DUPLICATE" and late["candidate_id"]
    assert kept(charts) == 1
    p = charts.ws.platform
    assert len((await p.call("listOpportunities", charts.ws.manager))["items"]) == 1


async def test_tradingview_is_answered_in_time_and_the_alert_is_not_lost(
    charts: TradingView, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It hangs up after three seconds and sends again only after an answer like 503."""
    gateway = charts.ws.platform.apps["ingress"].state.signals
    assert gateway._answer_within < 3
    monkeypatch.setattr(gateway, "_answer_within", 0.05)
    assess, may_answer = gateway._ports.assess, asyncio.Event()

    async def slow(*args: Any) -> Any:
        await may_answer.wait()
        return await assess(*args)

    monkeypatch.setattr(gateway._ports, "assess", slow)
    alert = charts.alert()
    assert (await charts.deliver(alert)).status_code == 503
    (waiting,) = await listed(charts)
    assert waiting["reason_code"] == "BEING_ASSESSED"
    may_answer.set()
    await asyncio.gather(*gateway._going_on)
    # It was assessed without another try, and the next try only hears of it.
    (settled,) = await listed(charts)
    assert settled["status"] == "ACCEPTED_AS_CANDIDATE"
    assert (await charts.deliver(alert)).json()["status"] == "DUPLICATE"

    # When the rules do not answer at all, the next try goes on from there.
    async def away(*args: Any) -> Any:
        raise Away("not there")

    monkeypatch.setattr(gateway, "_answer_within", 5)
    monkeypatch.setattr(gateway._ports, "assess", away)
    second = charts.alert(quantity="3")
    assert (await charts.deliver(second)).status_code == 503
    monkeypatch.setattr(gateway._ports, "assess", assess)
    assert (await charts.deliver(second)).json()["status"] == "ACCEPTED_AS_CANDIDATE"
    assert kept(charts) == 2


async def test_a_source_of_tradingview_cannot_flood(platform: Platform) -> None:
    ws = await (await Workspace.create(platform)).open_accounts()
    charts = await TradingView.registered(ws, max_per_minute=2)
    sent = [charts.alert(quantity=str(n)) for n in (1, 2, 3)]
    assert [(await charts.deliver(a)).status_code for a in sent] == [202, 202, 429]


async def test_a_person_connects_tradingview_on_the_web_and_reads_what_came_of_an_alert(
    site: Site, platform: Platform
) -> None:
    """From the button to the idea: what the page says to paste is what the gateway takes."""
    ws = await (await Workspace.create(platform)).open_accounts()
    await Sender.registered(ws)  # a strategy that passed its tests
    terms = await platform.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    page = await site.signed_in(ws.manager, "/strategies/sources")
    await page.get_by_role("button", name="Connect TradingView").click()
    await page.get_by_label("Instrument", exact=True).fill(terms["symbol"])
    found = page.get_by_role("list", name="Matching instruments").get_by_role("button")
    await found.filter(has_text=terms["venue"]).first.click()
    await page.get_by_label(f"What TradingView calls {terms['symbol']}").fill(
        f"COINDCX:{terms['symbol']}"
    )
    await page.get_by_label("Largest quantity of one alert").fill("2")
    await page.get_by_role("button", name="Connect it").click()
    address = await page.get_by_label("Webhook URL").input_value()
    text = await page.get_by_label("Message of the alert").first.inner_text()
    await page.get_by_role("button", name="I have copied the address").click()
    await expect(page.get_by_label("Webhook URL")).to_have_count(0)

    # What TradingView does with the two.
    filled = TradingView.alert(exchange="COINDCX", ticker=terms["symbol"])
    for name, part in (("exchange", "exchange"), ("ticker", "ticker"), ("timenow", "sent_at")):
        text = text.replace("{{" + name + "}}", filled[part])
    where = httpx.URL(address)
    # Not through the website, whatever the sender says about itself: only the API address
    # knows where an alert comes from.
    async with httpx.AsyncClient(base_url=site.address, trust_env=False) as outside:
        around = await outside.post(
            f"/api{where.path}", params=dict(where.params), content=text.encode(),
            headers={"Origin": site.address, "Content-Type": "application/json"},
        )  # fmt: skip
    assert around.status_code == 404, around.text
    answer = await platform.http["ingress"].post(
        where.path, params=dict(where.params), content=text.encode()
    )
    assert (answer.status_code, answer.json()["status"]) == (202, "ACCEPTED_AS_CANDIDATE")

    card = page.get_by_role("region", name="What it sent").first
    await expect(card.get_by_text("Assessed")).to_be_visible()
    await card.get_by_role("link", name="See why").click()
    await page.wait_for_url(f"**/strategies/opportunities/{answer.json()['candidate_id']}")
    assert site.complaints == []
