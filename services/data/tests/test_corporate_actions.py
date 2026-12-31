"""Corporate actions, in memory and on PostgreSQL. Evidence for V3-02.02 (corporate actions
and dividends for equities) and acceptance group AT-01 (what one workspace recorded is not
another's)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from fractions import Fraction
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_data.corporate_actions import (
    SCHEDULE,
    MemoryActionStore,
    PostgresActionStore,
    factor,
    load_schedule,
)
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_sdk.db import Database
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import is_valid_id, new_id
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-02.02"), pytest.mark.at("AT-01")]

URL = "/v1/markets/corporate-actions"
Type = models.CorporateActionType


def key() -> dict[str, str]:
    return {"Idempotency-Key": "k-" + new_id("event")}


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest, verifier: Any, clock: Any) -> Iterator[dict[str, Any]]:
    master = load_seed()
    created = None
    if request.param == "postgres":
        created = request.getfixturevalue("database")
        with psycopg.connect(created.admin_dsn, autocommit=True) as conn:
            conn.execute("TRUNCATE data.corporate_actions, data.event_sequences, data.outbox")
        database = Database(created.service_dsn("data"), service="data")
        store: Any = PostgresActionStore(database, limit=4)
    else:
        store = MemoryActionStore(limit=4)
    app = create_app(token_verifier=verifier, master=master, clock=clock, action_store=store)

    def ids(symbol: str, venue: str = "NSE") -> str:
        found = master.by_symbol(venue, symbol)
        assert found is not None
        return found.instrument_id

    def events() -> list[dict[str, Any]]:
        if created is None:
            return [e.to_wire() for e in store.outbox]
        with psycopg.connect(created.admin_dsn) as conn:
            rows = conn.execute("SELECT envelope FROM data.outbox ORDER BY position").fetchall()
        return [row[0] for row in rows]

    with TestClient(app) as client:
        yield {
            "client": client, "kind": request.param, "id": ids, "events": events,
            "database": created,
        }  # fmt: skip
        if created is not None:
            assert client.portal is not None
            client.portal.call(database.close)


def record(world: dict[str, Any], who: dict[str, str], **body: Any) -> dict[str, Any]:
    body.setdefault("instrument_id", world["id"]("RELIANCE"))
    response = world["client"].post(URL, json=body, headers=who | key())
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def listed(
    world: dict[str, Any], who: dict[str, str], symbol: str = "RELIANCE", more: str = ""
) -> list[dict[str, Any]]:
    venue = "SIM" if symbol.startswith("SIM") else "NSE"
    response = world["client"].get(
        f"{URL}?instrument_id={world['id'](symbol, venue)}{more}", headers=who
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]  # type: ignore[no-any-return]


@given(new=st.integers(min_value=1, max_value=10000), old=st.integers(min_value=1, max_value=10000))
def test_the_factor_is_exact_and_in_lowest_terms(new: int, old: int) -> None:
    split = Fraction(*factor(Type.SPLIT, new, old))
    bonus = Fraction(*factor(Type.BONUS, new, old))
    assert split == Fraction(new, old) and bonus == Fraction(old + new, old)
    assert factor(Type.SPLIT, new, old) == (split.numerator, split.denominator)
    assert factor(Type.BONUS, new, old) == (bonus.numerator, bonus.denominator)
    assert bonus > 1  # a bonus issue never takes shares away
    # A split and the reverse split undo each other exactly.
    assert split * Fraction(*factor(Type.SPLIT, old, new)) == 1
    assert factor(Type.DIVIDEND, None, None) == (1, 1)


def test_a_ratio_is_required_for_a_split_or_bonus() -> None:
    for bad in ((None, 1), (1, None), (0, 1), (1, 0), (-2, 1)):
        with pytest.raises(ValueError, match="needs both ratios"):
            factor(Type.SPLIT, *bad)


def test_the_simulated_market_publishes_its_dividends(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    schedule = load_schedule()
    kinds = sorted(sorted(a.type.value for a in actions) for actions in schedule.values())
    # Eight shares with a dividend a year, two of them on both simulated exchanges, and one with a split and a bonus issue.
    assert kinds == [["BONUS", "SPLIT"]] + [["DIVIDEND"] * 6] * 10
    items = listed(world, trader, "SIMBANK")
    assert [a["ex_date"] for a in items] == [
        "2022-07-15", "2023-07-17", "2024-07-15", "2025-07-15", "2026-07-15", "2027-07-15",
    ]  # fmt: skip
    first = items[0]
    assert (first["type"], first["cash_per_share"], first["currency"]) == (
        "DIVIDEND",
        "15.00",
        "INR",
    )
    assert (first["origin"], first["simulated"], first["data_source"]) == (
        "SCHEDULED",
        True,
        "SYNTHETIC",
    )
    assert (first["factor_numerator"], first["factor_denominator"]) == (1, 1)
    ranged = listed(world, trader, "SIMBANK", "&from=2023-01-01&to=2024-12-31")
    assert [a["ex_date"] for a in ranged] == ["2023-07-17", "2024-07-15"]
    client = world["client"]
    bank = world["id"]("SIMBANK", "SIM")
    backwards = client.get(
        f"{URL}?instrument_id={bank}&from=2024-01-01&to=2023-01-01", headers=trader
    )
    assert backwards.status_code == 422
    assert (
        client.get(f"{URL}?instrument_id={bank}&from=yesterday", headers=trader).status_code == 422
    )
    assert client.get(f"{URL}?instrument_id={bank}").status_code == 401
    assert client.get(URL, headers=trader).status_code == 422
    # Nobody can add to the simulated market's schedule.
    refused = client.post(
        URL,
        json={
            "instrument_id": bank,
            "type": "DIVIDEND",
            "ex_date": "2026-01-05",
            "cash_per_share": "1",
        },
        headers=trader | key(),
    )
    assert refused.status_code == 422 and refused.json()["code"] == "UNSUPPORTED_OPERATION"


def test_a_person_records_what_their_statement_says(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    client = world["client"]
    once = key()
    body = {
        "instrument_id": world["id"]("RELIANCE"), "type": "BONUS", "ex_date": "2024-10-28",
        "ratio_new": 1, "ratio_old": 1, "note": " 1:1 bonus ",
    }  # fmt: skip
    made = client.post(URL, json=body, headers=trader | once)
    assert made.status_code == 201, made.text
    bonus = made.json()
    assert is_valid_id(bonus["corporate_action_id"], "corporate_action")
    assert (bonus["factor_numerator"], bonus["factor_denominator"]) == (2, 1)  # 100 become 200
    assert (bonus["origin"], bonus["simulated"], bonus["data_source"]) == (
        "USER_RECORDED", False, "USER_HISTORY",
    )  # fmt: skip
    assert (bonus["note"], bonus["currency"]) == ("1:1 bonus", "INR")
    assert client.post(URL, json=body, headers=trader | once).json() == bonus  # the same request
    # Entered a second time with the same figures, it is the same record and no new event.
    again = client.post(URL, json=body | {"note": "from my statement"}, headers=trader | key())
    assert again.status_code == 201 and again.json() == bonus
    assert len(world["events"]()) == 1
    # With other figures for the same date it contradicts the record, and is refused.
    other = client.post(URL, json=body | {"ratio_new": 2}, headers=trader | key())
    assert other.status_code == 409

    split = record(world, trader, type="SPLIT", ex_date="2017-09-07", ratio_new=10, ratio_old=4)
    assert (split["factor_numerator"], split["factor_denominator"]) == (5, 2)
    dividend = record(world, trader, type="DIVIDEND", ex_date="2025-08-14", cash_per_share="5.50")
    assert dividend["cash_per_share"] == "5.50" and dividend.get("ratio_new") is None
    assert [a["type"] for a in listed(world, trader)] == ["SPLIT", "BONUS", "DIVIDEND"]  # by date
    assert listed(world, trader, "TCS") == []

    first, *_ = world["events"]()
    envelope, payload = parse_event(first)
    assert envelope.event_type == "market.corporate_action.recorded/v1"
    assert (envelope.partition_key, envelope.sequence) == (bonus["instrument_id"], 0)
    assert envelope.simulated is False and payload.to_wire() == bonus
    assert [e["sequence"] for e in world["events"]()] == [0, 1, 2]

    # The fifth is one too many for this test's limit of four per workspace.
    record(world, trader, type="DIVIDEND", ex_date="2024-08-19", cash_per_share="10")
    over = client.post(
        URL,
        json={
            "instrument_id": world["id"]("TCS"),
            "type": "DIVIDEND",
            "ex_date": "2024-01-19",
            "cash_per_share": "9",
        },
        headers=trader | key(),
    )
    assert over.status_code == 409


def test_what_may_be_recorded(world: dict[str, Any], trader: dict[str, str]) -> None:
    client = world["client"]

    def refused(expected: int = 422, **body: Any) -> str:
        body = {"instrument_id": world["id"]("RELIANCE"), "ex_date": "2024-10-28"} | body
        response = client.post(URL, json=body, headers=trader | key())
        assert response.status_code == expected, response.text
        return json.dumps(response.json())

    refused(type="SPLIT")
    refused(type="SPLIT", ratio_new=5)
    refused(type="SPLIT", ratio_new=5, ratio_old=5)
    refused(type="SPLIT", ratio_new=0, ratio_old=1)
    refused(type="SPLIT", ratio_new=10001, ratio_old=1)
    refused(type="SPLIT", ratio_new=2.5, ratio_old=1)
    refused(type="BONUS", ratio_new=1, ratio_old=1, cash_per_share="2")
    refused(type="DIVIDEND")
    refused(type="DIVIDEND", cash_per_share="0")
    refused(type="DIVIDEND", cash_per_share="-1")
    refused(type="DIVIDEND", cash_per_share="0.123456789")
    refused(type="DIVIDEND", cash_per_share=5.5)
    refused(type="DIVIDEND", cash_per_share="5", ratio_new=1, ratio_old=1)
    refused(type="DIVIDEND", cash_per_share="5", ex_date="1989-12-31")
    refused(type="DIVIDEND", cash_per_share="5", ex_date="2031-01-01")
    refused(type="DIVIDEND", cash_per_share="5", ex_date="28/10/2024")
    refused(type="DIVIDEND", cash_per_share="5", note="x" * 141)
    refused(type="DIVIDEND", cash_per_share="5", note="a\u202eb")
    refused(type="DIVIDEND", cash_per_share="5", tenant_id="ten_other")
    refused(type="RIGHTS", ratio_new=1, ratio_old=5)
    refused(404, type="DIVIDEND", cash_per_share="5", instrument_id=new_id("instrument"))
    refused(
        404, type="DIVIDEND", cash_per_share="5", instrument_id=world["id"]("BTCINR", "COINDCX")
    )
    assert listed(world, trader) == [] and world["events"]() == []
    assert client.post(URL, json={}, headers=key()).status_code == 401


def test_a_recorded_action_belongs_to_its_workspace_and_only_its_author_removes_it(
    world: dict[str, Any],
    trader: dict[str, str],
    colleague: dict[str, str],
    stranger: dict[str, str],
) -> None:
    client = world["client"]
    mine = record(world, trader, type="SPLIT", ex_date="2017-09-07", ratio_new=2, ratio_old=1)
    url = f"{URL}/{mine['corporate_action_id']}"
    assert listed(world, colleague) == [mine]  # the same workspace holds the same shares
    same = client.post(
        URL,
        json={
            "instrument_id": mine["instrument_id"],
            "type": "SPLIT",
            "ex_date": "2017-09-07",
            "ratio_new": 2,
            "ratio_old": 1,
        },
        headers=colleague | key(),
    )
    assert same.status_code == 201 and same.json() == mine  # a colleague reading the same statement
    assert listed(world, stranger) == []  # another workspace sees nothing
    assert client.delete(url, headers=colleague | key()).status_code == 404
    assert client.delete(url, headers=stranger | key()).status_code == 404
    # Another workspace may record its own, and it stays its own.
    theirs = record(world, stranger, type="SPLIT", ex_date="2017-09-07", ratio_new=5, ratio_old=1)
    assert listed(world, trader) == [mine] and listed(world, stranger) == [theirs]

    assert client.delete(url, headers=trader | key()).status_code == 204
    assert client.delete(url, headers=trader | key()).status_code == 404
    assert listed(world, trader) == [] and listed(world, stranger) == [theirs]
    kinds = [(e["event_type"], e["tenant_id"], e["sequence"]) for e in world["events"]()]
    assert [k for k, _, _ in kinds] == [
        "market.corporate_action.recorded/v1",
        "market.corporate_action.recorded/v1",
        "market.corporate_action.removed/v1",
    ]
    assert kinds[0][1] == kinds[2][1] != kinds[1][1]
    assert [n for _, _, n in kinds] == [0, 0, 1]  # numbered per workspace and instrument
    # With the first removed, the corrected one can be recorded.
    record(world, trader, type="SPLIT", ex_date="2017-09-07", ratio_new=10, ratio_old=1)


def test_the_database_itself_keeps_recorded_actions_apart(
    world: dict[str, Any], trader: dict[str, str], tenants: tuple[str, str]
) -> None:
    if world["kind"] != "postgres":
        return  # the in-memory store has no second line of defence to test
    record(world, trader, type="DIVIDEND", ex_date="2025-08-14", cash_per_share="5.50")
    with psycopg.connect(world["database"].service_dsn("data")) as conn:
        for table in ("corporate_actions", "event_sequences"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenants[1],))
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            assert conn.execute(f"DELETE FROM {table}").rowcount == 0
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenants[0],))
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
            conn.rollback()


def test_a_schedule_that_is_not_simulated_is_refused(tmp_path: Any) -> None:
    good = json.loads(SCHEDULE.read_text())
    one = good["corporate_actions"][0]
    for change in (
        {"simulated": False},
        {"origin": "USER_RECORDED"},
        {"data_source": "USER_HISTORY"},
        {"factor_numerator": 2},
        {"corporate_action_id": "cact_short"},
    ):
        path = tmp_path / "schedule.json"
        path.write_text(json.dumps({"corporate_actions": [one | change]}))
        with pytest.raises(ValueError):
            load_schedule(path)
    path.write_text(json.dumps({"corporate_actions": [one, one]}))
    with pytest.raises(ValueError, match="unique"):
        load_schedule(path)


def test_production_without_a_database_still_serves_the_simulated_schedule(
    monkeypatch: pytest.MonkeyPatch, verifier: Any, trader: dict[str, str]
) -> None:
    monkeypatch.setenv("AADHI_ENV", "production")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    master = load_seed()
    client = TestClient(create_app(token_verifier=verifier, master=master))
    bank = master.by_symbol("SIM", "SIMBANK")
    reliance = master.by_symbol("NSE", "RELIANCE")
    assert bank is not None and reliance is not None
    served = client.get(f"{URL}?instrument_id={bank.instrument_id}", headers=trader)
    assert served.status_code == 200 and len(served.json()["items"]) == 6
    for response in (
        client.get(f"{URL}?instrument_id={reliance.instrument_id}", headers=trader),
        client.post(
            URL,
            json={
                "instrument_id": reliance.instrument_id,
                "type": "DIVIDEND",
                "ex_date": "2025-08-14",
                "cash_per_share": "5",
            },
            headers=trader | key(),
        ),
    ):
        assert response.status_code == 503 and response.json()["code"] == "DEPENDENCY_UNAVAILABLE"
