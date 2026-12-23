"""The public key history in PostgreSQL: a Passport stays verifiable when the key file is
rotated, replaced or lost, and a key file that contradicts the history stops the service.

Evidence for V3-27.02 (signatures verify against a published key history), V3-27.08 and
AT-19.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_passport import cli
from aadhi_passport.keyhistory import KeyHistoryConflict, reconcile
from aadhi_passport.keys import (
    KeyRing,
    PublicKeyRecord,
    new_key_file,
    parse_key_file,
    rotate_key_file,
)
from aadhi_passport.main import create_app
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-27.02", "V3-27.08"), pytest.mark.at("AT-19")]

T0 = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


@pytest.fixture
def key_database() -> testing.TestDatabase:
    """The key history is not tenant data, so each test gets a database of its own."""
    db = testing.postgres().create_database()
    asyncio.run(
        migrate(db.service_dsn("passport"), service="passport", directory=cli.migrations_directory())
    )  # fmt: skip
    return db


@pytest.fixture
async def database(key_database: testing.TestDatabase) -> AsyncIterator[Database]:
    db = Database(key_database.service_dsn("passport"), service="passport")
    yield db
    await db.close()


def stored(db: testing.TestDatabase) -> dict[str, dict[str, Any]]:
    with psycopg.connect(db.admin_dsn, row_factory=psycopg.rows.dict_row) as conn:
        rows = conn.execute("SELECT * FROM passport.signing_keys").fetchall()
    return {row["key_id"]: row for row in rows}


def ring_of(document: dict[str, Any]) -> KeyRing:
    return parse_key_file(document)[1]


async def test_the_public_half_of_every_key_is_stored_and_never_the_private_half(
    database: Database, key_database: testing.TestDatabase
) -> None:
    document = new_key_file(T0)
    ring = ring_of(document)
    assert await reconcile(database, ring) == []

    rows = stored(key_database)
    (entry,) = document["keys"]
    assert rows[entry["key_id"]]["public_key"] == entry["public_key"]
    assert rows[entry["key_id"]]["status"] == "ACTIVE" and rows[entry["key_id"]]["valid_to"] is None
    assert entry["private_key"] not in json.dumps(rows, default=str)

    assert await reconcile(database, ring_of(document)) == [], "a restart changes nothing"
    assert stored(key_database) == rows


async def test_a_rotation_retires_the_old_key_in_the_history(
    database: Database, key_database: testing.TestDatabase
) -> None:
    first = new_key_file(T0)
    await reconcile(database, ring_of(first))
    rotated = rotate_key_file(first, T0 + timedelta(days=30))
    await reconcile(database, ring_of(rotated))

    rows = stored(key_database)
    old, new = (entry["key_id"] for entry in rotated["keys"])
    assert (rows[old]["status"], rows[old]["valid_to"]) == ("RETIRED", T0 + timedelta(days=30))
    assert (rows[new]["status"], rows[new]["valid_to"]) == ("ACTIVE", None)


async def test_a_key_the_file_lost_is_read_back_so_old_passports_still_verify(
    database: Database, key_database: testing.TestDatabase
) -> None:
    lost = new_key_file(T0)
    old_key, old_ring = parse_key_file(lost)
    assert old_key is not None
    await reconcile(database, old_ring)
    message = b"an event signed before the file was lost"
    signature = old_key.private.sign(message)

    # The file is gone. A new one is made from nothing, with no memory of the old key.
    replacement = ring_of(new_key_file(T0 + timedelta(days=3)))
    assert replacement.get(old_key.key_id) is None
    restored = await reconcile(database, replacement)

    assert [record.key_id for record in restored] == [old_key.key_id]
    kept = replacement.get(old_key.key_id)
    assert kept is not None and kept.verify(signature, message)
    assert (kept.status, kept.valid_to) == ("RETIRED", T0 + timedelta(days=3))
    assert kept.covers(T0 + timedelta(days=1)) and not kept.covers(T0 + timedelta(days=4))
    rows = stored(key_database)
    assert sorted(row["status"] for row in rows.values()) == ["ACTIVE", "RETIRED"]


async def test_a_key_file_that_contradicts_the_history_is_refused_and_changes_nothing(
    database: Database, key_database: testing.TestDatabase
) -> None:
    first = new_key_file(T0)
    await reconcile(database, ring_of(first))
    rotated = rotate_key_file(first, T0 + timedelta(days=30))
    await reconcile(database, ring_of(rotated))
    before = stored(key_database)
    old_id = rotated["keys"][0]["key_id"]

    # The same key ID with someone else's public key.
    forged = PublicKeyRecord.from_wire(
        {**rotated["keys"][0], "public_key": new_key_file(T0)["keys"][0]["public_key"]}
    )
    with pytest.raises(KeyHistoryConflict, match="different public key"):
        await reconcile(database, KeyRing([forged]))

    # The old file again: it would make a retired key active.
    with pytest.raises(KeyHistoryConflict, match="retired"):
        await reconcile(database, ring_of(first))

    # A revoked key cannot be brought back as merely retired.
    with psycopg.connect(key_database.admin_dsn) as conn:
        conn.execute(
            "UPDATE passport.signing_keys SET status = 'REVOKED' WHERE key_id = %s", (old_id,)
        )
    with pytest.raises(KeyHistoryConflict, match="revoked"):
        await reconcile(database, ring_of(rotated))

    # No signing key at all while the history still has an active one.
    with pytest.raises(KeyHistoryConflict, match="active key"):
        await reconcile(database, KeyRing())

    after = stored(key_database)
    assert after == {**before, old_id: {**before[old_id], "status": "REVOKED"}}


def test_the_service_keeps_the_history_at_start_up_and_will_not_start_on_a_conflict(
    key_database: testing.TestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = new_key_file(T0)
    key_file = tmp_path / "passport_keys"
    key_file.write_text(json.dumps(first))
    monkeypatch.setenv("AADHI_ENV", "production")
    monkeypatch.setenv("AADHI_DATABASE_URL", key_database.service_dsn("passport"))
    monkeypatch.setenv("AADHI_PASSPORT_KEY_FILE", str(key_file))
    monkeypatch.delenv("AADHI_EVENT_ROUTES", raising=False)
    first_id = first["keys"][0]["key_id"]

    with TestClient(create_app()) as client:
        assert client.get("/readyz").status_code == 200
    assert list(stored(key_database)) == [first_id]

    # The file is replaced by a fresh one. The service still publishes the old key.
    key_file.write_text(json.dumps(new_key_file(T0 + timedelta(days=3))))
    with TestClient(create_app()) as client:
        published = client.get("/v1/passport/keys").json()["items"]
    assert published[0]["key_id"] == first_id
    assert [k["status"] for k in published] == ["RETIRED", "ACTIVE"]

    # The first file comes back. Its key was retired, so the service does not start.
    key_file.write_text(json.dumps(first))
    with pytest.raises(KeyHistoryConflict), TestClient(create_app()):
        pass
