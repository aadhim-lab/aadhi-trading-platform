"""CoinDCX prices inside the data service: off unless switched on, served only to our own
testers, and never able to take the simulated market down. Evidence for V3-14.03 and
V3-07.02, acceptance group AT-03. The exchange here is a stand-in; no test uses the network."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
import pytest
from aadhi_adapter_coindcx import CoinDCXFeed
from aadhi_contracts import models
from aadhi_data.entitlements import (
    EXCHANGE_INTERNAL_SCOPE,
    OPEN_SOURCES,
    visible_sources,
    workspace_sources,
)
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.personal_store import MemoryPersonalStore
from aadhi_data.synthetic import SyntheticFeed
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import service_subject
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
    allowed: set[str] = set()
    store = MemoryPersonalStore()

    async def sources(tenant_id: str) -> frozenset[models.DataSource]:
        return OPEN_SOURCES | {INTERNAL} if tenant_id in allowed else OPEN_SOURCES

    app = create_app(
        token_verifier=verifier,
        sources=sources,
        personal_store=store,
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
        "allowed": allowed,
        "store": store,
        "check": app.state.alert_evaluator.run_once,
        "sim": next(i.instrument_id for i in master.all() if i.symbol == "SIMBANK"),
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


COINDCX_LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


@pytest.mark.req("V3-14.05")
def test_every_answer_with_prices_says_whose_they_are_and_that_they_are_not_for_sharing(
    world: dict[str, Any], tester: dict[str, str]
) -> None:
    """The source and the line are on the instrument (alone and in the list), its quotes, its
    chart and a compared chart, its settlement prices and an alert on it. Generated prices
    are named as open and carry no line."""
    client, btc, sim = world["client"], world["btc"], world["sim"]
    span = "from=2026-12-22T00:00:00Z&to=2026-12-22T05:00:00Z"

    def get(path: str) -> dict[str, Any]:
        response = client.get(f"/v1/markets/{path}", headers=tester)
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    def answers(instrument_id: str, venue: str) -> list[dict[str, Any]]:
        listed = get(f"instruments?venue={venue}")["items"]
        alert = client.post(
            "/v1/markets/price-alerts",
            json={"instrument_id": instrument_id, "condition": "ABOVE", "price": "900000000"},
            headers=tester | {"Idempotency-Key": f"alert-on-{instrument_id}"},
        )
        assert alert.status_code == 201, alert.text
        series = get(f"candles/compare?instrument_ids={instrument_id}&interval=1h&{span}")
        return [
            get(f"instruments/{instrument_id}"),
            next(i for i in listed if i["instrument_id"] == instrument_id),
            get(f"quotes?instrument_ids={instrument_id}")["items"][0],
            get(f"candles?instrument_id={instrument_id}&interval=1h&{span}"),
            series["series"][0],
            get(f"instruments/{instrument_id}/settlement-prices?from=2026-12-21&to=2026-12-22"),
            alert.json(),
        ]

    closed = answers(btc, "COINDCX")
    assert [a.get("sharing_notice") for a in closed] == [COINDCX_LINE] * 7
    assert [a["price_source"] for a in closed[:-1]] == [
        {"provider": "CoinDCX", "venue": "COINDCX", "data_source": INTERNAL.value,
         "sharing": "NOT_FOR_SHARING"}
    ] * 6  # fmt: skip
    opened = answers(sim, "SIM")
    assert [a.get("sharing_notice") for a in opened] == [None] * 7
    assert {a["price_source"]["sharing"] for a in opened[:-1]} == {"OPEN"}

    # A quote with no price to show still says whose it would have been.
    world["exchange"].down = True
    eth = next(
        i["instrument_id"] for i in get("instruments?venue=COINDCX&q=ETHINR")["items"]
    )  # fmt: skip
    empty = get(f"quotes?instrument_ids={eth}")["items"][0]
    assert empty.get("last") is None and empty["sharing_notice"] == COINDCX_LINE


@pytest.mark.req("V3-14.05")
async def test_an_alert_on_exchange_prices_waits_while_its_workspace_may_not_see_them(
    world: dict[str, Any], tester: dict[str, str], tenants: tuple[str, str]
) -> None:
    """Without the permission the exchange is not asked, no price is stored and nobody is
    told, and an alert on open prices is checked as always. With it the alert goes on."""
    client, allowed = world["client"], world["allowed"]
    for name, price in ((world["btc"], "1"), (world["sim"], "0.05")):
        made = client.post(
            "/v1/markets/price-alerts",
            json={"instrument_id": name, "condition": "ABOVE", "price": price},
            headers=tester | {"Idempotency-Key": f"alert-on-{name}"},
        )
        assert made.status_code == 201, made.text
    allowed.add(tenants[1])  # another workspace's permission is not this one's
    before = world["exchange"].calls
    assert await world["check"]() == (1, 0), "the alert on generated prices fired"
    assert world["exchange"].calls == before
    waiting = [a for _, a in await world["store"].active_alerts(10)]
    assert [(a.instrument_id, a.triggered_price) for a in waiting] == [(world["btc"], None)]
    assert len(world["store"].outbox) == 1

    allowed.add(tenants[0])
    assert await world["check"]() == (1, 0)
    fired = world["store"].outbox[-1].payload
    assert (fired["triggered_price"], fired["sharing_notice"]) == ("8512345.67", COINDCX_LINE)


@pytest.mark.req("V3-14.05")
async def test_what_a_workspace_may_see_fails_closed(tenants: tuple[str, str]) -> None:
    """The scope in the token that the control service gives this service for the workspace
    decides. No answer, no way to ask, or a token for another workspace opens nothing."""
    mine, other = tenants

    class Tokens:
        async def token_for(self, tenant_id: str) -> str:
            if tenant_id == "down":
                raise ApiError.dependency_unavailable("Sign-in")
            return tenant_id

    class Verifier:
        def __init__(self, tenant_id: str, *scopes: str) -> None:
            self.claims = models.AccessTokenClaims(
                iss="control", sub=service_subject("data"), aud="aadhi", exp=2, iat=1, jti="j", roles=[], mfa=True,
                tenant_id=tenant_id, scopes=["service:data", *scopes], actor_type="SERVICE",
                mode_ceiling=models.ExecutionMode.PAPER,
            )  # fmt: skip

        async def verify(self, token: str) -> models.AccessTokenClaims:
            return self.claims

    tokens: Any = Tokens()
    holder, plain = Verifier(mine, EXCHANGE_INTERNAL_SCOPE), Verifier(mine)
    assert await workspace_sources(tokens, holder)(mine) == OPEN_SOURCES | {INTERNAL}
    assert await workspace_sources(tokens, plain)(mine) == OPEN_SOURCES
    assert await workspace_sources(tokens, holder)(other) == OPEN_SOURCES
    assert await workspace_sources(tokens, holder)("down") == OPEN_SOURCES
    assert await workspace_sources(None, holder)(mine) == OPEN_SOURCES
    assert await workspace_sources(tokens, None)(mine) == OPEN_SOURCES
    assert visible_sources(Principal.from_claims(plain.claims)) == OPEN_SOURCES


@pytest.mark.req("V3-17.08")
@pytest.mark.at("AT-10")
def test_the_age_of_real_prices_is_counted_when_they_leave_and_when_they_are_seen(
    world: dict[str, Any], tester: dict[str, str], trader: dict[str, str]
) -> None:
    client, btc = world["client"], world["btc"]
    url = f"/v1/markets/quotes?instrument_ids={btc}"

    def counted(line: str) -> float:
        lines = client.get("/metrics").text.splitlines()
        return float(next((x for x in lines if x.startswith(line + " ")), "x 0").split()[-1])

    source = 'source="EXCHANGE_PUBLIC_INTERNAL"'
    answer = client.get(url, headers=tester).json()
    assert datetime.fromisoformat(answer["served_at"]) == world["clock"]()
    (quote,) = answer["items"]
    age = datetime.fromisoformat(answer["served_at"]) - datetime.fromisoformat(quote["as_of"])
    assert counted(f"aadhi_price_age_seconds_sum{{{source}}}") == age.total_seconds()
    assert counted(f"aadhi_screen_price_lag_seconds_count{{{source}}}") == 0

    # The next request says when the screen showed the answer before it.
    client.get(url + "&screen_lag_ms=950", headers=tester)
    client.get(url + "&screen_lag_ms=1600", headers=tester)
    assert counted(f"aadhi_screen_price_lag_seconds_count{{{source}}}") == 2
    assert counted(f'aadhi_screen_price_lag_seconds_bucket{{le="1.0",{source}}}') == 1
    assert client.get(url + "&screen_lag_ms=-1", headers=tester).status_code == 422
    assert client.get(url + "&screen_lag_ms=600001", headers=tester).status_code == 422

    # Generated prices have no exchange, and who may not see a price measures nothing.
    made_up = f"/v1/markets/quotes?instrument_ids={world['sim']}&screen_lag_ms=5"
    assert client.get(made_up, headers=trader).status_code == 200
    assert client.get(url + "&screen_lag_ms=5", headers=trader).status_code == 404
    text = client.get("/metrics").text
    assert counted(f"aadhi_screen_price_lag_seconds_count{{{source}}}") == 2
    assert 'aadhi_screen_price_lag_seconds_count{source="SYNTHETIC"}' not in text
    # Nothing says who looked at what.
    assert btc not in text and "8512345" not in text

    world["exchange"].down = True
    world["clock"].advance(minutes=1)
    client.get(url, headers=tester)
    assert counted(f'aadhi_price_answers_total{{{source},state="stale"}}') == 1
