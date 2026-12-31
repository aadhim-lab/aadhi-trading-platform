"""The data service over HTTP. Evidence for V3-13.02 (entitled search and data with a
freshness flag), V3-07.04 (a broken feed is marked, never hidden) and AT-01, AT-03, AT-05."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from aadhi_contracts import models, operations
from aadhi_data.instruments import InstrumentMaster, load_seed
from aadhi_data.main import SERVICE, create_app
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import Fault, FaultyFeed
from aadhi_sdk import conformance
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-13.02", "V3-07.04"), pytest.mark.at("AT-01", "AT-03", "AT-05")]


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    internal = master.by_symbol("COINDCX", "BTCINR")
    assert internal is not None
    feed = FaultyFeed(SyntheticFeed(master, clock=clock))
    app = create_app(
        token_verifier=verifier, master=master, clock=clock,
        feeds={models.DataSource.SYNTHETIC: feed},
    )  # fmt: skip
    return {
        "client": TestClient(app), "app": app, "master": master, "feed": feed,
        "clock": clock, "internal": internal,
    }  # fmt: skip


def sim(master: InstrumentMaster, symbol: str) -> str:
    instrument = master.by_symbol("SIM", symbol)
    assert instrument is not None
    return instrument.instrument_id


def test_service_health_and_contract_conformance() -> None:
    app = create_app()
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/readyz").json()["checks"] == {"instruments": True, "feeds": True}
    assert client.get("/version").json()["live_trading_enabled"] is False
    assert conformance.unexpected_routes(app, SERVICE) == set()
    assert conformance.missing_operations(app, SERVICE) == ()
    assert {op.operation_id for op in operations.owned_by(SERVICE)} == {
        "listConnectors", "listInstruments", "registerInstruments", "listWatchlists", "createWatchlist", "getWatchlist", "replaceWatchlist", "deleteWatchlist", "listPriceAlerts", "createPriceAlert", "getPriceAlert", "deletePriceAlert", "rearmPriceAlert", "listCorporateActions", "recordCorporateAction", "removeCorporateAction", "getInstrument", "getQuotes", "getCandles", "getCandleSeries", "listNews", "getPriceGapWatch", "listSettlementPrices", "listFinalSettlements", "getOptionChain", "getContractPayoff",
    }  # fmt: skip


@pytest.mark.parametrize(
    "path",
    ["/v1/markets/instruments", "/v1/markets/quotes?instrument_ids=x", "/v1/markets/candles"],
)
def test_nothing_is_served_without_a_valid_sign_in(world: dict[str, Any], path: str) -> None:
    assert world["client"].get(path).status_code == 401
    bad = world["client"].get(path, headers={"Authorization": "Bearer forged"})
    assert bad.status_code == 401 and bad.json()["code"] == "UNAUTHENTICATED"
    # With no verifier installed the service is closed, not open.
    assert (
        TestClient(create_app()).get(path, headers={"Authorization": "Bearer trader"}).status_code
        == 401
    )


def test_instrument_search_and_paging(world: dict[str, Any], trader: dict[str, str]) -> None:
    client = world["client"]
    found = client.get("/v1/markets/instruments?q=RELI&venue=NSE", headers=trader).json()
    assert [(i["symbol"], i["tick_size"], i["data_source"]) for i in found["items"]] == [
        ("RELIANCE", "0.05", "USER_HISTORY")
    ]
    seen, cursor = [], None
    while True:
        url = "/v1/markets/instruments?asset_class=CRYPTO_SPOT&limit=4"
        page = client.get(url + (f"&cursor={cursor}" if cursor else ""), headers=trader).json()
        seen += [(i["symbol"], i["venue"]) for i in page["items"]]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    first = ["BTCINR", "BTCUSDT", "ETHINR", "ETHUSDT", "SOLINR", "XRPINR"]
    assert [s for s, venue in seen if venue == "SIM"] == first
    assert [s for s, venue in seen if venue == "SIM2"] == ["BTCINR", "ETHINR", "SOLINR", "XRPINR"]
    assert len(seen) == 10
    assert client.get("/v1/markets/instruments?limit=0", headers=trader).status_code == 422
    assert client.get("/v1/markets/instruments?cursor=junk", headers=trader).status_code == 422
    response = client.get("/v1/markets/instruments", headers=trader)
    assert response.headers["X-Aadhi-Simulated"] == "true"


def test_exchange_prices_are_hidden_from_everyone_but_our_testers(
    world: dict[str, Any], trader: dict[str, str], tester: dict[str, str]
) -> None:
    client, internal = world["client"], world["internal"].instrument_id
    listed = client.get("/v1/markets/instruments?venue=COINDCX", headers=trader).json()
    assert listed["items"] == []
    for url in (
        f"/v1/markets/instruments/{internal}",
        f"/v1/markets/quotes?instrument_ids={internal}",
        f"/v1/markets/candles?instrument_id={internal}&interval=1d"
        "&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z",
    ):
        hidden = client.get(url, headers=trader)
        missing = client.get(url.replace(internal, new_id("instrument")), headers=trader)
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json()["title"] == missing.json()["title"]  # indistinguishable
        assert client.get(url, headers=tester).status_code == 200
    listed = client.get("/v1/markets/instruments?venue=COINDCX", headers=tester).json()
    assert internal in [i["instrument_id"] for i in listed["items"]] and len(listed["items"]) == 6
    assert {i["data_source"] for i in listed["items"]} == {"EXCHANGE_PUBLIC_INTERNAL"}


def test_quotes_carry_a_freshness_flag_and_their_source(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    ids = [sim(world["master"], "SIMBANK"), sim(world["master"], "BTCINR")]
    body = (
        world["client"]
        .get(f"/v1/markets/quotes?instrument_ids={','.join(ids)}", headers=trader)
        .json()
    )
    assert [q["instrument_id"] for q in body["items"]] == ids
    for item in body["items"]:
        assert item["stale"] is False and item["data_source"] == "SYNTHETIC"
        assert isinstance(item["bid"], str) and float(item["bid"]) < float(item["ask"])
        assert item["as_of"] == "2026-12-23T06:00:30Z"
    events = world["app"].state.event_sink.events("market.quote/v1")
    assert [e.partition_key for e in events] == ids and all(e.simulated for e in events)


def test_a_reference_instrument_has_no_price_and_says_so(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    """No licence, no price: a real symbol never shows a made-up or borrowed number."""
    nse = world["master"].by_symbol("NSE", "RELIANCE").instrument_id
    (item,) = (
        world["client"]
        .get(f"/v1/markets/quotes?instrument_ids={nse}", headers=trader)
        .json()["items"]
    )
    assert item["stale"] is True and item["data_source"] == "USER_HISTORY"
    assert item["bid"] is None and item["ask"] is None and item["last"] is None
    candles = (
        world["client"]
        .get(
            f"/v1/markets/candles?instrument_id={nse}&interval=1d&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z",
            headers=trader,
        )
        .json()
    )
    assert candles["items"] == [] and candles["data_source"] == "USER_HISTORY"


def test_a_closed_market_is_served_as_stale(world: dict[str, Any], trader: dict[str, str]) -> None:
    world["clock"].now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)  # Saturday
    ids = [sim(world["master"], "SIMBANK"), sim(world["master"], "BTCINR")]
    bank, btc = (
        world["client"]
        .get(f"/v1/markets/quotes?instrument_ids={','.join(ids)}", headers=trader)
        .json()["items"]
    )
    assert bank["stale"] is True and bank["as_of"] == "2026-12-25T10:00:00Z" and bank["bid"] is None
    assert btc["stale"] is False  # crypto never closes
    assert world["app"].state.market.monitor.recent_issues() == []  # a normal close is no alarm


def test_a_broken_feed_is_marked_stale_never_hidden_and_never_replaced_by_bad_data(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    """AT-03 end to end: outage, frozen feed, replayed, crossed and absurd quotes."""
    client, clock, feed = world["client"], world["clock"], world["feed"]
    btc = sim(world["master"], "BTCINR")
    url = f"/v1/markets/quotes?instrument_ids={btc}"

    def ask() -> dict[str, Any]:
        response = client.get(url, headers=trader)
        assert response.status_code == 200
        return response.json()["items"][0]  # type: ignore[no-any-return]

    good = ask()
    assert good["stale"] is False

    feed.then(Fault.DOWN, Fault.DROP, Fault.REPEAT)
    clock.advance(seconds=2)
    assert ask() == good | {"stale": False}  # outage: last good quote, still within the limit
    clock.advance(seconds=10)
    stale = ask()  # nothing arrived
    assert (
        stale["stale"] is True and stale["last"] == good["last"] and stale["as_of"] == good["as_of"]
    )
    assert ask()["stale"] is True  # the feed repeats itself: frozen, still stale

    feed.then(Fault.CROSSED, Fault.SPIKE, Fault.FUTURE)
    for _ in range(3):
        clock.advance(seconds=1)
        held = ask()
        assert held["stale"] is True and held["last"] == good["last"]  # bad data never served

    clock.advance(seconds=1)
    fresh = ask()  # the feed is healthy again
    assert fresh["stale"] is False and fresh["sequence"] > good["sequence"]

    feed.then(Fault.NONE, Fault.REWIND)
    clock.advance(seconds=1)
    newer = ask()
    clock.advance(seconds=1)
    assert ask()["sequence"] == newer["sequence"]  # an old quote cannot replace a newer one

    raised = [i.kind.value for i in world["app"].state.market.monitor.recent_issues()]
    assert raised == ["STALE", "CROSSED_BOOK", "OUTLIER", "OUTLIER", "OUT_OF_ORDER"]
    published = world["app"].state.event_sink.events("market.quality/v1")
    assert [e.payload["kind"] for e in published] == raised
    assert all(e.producer == "data" and e.partition_key == btc for e in published)


def test_quote_request_limits(world: dict[str, Any], trader: dict[str, str]) -> None:
    client = world["client"]
    assert client.get("/v1/markets/quotes?instrument_ids=", headers=trader).status_code == 422
    assert (
        client.get("/v1/markets/quotes?instrument_ids=RELIANCE", headers=trader).status_code == 422
    )
    many = ",".join(new_id("instrument") for _ in range(101))
    assert (
        client.get(f"/v1/markets/quotes?instrument_ids={many}", headers=trader).status_code == 422
    )
    unknown = client.get(
        f"/v1/markets/quotes?instrument_ids={new_id('instrument')}", headers=trader
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "NOT_FOUND"


def test_candles_page_through_history_and_stop_at_now(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    bank = sim(world["master"], "SIMBANK")
    url = (
        f"/v1/markets/candles?instrument_id={bank}&interval=15m"
        "&from=2026-12-22T00:00:00%2B00:00&to=2026-12-31T00:00:00Z&limit=20"
    )
    starts, cursor, pages = [], None, 0
    while True:
        page = (
            world["client"]
            .get(url + (f"&cursor={cursor}" if cursor else ""), headers=trader)
            .json()
        )
        assert page["data_source"] == "SYNTHETIC" and page["interval"] == "15m"
        starts += [c["start"] for c in page["items"]]
        pages += 1
        cursor = page.get("next_cursor")
        if not cursor:
            break
    # Tuesday has 25 bars; Wednesday is open until 06:00:30, so 9 bars have closed.
    assert pages == 2 and len(starts) == 34 and starts == sorted(set(starts))
    assert starts[0] == "2026-12-22T03:45:00Z" and starts[-1] == "2026-12-23T05:45:00Z"
    first = world["client"].get(url, headers=trader).json()["items"][0]
    assert all(isinstance(first[k], str) for k in ("open", "high", "low", "close", "volume"))


def test_candle_request_validation(world: dict[str, Any], trader: dict[str, str]) -> None:
    client, bank = world["client"], sim(world["master"], "SIMBANK")
    base = f"/v1/markets/candles?instrument_id={bank}"
    bad = [
        "&interval=1d&from=2026-12-20T00:00:00Z&to=2026-12-01T00:00:00Z",  # backwards
        "&interval=1d&from=2000-01-01T00:00:00Z&to=2026-12-01T00:00:00Z",  # too long
        "&interval=2m&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z",  # no such interval
        "&interval=1d&from=2026-12-01T00:00:00&to=2026-12-20T00:00:00Z",  # no time zone
        "&interval=1d&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z&cursor=junk",
        "&interval=1d&from=2026-12-01T00:00:00Z&to=2026-12-20T00:00:00Z&limit=501",
    ]
    for query in bad:
        response = client.get(base + query, headers=trader)
        assert response.status_code == 422, query
        assert response.headers["content-type"] == "application/problem+json"


def test_sign_in_is_configured_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a key-set URL the service is closed; with one it builds a verifier."""
    monkeypatch.delenv("AADHI_AUTH_JWKS_URL", raising=False)
    closed = TestClient(create_app())
    assert (
        closed.get("/v1/markets/instruments", headers={"Authorization": "Bearer x"}).status_code
        == 401
    )
    monkeypatch.setenv("AADHI_AUTH_JWKS_URL", "http://control:8000/.well-known/jwks.json")
    configured = TestClient(create_app())
    # The key set is unreachable here, so a token still cannot be accepted.
    assert configured.get(
        "/v1/markets/instruments", headers={"Authorization": "Bearer x"}
    ).status_code in (401, 503)
