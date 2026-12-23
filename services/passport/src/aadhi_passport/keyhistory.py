"""The public key history, kept in the database as well as in the key file.

A Passport is verified with the public key that signed it. If the only copy of that key
were the key file, losing or replacing the file would leave every earlier Passport
unverifiable. So at start-up the service writes the public half of every key in its file
to ``passport.signing_keys``, which is backed up with the rest of the evidence, and reads
back any key the file no longer lists.

The two must agree. A key ID with a different public key, or a revoked key that the file
calls usable, is a conflict: the service refuses to start rather than sign under a history
it cannot trust. Private keys are never written here.
"""

from __future__ import annotations

from datetime import datetime

from aadhi_sdk.db import Database
from fastapi import FastAPI

from aadhi_passport.keys import (
    ACTIVE,
    ALGORITHM,
    RETIRED,
    REVOKED,
    KeyRing,
    PublicKeyRecord,
    b64url_decode,
    b64url_encode,
)

__all__ = ["KeyHistoryConflict", "attach_key_history", "reconcile"]


class KeyHistoryConflict(RuntimeError):
    """The key file and the stored key history disagree."""


def _stored(row: dict[str, object]) -> PublicKeyRecord:
    valid_from, valid_to = row["valid_from"], row["valid_to"]
    assert isinstance(valid_from, datetime)
    assert valid_to is None or isinstance(valid_to, datetime)
    return PublicKeyRecord(
        key_id=str(row["key_id"]),
        public_key=b64url_decode(str(row["public_key"])),
        valid_from=valid_from,
        valid_to=valid_to,
        status=str(row["status"]),
    )


async def reconcile(database: Database, ring: KeyRing) -> list[PublicKeyRecord]:
    """Bring ``ring`` (from the key file) and the stored history into agreement.

    Every key of the file is stored. A stored key the file does not list is added to
    ``ring``; if it was still marked active it is retired as of the moment the file's
    active key took over, because only the file's key can sign now. Returns the keys that
    were added to ``ring``. Raises ``KeyHistoryConflict`` and changes nothing when the two
    disagree.
    """
    async with database.no_tenant() as conn:
        # One service instance reconciles at a time.
        await conn.execute("LOCK TABLE signing_keys IN SHARE ROW EXCLUSIVE MODE")
        cursor = await conn.execute(
            "SELECT key_id, public_key, valid_from, valid_to, status FROM signing_keys"
        )
        stored = {str(row["key_id"]): _stored(row) for row in await cursor.fetchall()}

        for record in ring.records():
            kept = stored.get(record.key_id)
            if kept is None:
                continue
            if kept.public_key != record.public_key:
                raise KeyHistoryConflict(
                    f"key {record.key_id} has a different public key in the stored history"
                )
            if kept.status == REVOKED and record.status != REVOKED:
                raise KeyHistoryConflict(
                    f"key {record.key_id} is revoked in the stored history; "
                    "the key file may not bring it back"
                )
            if kept.status == RETIRED and record.status == ACTIVE:
                raise KeyHistoryConflict(
                    f"key {record.key_id} is retired in the stored history; "
                    "the key file may not make it active again"
                )

        active = next((r for r in ring.records() if r.status == ACTIVE), None)
        restored: list[PublicKeyRecord] = []
        for key_id, kept in stored.items():
            if ring.get(key_id) is not None:
                continue
            if kept.status == ACTIVE:
                if active is None:
                    raise KeyHistoryConflict(
                        f"the stored history has active key {key_id}, which the key file lacks"
                    )
                kept = PublicKeyRecord(
                    kept.key_id,
                    kept.public_key,
                    kept.valid_from,
                    max(active.valid_from, kept.valid_from),
                    RETIRED,
                )
            restored.append(kept)

        # Retire first, so that there is never a moment with two active keys.
        ordered = sorted([*restored, *ring.records()], key=lambda r: r.status == ACTIVE)
        for record in ordered:
            await conn.execute(
                """
                INSERT INTO signing_keys
                  (key_id, algorithm, public_key, valid_from, valid_to, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (key_id) DO UPDATE
                  SET valid_to = EXCLUDED.valid_to, status = EXCLUDED.status
                """,
                (
                    record.key_id,
                    ALGORITHM,
                    b64url_encode(record.public_key),
                    record.valid_from,
                    record.valid_to,
                    record.status,
                ),
            )
    for record in restored:
        ring.add(record)
    return restored


def attach_key_history(app: FastAPI, database: Database, ring: KeyRing) -> None:
    """Reconcile at start-up. A conflict stops the service from starting."""

    async def start() -> None:
        await reconcile(database, ring)

    app.router.on_startup.append(start)
