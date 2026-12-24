"""Live updates: telling open apps what to fetch again (ADR 0027).

A connection carries hints, never data: "orders of this account changed". The app then asks
the API as usual, so every permission check stays where it is and a lost hint costs a moment
of delay, not a wrong number.

Hints travel through PostgreSQL's NOTIFY. They leave when the transaction that caused them
commits, and reach every process of this service that holds connections.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, NamedTuple

import psycopg
from aadhi_contracts import models
from aadhi_contracts.base import ContractModel
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from aadhi_control import identity, policy
from aadhi_control.context import load_session, now_utc

__all__ = ["SOURCES", "Hub", "hint", "hints_of"]

log = logging.getLogger("aadhi.control.stream")
CHANNEL: Final = "aadhi_stream"
T = models.StreamTopic

SOURCES: Final = {
    "order.state/v1": "oms",
    "trade.fill/v1": "oms",
    "bot.state/v1": "oms",
    "ledger.posted/v1": "ledger",
    "risk.decision/v1": "risk",
    "risk.halt/v1": "risk",
    "risk.limit/v1": "risk",
    "market.alert.triggered/v1": "data",
    "market.alert.expired/v1": "data",
    "backtest.completed/v1": "research",
    "import.applied/v1": "ingress",
}
"""Every event this service takes, and the service that publishes each. The last two are only
counted (see ``usage``)."""

CLOSE_ENDED: Final = 4401
CLOSE_TOO_MANY: Final = 4429
CLOSE_NO_INPUT: Final = 1003
CLOSE_TRY_LATER: Final = 1013


class Hint(NamedTuple):
    """What changed, and who may hear of it."""

    topic: models.StreamTopic
    account_id: str | None = None
    """People who may see this account. None for the whole workspace."""
    user_id: str | None = None
    """This person only."""


def hints_of(payload: ContractModel) -> list[Hint]:
    """What an event changed, as topics and the account concerned."""
    match payload:
        case models.Order():
            return [Hint(T.orders, payload.account_id)]
        case models.Fill():
            return [Hint(T.fills, payload.account_id)]
        case models.Bot():
            return [Hint(T.bots, payload.account_id)]
        case models.PostingGroup():
            return [Hint(T.portfolio, payload.account_id)]
        case models.RiskDecision():
            return [Hint(T.risk, payload.account_id)]
        case models.Halt():
            account = payload.scope_id if payload.scope is models.HaltScope.ACCOUNT else None
            return [Hint(T.risk, account)]
        case models.PriceAlert():
            return [Hint(T.alerts, user_id=payload.user_id)]
    return []


async def hint(conn: Connection, tenant_id: str, hints: Iterable[Hint]) -> None:
    """Send hints when the caller's transaction commits. Repeats are sent once."""
    for found in dict.fromkeys(hints):
        await conn.execute(
            "SELECT pg_notify(%s, %s)",
            [
                CHANNEL,
                json.dumps({"tenant_id": tenant_id} | found._asdict()),
            ],
        )


@dataclass(eq=False, slots=True)
class Client:
    """One open connection and what its person may hear about."""

    socket: WebSocket
    tenant_id: str
    user_id: str
    session_id: str
    sees_all: bool = False
    accounts: frozenset[str] = frozenset()
    ready: bool = False
    pending: dict[Hint, None] = field(default_factory=dict)
    recheck: bool = False
    close_code: int | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)

    def may_hear(self, hint: Hint) -> bool:
        if hint.user_id is not None:
            return hint.user_id == self.user_id
        return hint.account_id is None or self.sees_all or hint.account_id in self.accounts


class Hub:
    """The open connections of this process and the one database connection that listens."""

    def __init__(
        self,
        database: Database,
        dsn: str,
        *,
        heartbeat_seconds: float = 20.0,
        gather_seconds: float = 0.25,
        send_timeout_seconds: float = 10.0,
        per_person: int = 10,
        total: int = 2000,
    ) -> None:
        self._db = database
        self._dsn = dsn
        self.heartbeat_seconds = heartbeat_seconds
        self.gather_seconds = gather_seconds
        self.send_timeout_seconds = send_timeout_seconds
        self.per_person = per_person
        self.total = total
        self._clients: set[Client] = set()
        self._listening = False
        self._task: asyncio.Task[None] | None = None

    # Listening ---------------------------------------------------------------------------

    async def start(self) -> None:
        self._task = asyncio.create_task(self._listen_forever())

    async def stop(self) -> None:
        for client in self._clients:
            client.close_code = CLOSE_TRY_LATER
            client.wake.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _listen_forever(self) -> None:
        while True:
            try:
                await self._listen()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("live updates are interrupted; trying again", exc_info=True)
            self._listening = False
            await asyncio.sleep(1.0)

    async def _listen(self) -> None:
        async with await psycopg.AsyncConnection.connect(
            self._dsn, autocommit=True, connect_timeout=5, application_name="control-stream",
            keepalives_idle=15, keepalives_interval=5, keepalives_count=3,
        ) as conn:  # fmt: skip
            await conn.execute("LISTEN aadhi_stream")
            self._listening = True
            for client in self._clients:
                # Hints may have been missed: everyone is told to fetch everything again.
                client.ready = False
                client.wake.set()
            async for notice in conn.notifies():
                try:
                    self._hear(json.loads(notice.payload))
                except (KeyError, TypeError, ValueError):
                    log.warning("a notice for live updates was not understood")

    def _hear(self, notice: dict[str, str | None]) -> None:
        tenant_id = notice["tenant_id"]
        about = [client for client in self._clients if client.tenant_id == tenant_id]
        if "access_of" in notice:
            for client in about:
                if client.user_id == notice["access_of"]:
                    client.recheck = True
                    client.wake.set()
            return
        found = Hint(T(str(notice["topic"])), notice["account_id"], notice["user_id"])
        for client in about:
            # What a person may hear is decided when it is sent, after any recheck.
            client.pending[found] = None
            client.wake.set()

    # Connections -------------------------------------------------------------------------

    async def _allowed(self, client: Client) -> bool:
        """Read again whether the session is alive and which accounts the person may see."""
        async with self._db.tenant(client.tenant_id) as conn:
            session = await load_session(conn, client.session_id)
            member = await identity.load_member(conn, client.user_id)
        if session is None or member is None:
            return False
        client.sees_all = bool(policy.ACCOUNT_OVERSEERS.intersection(member.roles))
        client.accounts = frozenset(member.account_ids)
        return True

    async def serve(self, socket: WebSocket, tenant_id: str, user_id: str, session_id: str) -> None:
        """Run one accepted connection until either side ends it."""
        client = Client(socket, tenant_id, user_id, session_id)
        mine = sum(1 for other in self._clients if other.user_id == user_id)
        if mine >= self.per_person or len(self._clients) >= self.total:
            await _close(socket, CLOSE_TOO_MANY)
            return
        self._clients.add(client)
        reader = asyncio.create_task(self._read(client))
        try:
            await self._write(client)
        except ApiError:
            await _close(socket, CLOSE_TRY_LATER)  # the database is away
        except (WebSocketDisconnect, RuntimeError, TimeoutError, OSError):
            pass  # the other side is gone or does not read
        finally:
            self._clients.discard(client)
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def _read(self, client: Client) -> None:
        """Notices when the client leaves. It has nothing to say, so any message ends it."""
        message = await client.socket.receive()
        client.close_code = (
            CLOSE_NO_INPUT if message["type"] == "websocket.receive" else client.close_code or 1000
        )
        client.wake.set()

    async def _write(self, client: Client) -> None:
        client.recheck = True
        while True:
            if client.close_code is None and client.recheck:
                client.recheck = False
                if not await self._allowed(client):
                    client.close_code = CLOSE_ENDED
            if client.close_code is not None:
                await _close(client.socket, client.close_code)
                return
            if self._listening and not client.ready:
                client.ready = True
                client.pending.clear()
                await self._send(client, models.StreamMessageKind.READY)
            pending = list(client.pending)
            client.pending.clear()
            for found in pending:
                if client.ready and client.may_hear(found):
                    await self._send(client, models.StreamMessageKind.CHANGED, found)
            if pending:
                # Gather what follows, so a burst becomes one hint per topic and account.
                await asyncio.sleep(self.gather_seconds)
            try:
                async with asyncio.timeout(self.heartbeat_seconds):
                    await client.wake.wait()
            except TimeoutError:
                client.recheck = True
                if client.ready:
                    await self._send(client, models.StreamMessageKind.HEARTBEAT)
            client.wake.clear()

    async def _send(
        self,
        client: Client,
        kind: models.StreamMessageKind,
        about: Hint | None = None,
    ) -> None:
        message = models.StreamMessage(
            kind=kind,
            topic=about.topic if about else None,
            account_id=about.account_id if about else None,
            at=now_utc(),
            simulated=True,
        )
        async with asyncio.timeout(self.send_timeout_seconds):
            await client.socket.send_text(message.model_dump_json())


async def _close(socket: WebSocket, code: int) -> None:
    if socket.client_state is WebSocketState.CONNECTED:
        with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
            await socket.close(code)
