"""CoinDCX prices inside the data service: off unless switched on, served only to our own
testers, and never able to take the simulated market down. Evidence for V3-14.03 and
V3-07.02, acceptance group AT-03. The exchange here is a stand-in; no test uses the network."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from aadhi_adapter_coindcx import CoinDCXFeed
from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.synthetic import SyntheticFeed
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-14.03", "V3-07.02"), pytest.mark.at("AT-03")]

INTERNAL = models.DataSource.EXCHANGE_PUBLIC_INTERNAL


class Exchange:
    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.down = False
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.path == "/exchange/ticker":
            stamp = int(self.clock().timestamp()) - 1
            body = (
                '[{"market":"BTCINR","last_price":"8512345.67","bid":"8512000.01",'
                f'"ask":"8512999.99","volume":"12.5","timestamp":{stamp}}}]'
            )
            return httpx.Response(200, content=body.encode())
        if request.url.path == "/exchange/v1/markets_details":
            body = '[{"symbol":"BTCINR","pair":"I-BTC_INR","status":"active"}]'
            return httpx.Response(200, content=body.encode())
        start = int(request.url.params["startTime"])
        body = f'[{{"open":8500000.10,"high":8500100.3,"low":8499990,"close":8500050.25,"volume":0.5,"time":{start}}}]'
        return httpx.Response(200, content=body.encode())


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    exchange = Exchange(clock)
    listed = [i for i in master.all() if i.venue == "COINDCX"]
    feed = CoinDCXFeed(
        listed,
        client=httpx.AsyncClient(transport=httpx.MockTransport(exchange.handler)),
        clock=clock,
    )
    app = create_app(
        token_verifier=verifier,
        master=master,
        clock=clock,
        feeds={
            models.DataSource.SYNTHETIC: SyntheticFeed(master, clock=clock),
            INTERNAL: feed,
        },
    )
    btc = master.by_symbol("COINDCX", "BTCINR")
    assert btc is not None
    return {
        "client": TestClient(app),
        "exchange": exchange,
        "btc": btc.instrument_id,
        "clock": clock,
    }


def test_the_seed_lists_six_internal_coindcx_markets() -> None:
    listed = [i for i in load_seed().all() if i.venue == "COINDCX"]
    assert sorted(i.symbol for i in listed) == [
        "BTCINR", "BTCUSDT", "ETHINR", "ETHUSDT", "SOLINR", "XRPINR",
    ]  # fmt: skip
    assert {i.data_source for i in listed} == {INTERNAL}
    assert {i.calendar for i in listed} == {"24x7"}
    CoinDCXFeed(listed)  # the adapter accepts exactly these records


def test_the_exchange_feed_is_off_unless_switched_on(
    monkeypatch: pytest.MonkeyPatch, verifier: Any
) -> None:
    monkeypatch.delenv("AADHI_DATA_COINDCX_ENABLED", raising=False)
    assert INTERNAL not in create_app(token_verifier=verifier).state.market._feeds
    monkeypatch.setenv("AADHI_DATA_COINDCX_ENABLED", "false")
    assert INTERNAL not in create_app(token_verifier=verifier).state.market._feeds
    monkeypatch.setenv("AADHI_DATA_COINDCX_ENABLED", "true")
    feed = create_app(token_verifier=verifier).state.market._feeds[INTERNAL]
    assert isinstance(feed, CoinDCXFeed) and feed.manifest.venue == "COINDCX"


def test_a_tester_gets_exact_exchange_prices_and_a_customer_gets_nothing(
    world: dict[str, Any], trader: dict[str, str], tester: dict[str, str]
) -> None:
    client, btc = world["client"], world["btc"]
    (quote,) = client.get(f"/v1/markets/quotes?instrument_ids={btc}", headers=tester).json()[
        "items"
    ]
    assert (quote["bid"], quote["last"], quote["ask"]) == (
        "8512000.01", "8512345.67", "8512999.99",
    )  # fmt: skip
    assert quote["data_source"] == "EXCHANGE_PUBLIC_INTERNAL" and quote["stale"] is False
    candles = client.get(
        f"/v1/markets/candles?instrument_id={btc}&interval=1h"
        "&from=2026-12-22T00:00:00Z&to=2026-12-22T05:00:00Z",
        headers=tester,
    ).json()
    assert candles["data_source"] == "EXCHANGE_PUBLIC_INTERNAL"
    assert candles["items"][0]["open"] == "8500000.10" and candles["items"][0]["volume"] == "0.5"

    before = world["exchange"].calls
    for url in (
        f"/v1/markets/quotes?instrument_ids={btc}",
        f"/v1/markets/instruments/{btc}",
        f"/v1/markets/candles?instrument_id={btc}&interval=1h"
        "&from=2026-12-22T00:00:00Z&to=2026-12-22T05:00:00Z",
    ):
        assert client.get(url, headers=trader).status_code == 404
    assert world["exchange"].calls == before  # a refused caller causes no call to the exchange


def test_an_exchange_outage_marks_its_prices_stale_and_leaves_the_simulated_market_alone(
    world: dict[str, Any], trader: dict[str, str], tester: dict[str, str]
) -> None:
    client, btc, clock = world["client"], world["btc"], world["clock"]
    url = f"/v1/markets/quotes?instrument_ids={btc}"
    assert client.get(url, headers=tester).json()["items"][0]["stale"] is False
    world["exchange"].down = True
    clock.advance(seconds=120)
    (late,) = client.get(url, headers=tester).json()["items"]
    assert late["stale"] is True and late["last"] == "8512345.67"  # the old price, marked
    history = client.get(
        f"/v1/markets/candles?instrument_id={btc}&interval=1d"
        "&from=2026-11-01T00:00:00Z&to=2026-11-05T00:00:00Z",
        headers=tester,
    )
    assert history.status_code == 503 and history.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert client.get("/readyz").status_code == 200
    simulated = client.get("/v1/markets/instruments?venue=SIM&q=SIMBANK", headers=trader).json()
    sim = simulated["items"][0]["instrument_id"]
    (quote,) = client.get(f"/v1/markets/quotes?instrument_ids={sim}", headers=trader).json()[
        "items"
    ]
    assert quote["data_source"] == "SYNTHETIC"
