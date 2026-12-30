"""File imports end to end. Evidence for V3-28.01 and V3-28.06 (preview, duplicate detection,
provenance, idempotent re-import, read-only), V3-13.15 (tenant enforcement) and acceptance
groups AT-21 (duplicate and amended files, unauthorised import blocked) and AT-01."""

from __future__ import annotations

import io
import itertools
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models, operations
from aadhi_ingress.main import SERVICE, create_app
from aadhi_sdk import conformance
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from openpyxl import Workbook

from .conftest import ACCOUNT_A1, ACCOUNT_A2, ACCOUNT_B1, TENANT_A, TENANT_B

pytestmark = [
    pytest.mark.req("V3-28.01", "V3-28.06", "V3-13.15"),
    pytest.mark.at("AT-21", "AT-01"),
]

HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
ROWS = [
    "RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15",
    "RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,sell,false,4,2340.00,75123999,1100000012349999,2026-11-03T14:05:59",
    "TCS,INE467B01029,2026-11-04,BSE,EQ,A,buy,false,2,3890.05,2200431,1730707200000000123,2026-11-04T15:29:59",
]
_keys = itertools.count(1)


def csv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode()


def auth(user: str, key: str | None = None) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {user}",
        "Idempotency-Key": key or f"test-key-{next(_keys):012d}",
    }


def upload(
    world: dict[str, Any], data: bytes, *, user: str = "alice", account: str = ACCOUNT_A1,
    source: str = "ZERODHA_TRADEBOOK_CSV", key: str | None = None,
) -> Any:  # fmt: skip
    return world["client"].post(
        "/v1/imports",
        data={"account_id": account, "source": source},
        files={"file": ("tradebook", io.BytesIO(data), "application/octet-stream")},
        headers=auth(user, key),
    )


def confirm(
    world: dict[str, Any], import_id: str, user: str = "alice", key: str | None = None
) -> Any:
    return world["client"].post(f"/v1/imports/{import_id}/confirm", headers=auth(user, key))


def counts(job: dict[str, Any]) -> tuple[int, ...]:
    c = job["counts"]
    return (
        c["rows_total"],
        c["rows_new"],
        c["rows_duplicate"],
        c["rows_amended"],
        c["rows_unmapped"],
        c["rows_invalid"],
    )


def test_contract_conformance_and_closed_by_default() -> None:
    app = create_app()
    assert conformance.unexpected_routes(app, SERVICE) == set()
    assert conformance.missing_operations(app, SERVICE) == ()  # every beta operation is built
    served = {op.operation_id for op in conformance.implemented_operations(app, SERVICE)}
    assert served == {
        "createImport",
        "readImportColumns",
        "createUploadSession",
        "getImport",
        "confirmImport",
        "ingestSignal",
        "listSignals",
        "getSignal",
        "listSignalSources",
        "createSignalSource",
        "createTradingViewSource",
        "ingestTradingViewAlert",
        "addSignalKey",
        "revokeSignalSource",
    }
    assert {op.operation_id for op in operations.owned_by(SERVICE)} == served
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get(f"/v1/imports/{new_id('import')}", headers=auth("alice")).status_code == 401


def test_upload_previews_and_confirm_applies(world: dict[str, Any]) -> None:
    response = upload(world, csv(*ROWS))
    assert response.status_code == 201
    job = response.json()
    assert job["status"] == "PARSED" and job["source_confidence"] == "USER_IMPORTED"
    assert job["duplicate_of"] is None and job["issues"] == [] and job["applied_at"] is None
    assert counts(job) == (3, 3, 0, 0, 0, 0)
    # A preview records nothing.
    assert world["trades"](TENANT_A, ACCOUNT_A1) == [] and world["events"](TENANT_A) == []
    assert (
        world["client"].get(f"/v1/imports/{job['import_id']}", headers=auth("alice")).json() == job
    )

    applied = confirm(world, job["import_id"]).json()
    assert (
        applied["status"] == "APPLIED"
        and applied["applied_at"]
        and counts(applied) == (3, 3, 0, 0, 0, 0)
    )
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    assert [t.source_row for t in trades] == [2, 3, 4]
    first = trades[0].to_wire()
    assert first["price"] == {"amount": "2331.5", "currency": "INR"} and first["quantity"] == "10"
    assert first["executed_at"] == "2026-11-03T03:50:15Z" and first["side"] == "BUY"
    assert first["broker_trade_id"] == "75123456" and first["supersedes"] is None
    assert first["import_id"] == job["import_id"] and len(first["row_sha256"]) == 64
    nse = world["data_app"].state.market._master.by_symbol("NSE", "RELIANCE")
    bse = world["data_app"].state.market._master.by_symbol("BSE", "TCS")
    assert (trades[0].instrument_id, trades[2].instrument_id) == (
        nse.instrument_id,
        bse.instrument_id,
    )

    events = world["events"](TENANT_A)
    assert [e.event_type for e in events] == ["import.trade/v1"] * 3 + ["import.applied/v1"]
    assert [e.sequence for e in events] == [1, 2, 3, 4]
    for event in events:
        envelope, payload = parse_event(event.to_wire())
        assert envelope.tenant_id == TENANT_A and envelope.partition_key == ACCOUNT_A1
        assert envelope.producer == "ingress" and envelope.correlation_id == job["import_id"]
    assert isinstance(payload, models.ImportJob) and payload.status is models.ImportStatus.APPLIED


def test_importing_the_same_file_twice_changes_nothing(world: dict[str, Any]) -> None:
    first = upload(world, csv(*ROWS)).json()
    confirm(world, first["import_id"])
    before = world["trades"](TENANT_A, ACCOUNT_A1)

    second = upload(world, csv(*ROWS)).json()
    assert (
        second["import_id"] != first["import_id"] and second["duplicate_of"] == first["import_id"]
    )
    assert second["source_sha256"] == first["source_sha256"]
    assert counts(second) == (3, 0, 3, 0, 0, 0)
    applied = confirm(world, second["import_id"]).json()
    assert applied["status"] == "APPLIED" and counts(applied) == (3, 0, 3, 0, 0, 0)
    assert world["trades"](TENANT_A, ACCOUNT_A1) == before
    assert [e.event_type for e in world["events"](TENANT_A)].count("import.trade/v1") == 3

    # Confirming an applied import again is also a no-op.
    assert (
        confirm(world, first["import_id"]).json()["applied_at"]
        == confirm(world, first["import_id"]).json()["applied_at"]
    )
    assert len(world["events"](TENANT_A)) == 5  # 3 trades and one "applied" per import


def test_an_overlapping_file_adds_only_what_is_new(world: dict[str, Any]) -> None:
    confirm(world, upload(world, csv(*ROWS[:2])).json()["import_id"])
    wider = upload(world, csv(*ROWS)).json()
    assert wider["duplicate_of"] is None and counts(wider) == (3, 1, 2, 0, 0, 0)
    confirm(world, wider["import_id"])
    assert [t.broker_trade_id for t in world["trades"](TENANT_A, ACCOUNT_A1)] == [
        "75123456",
        "75123999",
        "2200431",
    ]


def test_an_amended_row_is_appended_as_a_correction_not_double_counted(
    world: dict[str, Any],
) -> None:
    confirm(world, upload(world, csv(*ROWS)).json()["import_id"])
    original = world["trades"](TENANT_A, ACCOUNT_A1)[1]
    amended = csv(ROWS[0], ROWS[1].replace("2340.00", "2341.00"), ROWS[2])
    job = upload(world, amended).json()
    assert counts(job) == (3, 0, 2, 1, 0, 0)
    assert counts(confirm(world, job["import_id"]).json()) == (3, 0, 2, 1, 0, 0)

    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    assert len(trades) == 4  # history is appended, never edited
    assert trades[1] == original
    correction = trades[3]
    assert correction.supersedes == original.trade_id and correction.price.amount == 2341
    assert correction.broker_trade_id == original.broker_trade_id
    # What counts: every trade that nothing supersedes. Still three, with the corrected price.
    replaced = {t.supersedes for t in trades if t.supersedes}
    live = [t for t in trades if t.trade_id not in replaced]
    assert sorted(str(t.price.amount) for t in live) == ["2331.5", "2341.00", "3890.05"]
    last_trade_event = [e for e in world["events"](TENANT_A) if e.event_type == "import.trade/v1"][
        -1
    ]
    assert last_trade_event.payload["supersedes"] == original.trade_id

    # Importing the corrected file again, or the original one, moves nothing further.
    again = upload(world, amended, key=None).json()
    assert counts(again) == (3, 0, 3, 0, 0, 0)


def test_two_previews_confirmed_in_turn_do_not_double_count(world: dict[str, Any]) -> None:
    """Both previews say "3 new". Only the first confirm may record them."""
    one = upload(world, csv(*ROWS)).json()
    two = upload(
        world,
        csv(
            *ROWS, "INFY,INE009A01021,2026-11-05,NSE,EQ,EQ,buy,false,1,1500,9,9,2026-11-05T10:00:00"
        ),
    ).json()
    assert counts(one)[1] == 3 and counts(two)[1] == 4
    confirm(world, one["import_id"])
    assert counts(confirm(world, two["import_id"]).json()) == (4, 1, 3, 0, 0, 0)
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 4


def test_unrecognised_instruments_go_to_review_and_the_rest_can_be_applied(
    world: dict[str, Any],
) -> None:
    rows = [
        ROWS[0],
        "ZZNOTLISTED,INE999Z01999,2026-11-03,NSE,EQ,EQ,buy,false,1,10,1,1,2026-11-03T09:20:15",
        # A known symbol carrying another security's ISIN: the symbol was reused.
        "TCS,INE000X01000,2026-11-03,NSE,EQ,EQ,buy,false,1,10,2,2,2026-11-03T09:21:15",
        # An unknown symbol whose ISIN is known on that exchange: the company was renamed.
        "INFOSYSNEW,INE009A01021,2026-11-03,NSE,EQ,EQ,buy,false,1,1500,3,3,2026-11-03T09:22:15",
        "NIFTY26NOVFUT,,2026-11-03,NSE,FO,,buy,false,75,24000,4,4,2026-11-03T09:23:15",
    ]
    job = upload(world, csv(*rows)).json()
    assert job["status"] == "NEEDS_MAPPING" and counts(job) == (5, 2, 0, 0, 3, 0)
    assert [(i["row"], i["kind"]) for i in job["issues"]] == [
        (3, "UNMAPPED_INSTRUMENT"), (4, "UNMAPPED_INSTRUMENT"), (6, "UNMAPPED_INSTRUMENT"),
    ]  # fmt: skip
    assert "NSE:ZZNOTLISTED" in job["issues"][0]["message"]
    applied = confirm(world, job["import_id"]).json()
    assert applied["status"] == "APPLIED" and counts(applied) == (5, 2, 0, 0, 3, 0)
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    infy = world["data_app"].state.market._master.by_symbol("NSE", "INFY")
    assert [t.source_row for t in trades] == [2, 5] and trades[
        1
    ].instrument_id == infy.instrument_id


def test_invalid_rows_and_unreadable_files(world: dict[str, Any]) -> None:
    mixed = upload(
        world,
        csv(
            ROWS[0],
            "RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,0,2331.5,5,5,2026-11-03T09:20:15",
        ),
    ).json()
    assert mixed["status"] == "PARSED" and counts(mixed) == (2, 1, 0, 0, 0, 1)
    assert [(i["row"], i["kind"]) for i in mixed["issues"]] == [(3, "INVALID_VALUE")]

    rejected = upload(world, b"this is not a tradebook\n").json()
    assert rejected["status"] == "REJECTED" and counts(rejected) == (0, 0, 0, 0, 0, 0)
    assert (
        rejected["issues"][0]["row"] == 0
        and "Zerodha tradebook" in rejected["issues"][0]["message"]
    )
    refused = confirm(world, rejected["import_id"])
    assert refused.status_code == 409 and refused.json()["code"] == "CONFLICT"

    assert upload(world, csv(*ROWS), source="GENERIC_CSV").status_code == 422
    assert upload(world, csv(*ROWS), source="BANK_STATEMENT").status_code == 422
    too_big = upload(world, b"x" * (10 * 1024 * 1024 + 1))
    assert too_big.status_code == 422 and "larger than 10 MB" in too_big.json()["detail"]
    assert world["trades"](TENANT_A, ACCOUNT_A1) == []


def test_xlsx_upload(world: dict[str, Any]) -> None:
    wb = Workbook()
    wb.active.append(["Tradebook for Equity"])
    wb.active.append(
        [
            "Symbol",
            "ISIN",
            "Trade Date",
            "Exchange",
            "Trade Type",
            "Quantity",
            "Price",
            "Trade ID",
            "Order Execution Time",
        ]
    )
    wb.active.append(
        [
            "SBIN",
            "INE062A01020",
            "2026-11-03",
            "NSE",
            "sell",
            25,
            801.4,
            4242,
            "2026-11-03T11:00:00",
        ]
    )
    out = io.BytesIO()
    wb.save(out)
    job = upload(world, out.getvalue(), source="ZERODHA_TRADEBOOK_XLSX").json()
    assert job["status"] == "PARSED" and counts(job) == (1, 1, 0, 0, 0, 0)
    confirm(world, job["import_id"])
    (trade,) = world["trades"](TENANT_A, ACCOUNT_A1)
    assert (str(trade.quantity), str(trade.price.amount), trade.source_row) == ("25", "801.4", 3)


def test_an_account_the_caller_may_not_use_is_refused(world: dict[str, Any]) -> None:
    for user, account in [
        ("alice", ACCOUNT_B1),
        ("alice-colleague", ACCOUNT_A1),
        ("bob", ACCOUNT_A1),
    ]:
        response = upload(world, csv(*ROWS), user=user, account=account)
        assert response.status_code == 403 and response.json()["code"] == "FORBIDDEN"
    anonymous = world["client"].post(
        "/v1/imports", data={"account_id": ACCOUNT_A1, "source": "ZERODHA_TRADEBOOK_CSV"},
        files={"file": ("t", io.BytesIO(csv(*ROWS)))}, headers={k: v for k, v in auth("alice").items() if k != "Authorization"},
    )  # fmt: skip
    assert anonymous.status_code == 401
    assert (
        world["trades"](TENANT_A, ACCOUNT_A1) == [] and world["trades"](TENANT_B, ACCOUNT_B1) == []
    )


def test_an_import_is_invisible_to_other_tenants_and_other_accounts(world: dict[str, Any]) -> None:
    job = upload(world, csv(*ROWS)).json()
    for user in ("bob", "alice-colleague"):
        seen = world["client"].get(f"/v1/imports/{job['import_id']}", headers=auth(user))
        missing = world["client"].get(f"/v1/imports/{new_id('import')}", headers=auth(user))
        assert seen.status_code == missing.status_code == 404
        assert confirm(world, job["import_id"], user=user).status_code == 404
    assert world["trades"](TENANT_A, ACCOUNT_A1) == []  # nobody else could apply it

    # The same file for another tenant is that tenant's own import, with nothing shared.
    confirm(world, job["import_id"])
    theirs = upload(world, csv(*ROWS), user="bob", account=ACCOUNT_B1).json()
    assert theirs["duplicate_of"] is None and counts(theirs) == (3, 3, 0, 0, 0, 0)
    confirm(world, theirs["import_id"], user="bob")
    assert (
        len(world["trades"](TENANT_A, ACCOUNT_A1))
        == len(world["trades"](TENANT_B, ACCOUNT_B1))
        == 3
    )
    assert (
        world["trades"](TENANT_B, ACCOUNT_A1) == [] and world["trades"](TENANT_A, ACCOUNT_B1) == []
    )
    assert {e.tenant_id for e in world["events"](TENANT_B)} == {TENANT_B}
    assert [e.sequence for e in world["events"](TENANT_B)] == [1, 2, 3, 4]
    # And the same file into the same tenant's other account is a separate import too.
    other = upload(world, csv(*ROWS), account=ACCOUNT_A2).json()
    assert other["duplicate_of"] is None and counts(other) == (3, 3, 0, 0, 0, 0)


def test_idempotency_key(world: dict[str, Any]) -> None:
    missing = world["client"].post(
        "/v1/imports", data={"account_id": ACCOUNT_A1, "source": "ZERODHA_TRADEBOOK_CSV"},
        files={"file": ("t", io.BytesIO(csv(*ROWS)))}, headers={"Authorization": "Bearer alice"},
    )  # fmt: skip
    assert missing.status_code == 400 and missing.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"

    key = "retry-key-0000000001"
    first = upload(world, csv(*ROWS), key=key).json()
    retry = upload(world, csv(*ROWS), key=key).json()
    assert retry == first  # the same request again returns the original result
    different = upload(world, csv(*ROWS[:1]), key=key)
    assert different.status_code == 409 and different.json()["code"] == "IDEMPOTENCY_CONFLICT"
    # A key is private to its tenant: another tenant using the same text is unaffected.
    assert upload(world, csv(*ROWS), user="bob", account=ACCOUNT_B1, key=key).status_code == 201

    ckey = "confirm-key-00000001"
    once = confirm(world, first["import_id"], key=ckey).json()
    assert confirm(world, first["import_id"], key=ckey).json() == once
    other = upload(world, csv(*ROWS[:1])).json()
    assert confirm(world, other["import_id"], key=ckey).status_code == 409
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 3


def test_a_failed_confirm_leaves_nothing_behind(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trades and events are written together or not at all."""
    job = upload(world, csv(*ROWS)).json()
    from aadhi_ingress import service

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("event could not be built")

    monkeypatch.setattr(service, "new_event", broken)
    assert confirm(world, job["import_id"]).status_code == 500
    monkeypatch.undo()
    assert world["trades"](TENANT_A, ACCOUNT_A1) == [] and world["events"](TENANT_A) == []
    still = world["client"].get(f"/v1/imports/{job['import_id']}", headers=auth("alice")).json()
    assert still["status"] == "PARSED"
    assert confirm(world, job["import_id"]).json()["status"] == "APPLIED"
    assert len(world["trades"](TENANT_A, ACCOUNT_A1)) == 3


def test_the_database_itself_enforces_the_tenant(
    world: dict[str, Any], request: pytest.FixtureRequest
) -> None:
    """Row-level security, checked with plain SQL as the service's own database role."""
    if world["kind"] != "postgres":
        return  # the in-memory store keeps tenants in separate objects; nothing more to prove
    confirm(world, upload(world, csv(*ROWS)).json()["import_id"])
    url = request.getfixturevalue("service_database_url")
    tables = [
        "imports",
        "import_rows",
        "trades",
        "row_trades",
        "idempotency_keys",
        "event_sequences",
        "outbox",
    ]
    with psycopg.connect(url) as conn:
        for table in tables:
            # No tenant set: nothing is visible, not even to the table's owner.
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_B,))
        for table in tables:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        # Tenant B cannot write a row that claims to be tenant A's, nor change or delete A's rows.
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(
                "INSERT INTO idempotency_keys (tenant_id, idempotency_key, operation, request_hash) "
                "VALUES (%s, 'k', 'o', 'h')",
                (TENANT_A,),
            )
        assert conn.execute("UPDATE trades SET account_id = 'x'").rowcount == 0
        assert conn.execute("DELETE FROM trades").rowcount == 0
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (TENANT_A,))
        assert conn.execute("SELECT count(*) FROM trades").fetchone() == (3,)
        conn.rollback()


def test_production_without_a_database_refuses_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    """Imports kept only in memory would vanish on restart, so production fails closed."""
    from .conftest import FakeVerifier

    monkeypatch.setenv("AADHI_ENV", "production")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    client = TestClient(create_app(token_verifier=FakeVerifier()))
    assert client.get("/readyz").status_code == 503
    response = client.get(f"/v1/imports/{new_id('import')}", headers=auth("alice"))
    assert response.status_code == 503 and response.json()["code"] == "DEPENDENCY_UNAVAILABLE"


def test_a_security_outside_the_seed_list_is_registered_from_the_file_and_imported(
    world: dict[str, Any],
) -> None:
    """Coverage: any NSE or BSE security with a valid ISIN in the user's own file maps."""
    rows = [
        ROWS[0],
        "TATAMTRDVR,IN9155A01020,2026-11-03,NSE,EQ,EQ,buy,false,50,512.40,81,91,2026-11-03T10:00:00",
        "TATAMTRDVR,IN9155A01020,2026-11-04,NSE,EQ,EQ,sell,false,50,520.00,82,92,2026-11-04T10:00:00",
    ]
    job = upload(world, csv(*rows)).json()
    assert job["status"] == "PARSED" and counts(job) == (3, 3, 0, 0, 0, 0) and job["issues"] == []
    confirm(world, job["import_id"])
    trades = world["trades"](TENANT_A, ACCOUNT_A1)
    assert len(trades) == 3 and trades[1].instrument_id == trades[2].instrument_id
    seeded = world["data_app"].state.market._master
    assert seeded.find(trades[0].instrument_id) is not None  # RELIANCE comes from the master
    assert seeded.find(trades[1].instrument_id) is None  # the other was registered for tenant A
    # The same file again: the same instruments, so every row is a duplicate.
    assert counts(upload(world, csv(*rows)).json()) == (3, 0, 3, 0, 0, 0)
    # Another tenant importing the same security gets its own record, not tenant A's.
    theirs = upload(world, csv(rows[1]), user="bob", account=ACCOUNT_B1).json()
    confirm(world, theirs["import_id"], user="bob")
    assert world["trades"](TENANT_B, ACCOUNT_B1)[0].instrument_id != trades[1].instrument_id
