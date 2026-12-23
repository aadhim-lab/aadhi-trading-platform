"""The public key history, kept in the database as well as in the key file.

A Passport is verified with the public key that signed it. If the only copy of that key
were the key file, losing or replacing the file would leave every earlier Passport
unverifiable. So at start-up the service writes the public half of every key in its file
to ``passport.signing_keys``, which is backed up with the rest of the evidence, and reads
back any key the file no longer lists.

A rotation takes effect when the service restarts with the new file, so that is when the
old key's period ends, and the store keeps that moment. From then on the store refuses
events signed with the old key, so an instance still running with the old file cannot
write a Passport that would never verify.

The two must agree. A key ID with a different public key, or a revoked key that the file
calls usable, is a conflict: the service refuses to start rather than sign under a history
it cannot trust. Private keys are never written here.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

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


HANDOVER_MARGIN = timedelta(seconds=5)
"""Added to the end of a key retired at start-up, for small differences between the clocks
of two instances. The key cannot sign in that time: the store already refuses it."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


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


async def reconcile(
    database: Database, ring: KeyRing, *, clock: Callable[[], datetime] = _utc_now
) -> list[PublicKeyRecord]:
    """Bring ``ring`` (from the key file) and the stored history into agreement.

    Every key of the file is stored. A stored key the file does not list is added to
    ``ring``. Returns the keys that were added to ``ring``. Raises ``KeyHistoryConflict``
    and changes nothing when the two disagree.

    A key that was still active in the store and is not active in the file is retired
    here, and this is where its period ends: now, not when the file was rewritten. Another
    instance may have signed with it until this moment. The row is locked first, which
    waits for any event being written under that key, and from then on the store refuses
    events signed with it. The end kept in the store is the one ``ring`` then uses.
    """
    async with database.no_tenant() as conn:
        # One service instance reconciles at a time.
        await conn.execute("LOCK TABLE signing_keys IN SHARE ROW EXCLUSIVE MODE")
        cursor = await conn.execute(
            "SELECT key_id, public_key, valid_from, valid_to, status FROM signing_keys FOR UPDATE"
        )
        stored = {str(row["key_id"]): _stored(row) for row in await cursor.fetchall()}
        ended_now = clock() + HANDOVER_MARGIN  # taken after the lock, see above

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

        has_active = any(r.status == ACTIVE for r in ring.records())
        ends: dict[str, datetime] = {}
        for record in ring.records():
            kept = stored.get(record.key_id)
            if record.status == ACTIVE or record.valid_to is None:
                continue
            if kept is None:
                continue
            if kept.status == ACTIVE:
                ends[record.key_id] = max(record.valid_to, ended_now)
            elif kept.valid_to is not None:
                ends[record.key_id] = max(record.valid_to, kept.valid_to)

        restored: list[PublicKeyRecord] = []
        for key_id, kept in stored.items():
            if ring.get(key_id) is not None:
                continue
            if kept.status == ACTIVE:
                if not has_active:
                    raise KeyHistoryConflict(
                        f"the stored history has active key {key_id}, which the key file lacks"
                    )
                kept = PublicKeyRecord(
                    kept.key_id, kept.public_key, kept.valid_from, ended_now, RETIRED
                )
            restored.append(kept)

        for key_id, valid_to in ends.items():
            ring.end(key_id, valid_to)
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
