"""Storing and replaying the result of a change (ADR 0008).

Every change carries an ``Idempotency-Key``. The same key with the same request returns the
original result without doing the work twice; the same key with a different request is a
conflict. The record is written in the same transaction as the change, so there is no window
in which the work is done but not remembered.

    async with db.tenant(principal.tenant_id) as conn:
        replay = await idempotency.begin(conn, principal.tenant_id, key, "createOrder", body)
        if replay is not None:
            return replay.response()
        order = ...  # do the work on ``conn``
        return await idempotency.complete(conn, principal.tenant_id, key, 201, order)

Two requests with the same key at the same time: the second waits for the first transaction
and then gets its stored result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from aadhi_contracts.base import ContractModel
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from psycopg.types.json import Jsonb

from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError

__all__ = ["Replay", "begin", "complete", "key_of"]


@dataclass(frozen=True, slots=True)
class Replay:
    """The stored result of an earlier request with the same key."""

    status: int
    body: Any

    def response(self) -> Response:
        if self.body is None:
            return Response(status_code=self.status, headers={"Idempotent-Replay": "true"})
        return JSONResponse(
            self.body, status_code=self.status, headers={"Idempotent-Replay": "true"}
        )


def key_of(request: Request) -> str:
    """The request's idempotency key. The service factory already refused a missing one."""
    key = request.headers.get("idempotency-key")
    if not key:
        raise ApiError.idempotency_key_required()
    return key


def _wire(value: Any) -> Any:
    if isinstance(value, ContractModel):
        return value.to_wire()
    return value


async def begin(
    conn: Connection, tenant_id: str, key: str, operation: str, request: Any
) -> Replay | None:
    """Claim ``key`` for this request. Returns the stored result if it was used before."""
    # Hash the request as it was sent: parse the JSON text so numbers stay exact.
    wire = json.loads(json.dumps(_wire(request)), parse_float=str)
    request_hash = sha256_hex({"operation": operation, "request": wire})
    inserted = await (
        await conn.execute(
            """
            INSERT INTO idempotency_keys (tenant_id, idempotency_key, operation, request_hash)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
            RETURNING 1
            """,
            [tenant_id, key, operation, request_hash],
        )
    ).fetchone()
    if inserted is not None:
        return None
    row = await (
        await conn.execute(
            """
            SELECT operation, request_hash, response_status, response_body
            FROM idempotency_keys WHERE tenant_id = %s AND idempotency_key = %s
            """,
            [tenant_id, key],
        )
    ).fetchone()
    if (
        row is None
        or row["operation"] != operation
        or row["request_hash"] != request_hash
        or row["response_status"] is None
    ):
        raise ApiError.idempotency_conflict()
    return Replay(status=int(row["response_status"]), body=row["response_body"])


async def complete(
    conn: Connection, tenant_id: str, key: str, status: int, body: Any = None
) -> Response:
    """Remember the result for ``key`` and build the response."""
    wire = _wire(body)
    await conn.execute(
        """
        UPDATE idempotency_keys SET response_status = %s, response_body = %s
        WHERE tenant_id = %s AND idempotency_key = %s
        """,
        [status, None if wire is None else Jsonb(wire), tenant_id, key],
    )
    if wire is None:
        return Response(status_code=status)
    return JSONResponse(wire, status_code=status)
