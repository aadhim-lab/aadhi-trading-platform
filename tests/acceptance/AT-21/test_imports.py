"""AT-21, file imports: the same file twice, provenance on every row, and bad files.

Runs the real ingress application against the real data application's instrument list, with
the in-memory store. The same behaviour on PostgreSQL with row-level security is tested in
``services/ingress/tests``.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress.main import create_app
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.store import MemoryStore
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

TENANT, ACCOUNT, USER = new_id("tenant"), new_id("account"), new_id("user")
HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
FILE = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15
TCS,INE467B01029,2026-11-04,BSE,EQ,A,sell,false,2,3890.05,2200431,1730707200000000123,2026-11-04T15:29:59
""".encode()


class Verifier:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token != "trader":
            raise ApiError.unauthenticated()
        now = int(time.time())
        return models.AccessTokenClaims(
            iss="control", sub=USER, aud="aadhi", exp=now + 300, iat=now, jti="j", tenant_id=TENANT,
            roles=[models.Role.RETAIL_TRADER], account_ids=[ACCOUNT], mfa=True,
            mode_ceiling=models.ExecutionMode.PAPER, actor_type="USER",
        )  # fmt: skip


class World:
    def __init__(self) -> None:
        verifier = Verifier()
        data = create_data_app(token_verifier=verifier)
        self.store = MemoryStore()
        self.client = TestClient(
            create_app(
                token_verifier=verifier,
                store=self.store,
                resolver=DataServiceResolver(
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=data), base_url="http://data"
                    )
                ),
            )
        )
        self._n = 0

    def _headers(self) -> dict[str, str]:
        self._n += 1
        return {"Authorization": "Bearer trader", "Idempotency-Key": f"at21-key-{self._n:012d}"}

    def upload(self, data: bytes, token: str | None = None) -> Any:
        return self.client.post(
            "/v1/imports",
            data={"account_id": ACCOUNT, "source": "ZERODHA_TRADEBOOK_CSV"}
            | ({"upload_token": token} if token else {}),
            files={"file": ("tradebook.csv", io.BytesIO(data))},
            headers=self._headers(),
        )

    def announce(self, data: bytes) -> str:
        answer = self.client.post(
            "/v1/imports/upload-sessions",
            json={
                "account_id": ACCOUNT,
                "source": "ZERODHA_TRADEBOOK_CSV",
                "file_sha256": hashlib.sha256(data).hexdigest(),
                "file_bytes": len(data),
            },
            headers={"Authorization": "Bearer trader"},
        )
        assert answer.status_code == 201, answer.text
        token: str = answer.json()["upload_token"]
        return token

    def confirm(self, import_id: str) -> Any:
        return self.client.post(f"/v1/imports/{import_id}/confirm", headers=self._headers())

    def stored(self) -> tuple[list[models.ImportedTrade], list[models.EventEnvelope]]:
        async def read() -> tuple[list[models.ImportedTrade], list[models.EventEnvelope]]:
            async with self.store.transaction(TENANT) as tx:
                return await tx.list_trades(ACCOUNT), await tx.list_events()

        return asyncio.run(read())


@pytest.fixture
def world() -> World:
    return World()


@pytest.mark.scenario("AT-21.01")
@pytest.mark.req("V3-28.01")
def test_importing_the_same_file_twice_creates_no_duplicate(world: World) -> None:
    first = world.upload(FILE).json()
    assert first["counts"]["rows_new"] == 2
    world.confirm(first["import_id"])
    trades_before, events_before = world.stored()
    assert len(trades_before) == 2

    second = world.upload(FILE).json()
    assert second["duplicate_of"] == first["import_id"]
    assert (second["counts"]["rows_new"], second["counts"]["rows_duplicate"]) == (0, 2)
    assert world.confirm(second["import_id"]).json()["status"] == "APPLIED"
    trades_after, events_after = world.stored()
    assert trades_after == trades_before
    new_events = [e.event_type for e in events_after[len(events_before) :]]
    assert new_events == ["import.applied/v1"]  # no trade is announced a second time


@pytest.mark.scenario("AT-21.02")
@pytest.mark.req("V3-28.01")
def test_every_imported_row_carries_its_source_file_hash_and_tenant(world: World) -> None:
    job = world.upload(FILE).json()
    world.confirm(job["import_id"])
    trades, events = world.stored()
    assert [t.source_row for t in trades] == [2, 3]
    for trade in trades:
        assert trade.import_id == job["import_id"] and trade.account_id == ACCOUNT
        assert trade.source_confidence is models.SourceConfidence.USER_IMPORTED
        assert len(trade.row_sha256) == 64 and trade.broker_trade_id
    stored_job = world.client.get(
        f"/v1/imports/{job['import_id']}", headers={"Authorization": "Bearer trader"}
    ).json()
    assert stored_job["source"] == "ZERODHA_TRADEBOOK_CSV"
    assert len(stored_job["source_sha256"]) == 64
    assert events and all(e.tenant_id == TENANT and e.partition_key == ACCOUNT for e in events)
    assert all(e.correlation_id == job["import_id"] for e in events)


@pytest.mark.scenario("AT-21.03")
@pytest.mark.req("V3-28.01", "V3-28.06")
def test_a_malformed_or_tampered_file_is_refused_and_nothing_is_half_imported(world: World) -> None:
    garbage = world.upload(b"\x00\x01 not a tradebook").json()
    assert garbage["status"] == "REJECTED"
    assert [(i["row"], i["kind"]) for i in garbage["issues"]] == [(0, "INVALID_VALUE")]
    refused = world.confirm(garbage["import_id"])
    assert refused.status_code == 409
    assert refused.headers["content-type"] == "application/problem+json"
    assert refused.json()["code"] == "CONFLICT"

    # A file whose rows were altered into nonsense: each bad row is reported, none is applied.
    tampered = FILE.replace(b",10,2331.5,", b",10,=HYPERLINK(1),").replace(b",sell,", b",gift,")
    job = world.upload(tampered).json()
    assert job["counts"] | {"rows_total": 2, "rows_new": 0, "rows_invalid": 2} == job["counts"]
    assert [(i["row"], i["kind"]) for i in job["issues"]] == [
        (2, "INVALID_VALUE"),
        (3, "INVALID_VALUE"),
    ]
    world.confirm(job["import_id"])
    assert world.stored()[0] == []  # no trades
    assert [e.event_type for e in world.stored()[1]] == ["import.applied/v1"]


@pytest.mark.scenario("AT-21.09")
@pytest.mark.req("V3-28.06")
def test_the_announced_file_is_taken_once_and_its_counts_are_what_is_applied(world: World) -> None:
    data = (
        FILE
        + b"NOSUCHNAME,INE000X00000,2026-11-04,NSE,EQ,EQ,buy,false,1,10,1,1,2026-11-04T10:00:00\n"
    )
    data += (
        b"RELIANCE,INE002A01018,2026-11-04,NSE,EQ,EQ,buy,false,none,10,2,2,2026-11-04T10:00:00\n"
    )
    token = world.announce(data)
    for arrived in (data[:-30], data.replace(b"2331.5", b"2331.6")):
        refused = world.upload(arrived, token)
        assert (refused.status_code, refused.json()["code"]) == (422, "VALIDATION_FAILED")
    answer = world.upload(data, token)
    assert answer.status_code == 201, answer.text
    preview = answer.json()
    assert world.upload(data, token).status_code == 409
    assert world.stored() == ([], []), "a preview records nothing"

    counts = preview["counts"]
    assert counts["rows_total"] == 4 == sum(n for name, n in counts.items() if name != "rows_total")
    assert (counts["rows_new"], counts["rows_unmapped"], counts["rows_invalid"]) == (2, 1, 1)
    applied = world.confirm(preview["import_id"]).json()
    assert applied["status"] == "APPLIED" and applied["counts"] == counts
    trades, events = world.stored()
    assert len(trades) == counts["rows_new"]
    kinds = {event.event_type for event in events}
    assert kinds and not [kind for kind in kinds if kind.startswith(("order.", "intent."))]
