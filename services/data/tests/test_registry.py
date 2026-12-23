"""Instruments registered from a user's own records. Evidence for V3-06.04 (canonical
instruments and venue mappings) and V3-13.02 (entitled search), acceptance group AT-01:
one tenant's registered instruments are never visible to another."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from aadhi_data.main import create_app
from aadhi_data.registry import (
    MIGRATIONS,
    MemoryRegistry,
    PostgresRegistry,
    check_item,
    is_valid_isin,
)
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-06.04", "V3-13.02"), pytest.mark.at("AT-01")]

KEY = {"Idempotency-Key": "register-test-key-0001"}
DVR = {"venue": "NSE", "symbol": "TATAMTRDVR", "isin": "IN9155A01020"}  # not in the seed
RELIANCE = {"venue": "NSE", "symbol": "RELIANCE", "isin": "INE002A01018"}  # in the seed


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    created = testing.postgres().create_database()
    asyncio.run(migrate(created.service_dsn("data"), service="data", directory=MIGRATIONS))
    return created


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest, verifier: Any) -> Iterator[dict[str, Any]]:
    if request.param == "postgres":
        created = request.getfixturevalue("database")
        with psycopg.connect(created.admin_dsn, autocommit=True) as conn:
            conn.execute("TRUNCATE data.provisional_instruments")
        registry: Any = PostgresRegistry(
            Database(created.service_dsn("data"), service="data"), limit=3
        )
    else:
        registry = MemoryRegistry(limit=3)
    with TestClient(create_app(token_verifier=verifier, registry=registry)) as client:
        yield {"client": client, "kind": request.param}


def register(
    world: dict[str, Any], who: dict[str, str], *items: dict[str, str]
) -> list[dict[str, Any]]:
    response = world["client"].post(
        "/v1/markets/instruments", json={"items": list(items)}, headers=who | KEY
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]  # type: ignore[no-any-return]


def test_isin_check_digit() -> None:
    for real in ("INE002A01018", "INE467B01029", "INF204KB14I2", "IN9155A01020"):
        assert is_valid_isin(real)
    for wrong in (
        "INE002A01019",
        "INE002A0101",
        "ine002a01018",
        "US0378331005",
        "INE002A0101X",
        "",
    ):
        assert not is_valid_isin(wrong)
    assert check_item("NSE", "RELIANCE", "INE002A01018") is None
    assert check_item("NYSE", "AAPL", "INE002A01018") == "UNSUPPORTED_VENUE"
    assert check_item("NSE", "RELIANCE", "INE002A01019") == "INVALID_ISIN"
    assert check_item("NSE", "<script>", "INE002A01018") == "INVALID_SYMBOL"


def test_a_listed_security_is_returned_from_the_master_and_an_unlisted_one_is_registered(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    listed, created, typo, abroad = register(
        world, trader, RELIANCE, {**DVR, "symbol": " tatamtrdvr "},
        {"venue": "NSE", "symbol": "TYPO", "isin": "INE002A01019"},
        {"venue": "NASDAQ", "symbol": "AAPL", "isin": "INE002A01018"},
    )  # fmt: skip
    assert listed["instrument"]["name"] == "Reliance Industries Ltd" and listed["refused"] is None
    assert not listed["instrument"].get("provisional")
    made = created["instrument"]
    assert made["provisional"] is True and made["data_source"] == "USER_HISTORY"
    assert (made["venue"], made["symbol"], made["isin"]) == ("NSE", "TATAMTRDVR", "IN9155A01020")
    assert (made["asset_class"], made["calendar"], made["quote_currency"]) == (
        "EQUITY",
        "XNSE",
        "INR",
    )
    assert (typo["instrument"], typo["refused"]) == (None, "INVALID_ISIN")
    assert (abroad["instrument"], abroad["refused"]) == (None, "UNSUPPORTED_VENUE")

    # Registering again, even under another symbol, returns the same instrument.
    (again,) = register(world, trader, {**DVR, "symbol": "TATAMTRDVR-BE"})
    assert again["instrument"]["instrument_id"] == made["instrument_id"]
    (fund,) = register(
        world, trader, {"venue": "BSE", "symbol": "NIFTYBEES2", "isin": "INF204KB14I2"}
    )
    assert fund["instrument"]["name"]  # the seeded ETF on BSE, found by its ISIN


def test_a_registered_instrument_is_usable_by_its_tenant_and_has_no_price(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    (created,) = register(world, trader, DVR)
    iid = created["instrument"]["instrument_id"]
    client = world["client"]
    assert (
        client.get(f"/v1/markets/instruments/{iid}", headers=trader).json() == created["instrument"]
    )
    found = client.get("/v1/markets/instruments?q=TATAM&venue=NSE", headers=trader).json()["items"]
    assert [i["instrument_id"] for i in found] == [iid]
    by_isin = client.get("/v1/markets/instruments?q=IN9155A01020", headers=trader).json()["items"]
    assert [i["instrument_id"] for i in by_isin] == [iid]
    (quote,) = client.get(f"/v1/markets/quotes?instrument_ids={iid}", headers=trader).json()[
        "items"
    ]
    assert (
        quote["stale"] is True and quote["last"] is None and quote["data_source"] == "USER_HISTORY"
    )


def test_another_tenant_cannot_see_it_and_gets_its_own(
    world: dict[str, Any], trader: dict[str, str], stranger: dict[str, str]
) -> None:
    (mine,) = register(world, trader, DVR)
    iid = mine["instrument"]["instrument_id"]
    client = world["client"]
    assert client.get(f"/v1/markets/instruments/{iid}", headers=stranger).status_code == 404
    assert (
        client.get(f"/v1/markets/quotes?instrument_ids={iid}", headers=stranger).status_code == 404
    )
    assert client.get("/v1/markets/instruments?q=TATAM", headers=stranger).json()["items"] == []
    (theirs,) = register(world, stranger, DVR)
    assert theirs["instrument"]["instrument_id"] != iid
    assert client.get(f"/v1/markets/instruments/{iid}", headers=trader).status_code == 200


def test_the_number_a_tenant_may_register_is_capped(
    world: dict[str, Any], trader: dict[str, str], stranger: dict[str, str]
) -> None:
    isins = ["IN9155A01020", "INE758T01015", "INE192R01011", "INE296A01032"]
    assert all(is_valid_isin(i) for i in isins)
    items = [{"venue": "NSE", "symbol": f"S{n}", "isin": isin} for n, isin in enumerate(isins)]
    outcomes = register(world, trader, *items)
    assert [o["refused"] for o in outcomes] == [None, None, None, "LIMIT_REACHED"]
    assert register(world, trader, items[0])[0]["refused"] is None  # existing ones still resolve
    assert register(world, stranger, items[3])[0]["refused"] is None  # the cap is per tenant


def test_request_rules(world: dict[str, Any], trader: dict[str, str]) -> None:
    client = world["client"]
    url = "/v1/markets/instruments"
    assert client.post(url, json={"items": [DVR]}, headers=KEY).status_code == 401
    assert client.post(url, json={"items": [DVR]}, headers=trader).status_code == 400  # no key
    assert client.post(url, json={"items": []}, headers=trader | KEY).status_code == 422
    assert client.post(url, json={"items": [DVR] * 501}, headers=trader | KEY).status_code == 422
    forged = {"items": [{**DVR, "tenant_id": "ten_someoneelse"}]}
    assert client.post(url, json=forged, headers=trader | KEY).status_code == 422


def test_the_database_itself_keeps_tenants_apart(
    world: dict[str, Any],
    trader: dict[str, str],
    tenants: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    if world["kind"] != "postgres":
        return  # the in-memory registry keeps tenants in separate objects
    register(world, trader, DVR)
    url = request.getfixturevalue("database").service_dsn("data")
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM provisional_instruments").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenants[1],))
        assert conn.execute("SELECT count(*) FROM provisional_instruments").fetchone() == (0,)
        assert conn.execute("DELETE FROM provisional_instruments").rowcount == 0
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenants[0],))
        assert conn.execute("SELECT count(*) FROM provisional_instruments").fetchone() == (1,)
        conn.rollback()


def test_production_without_a_database_refuses_registration_but_still_serves_prices(
    monkeypatch: pytest.MonkeyPatch, verifier: Any, trader: dict[str, str]
) -> None:
    monkeypatch.setenv("AADHI_ENV", "production")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    client = TestClient(create_app(token_verifier=verifier))
    refused = client.post("/v1/markets/instruments", json={"items": [DVR]}, headers=trader | KEY)
    assert refused.status_code == 503 and refused.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert client.get("/v1/markets/instruments?venue=SIM", headers=trader).status_code == 200
