"""Connector capabilities: declared, published and enforced by the server. Evidence for
V3-02.01 (capability manifest and eligibility matrix), V3-14.08 (unsupported operations
are rejected predictably) and V3-14.07 (nothing is described as certified or available
until it is)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest
from aadhi_adapter_coindcx import CoinDCXFeed
from aadhi_contracts import models
from aadhi_data.connectors import CapabilityTable
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.synthetic import SyntheticFeed
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-02.01", "V3-14.08", "V3-14.07")]

SYNTHETIC = models.DataSource.SYNTHETIC
INTERNAL = models.DataSource.EXCHANGE_PUBLIC_INTERNAL
RANGE = "&from=2026-12-21T00:00:00Z&to=2026-12-23T00:00:00Z"


class Narrow:
    """A feed that declares less than the synthetic market can do, and counts its calls."""

    def __init__(self, inner: SyntheticFeed, **changes: Any) -> None:
        self._inner = inner
        self.manifest = replace(inner.manifest, **changes)
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        self.calls += 1
        return getattr(self._inner, name)


def never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"the exchange was called: {request.url}")


def app_with(verifier: Any, clock: Any, *, coindcx: bool = False, **narrow: Any) -> dict[str, Any]:
    master = load_seed()
    feed: Any = SyntheticFeed(master, clock=clock)
    if narrow:
        feed = Narrow(feed, **narrow)
    feeds: dict[models.DataSource, Any] = {SYNTHETIC: feed}
    if coindcx:
        feeds[INTERNAL] = CoinDCXFeed(
            [i for i in master.all() if i.venue == "COINDCX"],
            client=httpx.AsyncClient(transport=httpx.MockTransport(never)),
            clock=clock,
        )
    app = create_app(token_verifier=verifier, master=master, clock=clock, feeds=feeds)
    return {"client": TestClient(app), "master": master, "feed": feed}


def connectors(client: TestClient, who: dict[str, str]) -> dict[str, dict[str, Any]]:
    response = client.get("/v1/markets/connectors", headers=who)
    assert response.status_code == 200, response.text
    return {row["venue"]: row for row in response.json()["items"]}


def test_every_connector_is_listed_with_what_it_supports(
    verifier: Any, clock: Any, trader: dict[str, str], tester: dict[str, str]
) -> None:
    world = app_with(verifier, clock, coindcx=True)
    rows = connectors(world["client"], tester)
    assert sorted(rows) == ["BSE", "COINDCX", "NSE", "SIM", "SIM2"]
    sim = rows["SIM"]
    assert (sim["adapter"], sim["status"], sim["simulated"]) == ("synthetic", "AVAILABLE", True)
    assert sim["asset_classes"] == ["CRYPTO_SPOT", "EQUITY", "ETF"]
    assert sim["candle_intervals"] == ["1m", "5m", "15m", "1h", "1d"]
    assert sim["quotes"] is True and sim["streaming"] is True
    other = rows["SIM2"]
    assert (other["adapter"], other["status"], other["simulated"]) == ("synthetic", "AVAILABLE", True)  # fmt: skip
    dcx = rows["COINDCX"]
    assert (dcx["adapter"], dcx["status"], dcx["simulated"]) == (
        "coindcx", "INTERNAL_TESTING", False,
    )  # fmt: skip
    assert dcx["asset_classes"] == ["CRYPTO_SPOT"] and dcx["streaming"] is False
    for venue in ("NSE", "BSE"):
        reference = rows[venue]
        assert (reference["kind"], reference["status"]) == ("REFERENCE", "REFERENCE_ONLY")
        assert reference["quotes"] is False and reference["candle_intervals"] == []
    # A customer is not told about connectors whose data they may not see.
    assert sorted(connectors(world["client"], trader)) == ["BSE", "NSE", "SIM", "SIM2"]
    assert world["client"].get("/v1/markets/connectors").status_code == 401


def test_no_connector_can_place_orders_or_claims_to_be_certified(
    verifier: Any, clock: Any, tester: dict[str, str]
) -> None:
    rows = connectors(app_with(verifier, clock, coindcx=True)["client"], tester)
    for row in rows.values():
        assert row["orders"] is False
        assert row["status"] in {"AVAILABLE", "INTERNAL_TESTING", "REFERENCE_ONLY", "OFF"}
        text = " ".join(str(value) for value in row.values()).lower()
        assert "certified" not in text and "live" not in text and "approved" not in text
    assert sorted(v for v, row in rows.items() if row["status"] == "AVAILABLE") == ["SIM", "SIM2"]


def test_a_connector_that_is_not_switched_on_is_listed_as_off(
    verifier: Any, clock: Any, tester: dict[str, str]
) -> None:
    world = app_with(verifier, clock)
    off = connectors(world["client"], tester)["COINDCX"]
    assert (off["status"], off["quotes"], off["candle_intervals"]) == ("OFF", False, [])
    btc = world["master"].by_symbol("COINDCX", "BTCINR").instrument_id
    (quote,) = (
        world["client"]
        .get(f"/v1/markets/quotes?instrument_ids={btc}", headers=tester)
        .json()["items"]
    )
    assert quote["stale"] is True and quote["last"] is None  # no price, said plainly


def test_an_interval_the_connector_did_not_declare_is_refused_before_the_feed_is_called(
    verifier: Any, clock: Any, trader: dict[str, str]
) -> None:
    world = app_with(verifier, clock, extra={"candle_intervals": "1h,1d,2w"})
    client, feed = world["client"], world["feed"]
    assert connectors(client, trader)["SIM"]["candle_intervals"] == ["1h", "1d"]
    bank = world["master"].by_symbol("SIM", "SIMBANK").instrument_id
    url = f"/v1/markets/candles?instrument_id={bank}&interval="
    for _ in range(2):  # the same refusal every time
        before = feed.calls
        refused = client.get(url + "1m" + RANGE, headers=trader)
        assert refused.status_code == 422, refused.text
        assert refused.json()["code"] == "UNSUPPORTED_OPERATION"
        assert "SIM connector does not serve 1m candles" in refused.json()["detail"]
        assert feed.calls == before
    assert client.get(url + "1d" + RANGE, headers=trader).status_code == 200


def test_an_asset_class_the_connector_did_not_declare_is_refused(
    verifier: Any, clock: Any, trader: dict[str, str]
) -> None:
    world = app_with(
        verifier, clock, asset_classes=frozenset({models.AssetClass.EQUITY, models.AssetClass.ETF})
    )
    client, master, feed = world["client"], world["master"], world["feed"]
    coin = master.by_symbol("SIM", "BTCINR").instrument_id
    bank = master.by_symbol("SIM", "SIMBANK").instrument_id
    before = feed.calls
    for url in (
        f"/v1/markets/quotes?instrument_ids={bank},{coin}",
        f"/v1/markets/candles?instrument_id={coin}&interval=1d{RANGE}",
    ):
        refused = client.get(url, headers=trader)
        assert refused.status_code == 422 and refused.json()["code"] == "UNSUPPORTED_OPERATION"
        assert "does not support CRYPTO_SPOT" in refused.json()["detail"]
    assert feed.calls == before
    assert (
        client.get(f"/v1/markets/quotes?instrument_ids={bank}", headers=trader).status_code == 200
    )
    # The instrument record itself stays readable: only its prices are refused.
    assert client.get(f"/v1/markets/instruments/{coin}", headers=trader).status_code == 200


def test_a_hidden_instrument_stays_hidden_whatever_its_connector_supports(
    verifier: Any, clock: Any, trader: dict[str, str]
) -> None:
    world = app_with(verifier, clock, coindcx=True)
    btc = world["master"].by_symbol("COINDCX", "BTCINR").instrument_id
    hidden = world["client"].get(
        f"/v1/markets/candles?instrument_id={btc}&interval=1m{RANGE}", headers=trader
    )
    assert hidden.status_code == 404  # not a capability answer, which would reveal it exists


def test_a_feed_with_a_dishonest_manifest_cannot_be_installed(clock: Any) -> None:
    master = load_seed()
    feed = SyntheticFeed(master, clock=clock)
    with pytest.raises(ValueError, match="does not declare"):
        CapabilityTable(master, {INTERNAL: feed})
    with pytest.raises(ValueError, match="not a market data connector"):
        CapabilityTable(master, {SYNTHETIC: Narrow(feed, kind="EXECUTION_SIMULATED")})
    with pytest.raises(ValueError, match="order handling"):
        CapabilityTable(
            master, {SYNTHETIC: Narrow(feed, order_types=frozenset({models.OrderType.MARKET}))}
        )
    with pytest.raises(ValueError, match="two connectors"):
        CapabilityTable(master, {SYNTHETIC: feed, INTERNAL: Narrow(feed, data_source=INTERNAL)})
    silent = CapabilityTable(master, {SYNTHETIC: Narrow(feed, extra={})})
    row = silent.row("SIM")
    assert row is not None and row.candle_intervals == []  # nothing declared, nothing served
