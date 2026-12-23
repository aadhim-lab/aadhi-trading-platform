"""Watchlists and price alerts, in memory and on PostgreSQL. Evidence for V3-04.02 and
V3-01.01 (watchlists and alerts), V3-07.02 (an alert never acts on stale data) and
acceptance group AT-01 (one person's lists and alerts are nobody else's)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.personal_store import MemoryPersonalStore, PostgresPersonalStore
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import Fault, FaultyFeed
from aadhi_sdk.db import Database
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import is_valid_id, new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-04.02", "V3-01.01", "V3-07.02"), pytest.mark.at("AT-01")]

WATCHLISTS = "/v1/markets/watchlists"
ALERTS = "/v1/markets/price-alerts"
LAST = "1361.20"  # SIMBANK at the moment the test clock starts


def key() -> dict[str, str]:
    return {"Idempotency-Key": "k-" + new_id("event")}


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest, verifier: Any, clock: Any) -> Iterator[dict[str, Any]]:
    master = load_seed()
    feed = FaultyFeed(SyntheticFeed(master, clock=clock))
    created = None
    if request.param == "postgres":
        created = request.getfixturevalue("database")
        with psycopg.connect(created.admin_dsn, autocommit=True) as conn:
            conn.execute("TRUNCATE data.watchlists, data.price_alerts, data.outbox")
        store: Any = PostgresPersonalStore(
            Database(created.service_dsn("data"), service="data"),
            max_watchlists=3,
            max_active_alerts=3,
        )
    else:
        store = MemoryPersonalStore(max_watchlists=3, max_active_alerts=3)
    app = create_app(
        token_verifier=verifier,
        master=master,
        clock=clock,
        feeds={models.DataSource.SYNTHETIC: feed},
        personal_store=store,
    )

    def ids(symbol: str, venue: str = "SIM") -> str:
        found = master.by_symbol(venue, symbol)
        assert found is not None
        return found.instrument_id

    with TestClient(app) as client:

        def check() -> tuple[int, int]:
            assert client.portal is not None
            return client.portal.call(app.state.alert_evaluator.run_once)  # type: ignore[no-any-return]

        def events() -> list[dict[str, Any]]:
            if created is None:
                return [e.to_wire() for e in store.outbox]
            with psycopg.connect(created.admin_dsn) as conn:
                rows = conn.execute("SELECT envelope FROM data.outbox ORDER BY position").fetchall()
            return [row[0] for row in rows]

        yield {
            "client": client, "kind": request.param, "id": ids, "check": check,
            "events": events, "feed": feed, "clock": clock, "database": created,
            "evaluator": app.state.alert_evaluator,
        }  # fmt: skip
        if created is not None:
            client.portal.call(store.database.close)  # type: ignore[union-attr]


# -- watchlists --------------------------------------------------------------------------


def test_a_watchlist_is_created_read_reordered_and_deleted(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client, bank, coin, etf = world["client"], world["id"]("SIMBANK"), world["id"]("BTCINR"), world["id"]("SIMINDEXETF")  # fmt: skip
    once = key()
    made = client.post(
        WATCHLISTS,
        json={"name": "  Morning  ", "instrument_ids": [bank, coin]},
        headers=trader | once,
    )
    assert made.status_code == 201, made.text
    first = made.json()
    assert is_valid_id(first["watchlist_id"], "watchlist")
    assert (first["name"], first["instrument_ids"], first["version"]) == (
        "Morning",
        [bank, coin],
        1,
    )
    assert made.headers["ETag"] == '"1"'
    # The same request again creates nothing new.
    again = client.post(
        WATCHLISTS,
        json={"name": "  Morning  ", "instrument_ids": [bank, coin]},
        headers=trader | once,
    )
    assert again.status_code == 201 and again.json() == first
    empty = client.post(WATCHLISTS, json={"name": "Later"}, headers=trader | key()).json()
    assert empty["instrument_ids"] == []
    listed = client.get(WATCHLISTS, headers=trader).json()["items"]
    assert [w["name"] for w in listed] == ["Morning", "Later"]

    url = f"{WATCHLISTS}/{first['watchlist_id']}"
    body = {"name": "Evening", "instrument_ids": [etf, coin, bank]}
    changed = client.put(url, json=body, headers=trader | key() | {"If-Match": '"1"'})
    assert changed.status_code == 200, changed.text
    assert changed.json()["instrument_ids"] == [etf, coin, bank]  # the order given is kept
    assert (changed.json()["name"], changed.json()["version"]) == ("Evening", 2)
    assert (
        changed.headers["ETag"] == '"2"'
        and client.get(url, headers=trader).headers["ETag"] == '"2"'
    )
    # A change against the old version is refused, and so is one that names no version.
    stale = client.put(url, json=body, headers=trader | key() | {"If-Match": '"1"'})
    assert stale.status_code == 412
    assert client.put(url, json=body, headers=trader | key() | {"If-Match": "x"}).status_code == 412
    assert client.put(url, json=body, headers=trader | key()).status_code in (400, 422)
    assert client.get(url, headers=trader).json()["version"] == 2

    assert client.delete(url, headers=trader | key()).status_code == 204
    assert client.get(url, headers=trader).status_code == 404
    assert client.delete(url, headers=trader | key()).status_code == 404


def test_what_a_watchlist_may_hold(
    world: dict[str, Any], trader: dict[str, str], tester: dict[str, str]
) -> None:
    client, bank = world["client"], world["id"]("SIMBANK")
    hidden = world["id"]("BTCINR", "COINDCX")

    def refused(body: dict[str, Any], who: dict[str, str] = trader) -> str:
        response = client.post(WATCHLISTS, json=body, headers=who | key())
        assert response.status_code == 422, response.text
        return json.dumps(response.json())

    refused({"name": "   "})
    refused({"name": "x" * 61})
    refused({"name": "tidy\u202ename"})
    refused({"name": "a", "instrument_ids": [bank, bank]})
    refused({"name": "a", "instrument_ids": ["not-an-id"]})
    refused({"name": "a", "tenant_id": "ten_other"})
    refused({"name": "a", "user_id": "usr_other"})
    unknown = refused({"name": "a", "instrument_ids": [new_id("instrument")]})
    concealed = refused({"name": "a", "instrument_ids": [hidden]})
    assert "was not found" in unknown and "was not found" in concealed  # the same answer
    assert client.get(WATCHLISTS, headers=trader).json()["items"] == []
    assert client.post(WATCHLISTS, json={"name": "a"}, headers=key()).status_code == 401
    assert client.post(WATCHLISTS, json={"name": "a"}, headers=trader).status_code == 400  # no key
    # A reference record without a price may be watched: it is the user's own history.
    reliance = world["id"]("RELIANCE", "NSE")
    assert client.post(
        WATCHLISTS, json={"name": "a", "instrument_ids": [reliance]}, headers=trader | key()
    ).status_code == 201  # fmt: skip


def test_the_number_of_watchlists_is_capped_per_person(
    world: dict[str, Any], trader: dict[str, str], colleague: dict[str, str]
) -> None:
    client = world["client"]
    codes = [
        client.post(WATCHLISTS, json={"name": f"list {n}"}, headers=trader | key()).status_code
        for n in range(4)
    ]
    assert codes == [201, 201, 201, 409]
    assert (
        client.post(WATCHLISTS, json={"name": "mine"}, headers=colleague | key()).status_code == 201
    )


def test_a_watchlist_is_its_owners_alone(
    world: dict[str, Any],
    trader: dict[str, str],
    colleague: dict[str, str],
    stranger: dict[str, str],
) -> None:
    client = world["client"]
    mine = client.post(WATCHLISTS, json={"name": "private"}, headers=trader | key()).json()
    url = f"{WATCHLISTS}/{mine['watchlist_id']}"
    for other in (colleague, stranger):  # the same tenant, and another tenant
        assert client.get(WATCHLISTS, headers=other).json()["items"] == []
        assert client.get(url, headers=other).status_code == 404
        taken = client.put(url, json={"name": "taken"}, headers=other | key() | {"If-Match": '"1"'})
        assert taken.status_code == 404
        assert client.delete(url, headers=other | key()).status_code == 404
    assert client.get(url, headers=trader).json() == mine


# -- price alerts ------------------------------------------------------------------------


def alert(world: dict[str, Any], who: dict[str, str], **body: Any) -> dict[str, Any]:
    body.setdefault("instrument_id", world["id"]("SIMBANK"))
    response = world["client"].post(ALERTS, json=body, headers=who | key())
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def read(world: dict[str, Any], who: dict[str, str], made: dict[str, Any]) -> dict[str, Any]:
    response = world["client"].get(f"{ALERTS}/{made['price_alert_id']}", headers=who)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def test_an_alert_fires_once_on_a_fresh_price_and_tells_its_owner(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client, clock = world["client"], world["clock"]
    (quote,) = client.get(
        f"/v1/markets/quotes?instrument_ids={world['id']('SIMBANK')}", headers=trader
    ).json()["items"]
    assert quote["last"] == LAST
    above = alert(world, trader, condition="ABOVE", price="1361.20", note=" breakout ")
    below = alert(world, trader, condition="BELOW", price="1361.15")
    assert is_valid_id(above["price_alert_id"], "price_alert")
    assert (above["status"], above["symbol"], above["venue"], above["currency"]) == (
        "ACTIVE", "SIMBANK", "SIM", "INR",
    )  # fmt: skip
    assert (above["note"], above["simulated"], above["data_source"]) == (
        "breakout",
        True,
        "SYNTHETIC",
    )
    assert above.get("triggered_at") is None and above.get("triggered_price") is None
    assert world["events"]() == []

    assert world["check"]() == (1, 0)  # at the level counts as reached; the other waits
    fired = read(world, trader, above)
    assert (fired["status"], fired["triggered_price"]) == ("TRIGGERED", LAST)
    assert fired["triggered_at"] == clock().isoformat().replace("+00:00", "Z")
    assert read(world, trader, below)["status"] == "ACTIVE"

    (event,) = world["events"]()
    envelope, payload = parse_event(event)
    assert envelope.event_type == "market.alert.triggered/v1" and envelope.producer == "data"
    assert (envelope.partition_key, envelope.sequence) == (above["price_alert_id"], 0)
    assert envelope.simulated is True and envelope.tenant_id is not None
    assert payload.to_wire() == fired  # the owner, the level, the price seen and its source

    # It has fired. Checking again, however often, tells nobody anything new.
    assert world["check"]() == (0, 0) and world["check"]() == (0, 0)
    assert len(world["events"]()) == 1


def test_an_alert_is_never_fired_by_a_stale_price_or_a_closed_market(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    clock, feed = world["clock"], world["feed"]
    made = alert(world, trader, condition="ABOVE", price="1000.00")  # far below the market
    feed.then(Fault.DOWN)
    assert world["check"]() == (0, 0)  # the feed gave nothing: no price, no alert
    world["client"].get(
        f"/v1/markets/quotes?instrument_ids={world['id']('SIMBANK')}", headers=trader
    )
    feed.then(Fault.DOWN)  # and the feed fails again
    clock.advance(seconds=90)  # the last good quote is now stale
    assert world["check"]() == (0, 0)
    assert read(world, trader, made)["status"] == "ACTIVE"
    clock.advance(hours=10)  # 16:02 UTC: the feed is back, the simulated exchange is closed
    assert world["check"]() == (0, 0)
    assert read(world, trader, made)["status"] == "ACTIVE" and world["events"]() == []
    clock.advance(hours=14)  # the next session
    assert world["check"]() == (1, 0)


def test_a_fired_alert_waits_until_it_is_re_armed(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client = world["client"]
    made = alert(world, trader, condition="ABOVE", price="1000.00")
    url = f"{ALERTS}/{made['price_alert_id']}/rearm"
    same = client.post(url, headers=trader | key())
    assert same.status_code == 200 and same.json() == made  # active already: nothing changes
    assert world["check"]() == (1, 0)
    rearmed = client.post(url, headers=trader | key())
    assert rearmed.status_code == 200, rearmed.text
    again = rearmed.json()
    assert again["status"] == "ACTIVE"
    assert again.get("triggered_at") is None and again.get("triggered_price") is None
    assert world["check"]() == (1, 0)
    first, second = world["events"]()
    assert (first["sequence"], second["sequence"]) == (0, 1)
    assert first["partition_key"] == second["partition_key"] == made["price_alert_id"]
    assert first["event_id"] != second["event_id"]


def test_an_alert_expires_without_firing(world: dict[str, Any], trader: dict[str, str]) -> None:
    client, clock = world["client"], world["clock"]
    soon = (clock() + timedelta(hours=1)).isoformat()
    made = alert(world, trader, condition="BELOW", price="1000.00", expires_at=soon)
    reachable = alert(world, trader, condition="ABOVE", price="1000.00", expires_at=soon)
    clock.advance(hours=2)
    assert world["check"]() == (0, 2)  # expiry is looked at first, even when the level is met
    assert read(world, trader, made)["status"] == "EXPIRED"
    assert read(world, trader, reachable)["status"] == "EXPIRED"
    kinds = {e["event_type"] for e in world["events"]()}
    assert kinds == {"market.alert.expired/v1"}
    later = (clock() + timedelta(days=2)).isoformat()
    url = f"{ALERTS}/{made['price_alert_id']}/rearm"
    rearmed = client.post(url, json={"expires_at": later}, headers=trader | key()).json()
    assert rearmed["status"] == "ACTIVE" and rearmed["expires_at"] is not None
    past = (clock() - timedelta(minutes=1)).isoformat()
    assert client.post(url, json={"expires_at": past}, headers=trader | key()).status_code == 422


def test_what_an_alert_may_be_set_on(
    world: dict[str, Any], trader: dict[str, str], tester: dict[str, str]
) -> None:
    client, clock = world["client"], world["clock"]
    bank = world["id"]("SIMBANK")

    def refused(expected: int, who: dict[str, str] = trader, **body: Any) -> dict[str, Any]:
        body = {"instrument_id": bank, "condition": "ABOVE", "price": "1400.00"} | body
        response = client.post(ALERTS, json=body, headers=who | key())
        assert response.status_code == expected, response.text
        return response.json()  # type: ignore[no-any-return]

    for price in ("0", "-5", "1400.01", "abc", "1e3", "NaN", 1400.5):  # tick is 0.05
        refused(422, price=price)
    refused(422, condition="CROSSES")
    refused(422, note="x" * 141)
    refused(422, note="line\u0000break")
    refused(422, expires_at=(clock() - timedelta(seconds=1)).isoformat())
    refused(422, expires_at=(clock() + timedelta(days=400)).isoformat())
    refused(422, tenant_id="ten_other")
    refused(422, user_id="usr_other")
    refused(422, quantity="1", side="BUY")  # an alert carries nothing an order would need
    # No price source: the alert could never fire, so it is refused, not silently kept.
    nowhere = refused(422, instrument_id=world["id"]("RELIANCE", "NSE"))
    assert nowhere["code"] == "UNSUPPORTED_OPERATION"
    off = refused(422, who=tester, instrument_id=world["id"]("BTCINR", "COINDCX"))
    assert off["code"] == "UNSUPPORTED_OPERATION"
    # Hidden and missing instruments are the same to someone who may not see them.
    assert (
        refused(404, instrument_id=world["id"]("BTCINR", "COINDCX"))["title"]
        == (refused(404, instrument_id=new_id("instrument"))["title"])
    )
    assert client.get(ALERTS, headers=trader).json()["items"] == []
    assert client.post(ALERTS, json={}, headers=key()).status_code == 401


def test_alerts_are_listed_newest_first_filtered_paged_and_deleted(
    world: dict[str, Any], trader: dict[str, str], colleague: dict[str, str]
) -> None:
    client, clock = world["client"], world["clock"]
    made = []
    for price in ("1000.00", "2000.00", "3000.00"):
        made.append(alert(world, trader, condition="ABOVE", price=price))
        clock.advance(seconds=1)
    over = client.post(
        ALERTS,
        json={"instrument_id": world["id"]("SIMBANK"), "condition": "ABOVE", "price": "4000.00"},
        headers=trader | key(),
    )
    assert over.status_code == 409  # three active alerts is this test's limit
    alert(world, colleague, condition="ABOVE", price="4000.00")  # the limit is per person
    assert world["check"]() == (1, 0)
    listed = client.get(ALERTS, headers=trader).json()
    assert [a["price"] for a in listed["items"]] == ["3000.00", "2000.00", "1000.00"]
    assert listed.get("next_cursor") is None
    active = client.get(f"{ALERTS}?status=ACTIVE", headers=trader).json()["items"]
    assert [a["price"] for a in active] == ["3000.00", "2000.00"]
    done = client.get(f"{ALERTS}?status=TRIGGERED", headers=trader).json()["items"]
    assert [a["price"] for a in done] == ["1000.00"]
    page = client.get(f"{ALERTS}?limit=2", headers=trader).json()
    assert [a["price"] for a in page["items"]] == ["3000.00", "2000.00"]
    rest = client.get(f"{ALERTS}?limit=2&cursor={page['next_cursor']}", headers=trader).json()
    assert [a["price"] for a in rest["items"]] == ["1000.00"] and rest.get("next_cursor") is None
    assert client.get(f"{ALERTS}?cursor=garbage", headers=trader).status_code == 422
    # A fired alert no longer counts against the limit.
    alert(world, trader, condition="ABOVE", price="5000.00")
    url = f"{ALERTS}/{made[1]['price_alert_id']}"
    assert client.delete(url, headers=trader | key()).status_code == 204
    assert client.get(url, headers=trader).status_code == 404
    assert world["check"]() == (0, 0)  # a deleted alert is gone for the checker too


def test_an_alert_is_its_owners_alone(
    world: dict[str, Any],
    trader: dict[str, str],
    colleague: dict[str, str],
    stranger: dict[str, str],
) -> None:
    client = world["client"]
    mine = alert(world, trader, condition="ABOVE", price="1000.00")
    url = f"{ALERTS}/{mine['price_alert_id']}"
    for other in (colleague, stranger):
        assert client.get(ALERTS, headers=other).json()["items"] == []
        assert client.get(url, headers=other).status_code == 404
        assert client.post(url + "/rearm", headers=other | key()).status_code == 404
        assert client.delete(url, headers=other | key()).status_code == 404
    assert world["check"]() == (1, 0)
    (event,) = world["events"]()
    assert event["payload"]["user_id"] == mine["user_id"]
    for other in (colleague, stranger):  # firing shows it to nobody else either
        assert client.get(url, headers=other).status_code == 404


def test_two_checkers_at_once_fire_an_alert_once(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    for price in ("1000.00", "1100.00", "1200.00"):
        alert(world, trader, condition="ABOVE", price=price)
    evaluator = world["evaluator"]

    async def together() -> list[tuple[int, int]]:
        return list(await asyncio.gather(*(evaluator.run_once() for _ in range(4))))

    results = world["client"].portal.call(together)
    assert sum(fired for fired, _ in results) == 3
    events = world["events"]()
    assert len(events) == 3 and len({e["partition_key"] for e in events}) == 3


def test_the_database_itself_keeps_alerts_and_watchlists_apart(
    world: dict[str, Any], trader: dict[str, str], tenants: tuple[str, str]
) -> None:
    if world["kind"] != "postgres":
        return  # the in-memory store has no second line of defence to test
    world["client"].post(WATCHLISTS, json={"name": "mine"}, headers=trader | key())
    waiting = alert(world, trader, condition="ABOVE", price="5000.00")
    alert(world, trader, condition="ABOVE", price="1000.00")
    assert world["check"]() == (1, 0)
    tables = ("watchlists", "price_alerts", "outbox")
    with psycopg.connect(world["database"].service_dsn("data")) as conn:
        for table in tables:  # no tenant set: nothing
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenants[1],))
        for table in tables:  # another tenant: nothing, and nothing to delete
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            assert conn.execute(f"DELETE FROM {table}").rowcount == 0
        conn.rollback()
        # The checker's pass: active alerts of every tenant, read-only, and nothing else.
        conn.execute("SELECT set_config('app.alert_evaluator', 'on', true)")
        seen = conn.execute(
            "SELECT alert_id_text FROM (SELECT alert->>'price_alert_id' AS alert_id_text FROM price_alerts) t"
        ).fetchall()
        assert seen == [(waiting["price_alert_id"],)]
        assert conn.execute("UPDATE price_alerts SET status = 'EXPIRED'").rowcount == 0
        assert conn.execute("DELETE FROM price_alerts").rowcount == 0
        assert conn.execute("SELECT count(*) FROM watchlists").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM outbox").fetchone() == (0,)
        conn.rollback()
        # A published event can be marked once by the relay and never rewritten.
        conn.execute("SELECT set_config('app.outbox_relay', 'on', true)")
        assert conn.execute("UPDATE outbox SET published_at = now()").rowcount == 1
        with pytest.raises(psycopg.Error):
            conn.execute("UPDATE outbox SET envelope = '{}'")
        conn.rollback()


def test_production_without_a_database_refuses_and_keeps_nothing_in_memory(
    monkeypatch: pytest.MonkeyPatch, verifier: Any, trader: dict[str, str]
) -> None:
    monkeypatch.setenv("AADHI_ENV", "production")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    client = TestClient(create_app(token_verifier=verifier))
    for response in (
        client.get(WATCHLISTS, headers=trader),
        client.post(WATCHLISTS, json={"name": "a"}, headers=trader | key()),
        client.get(ALERTS, headers=trader),
    ):
        assert response.status_code == 503 and response.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert client.get("/v1/markets/instruments?venue=SIM", headers=trader).status_code == 200
