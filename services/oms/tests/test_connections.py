"""The connections to the services every order needs: kept, renewed, and nothing sent twice."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from aadhi_oms.orders import ports as oms_ports
from aadhi_risk import ports as risk_ports

pytestmark = pytest.mark.req("V3-17.06", "V3-17.07")


class Tokens:
    """A new token for every request, as after one has expired."""

    def __init__(self) -> None:
        self.given = 0

    async def token_for(self, tenant_id: str) -> str:
        self.given += 1
        return f"token-{self.given}"


class Other:
    """Another service, down to its connections."""

    def __init__(self) -> None:
        self.connections: list[asyncio.StreamWriter] = []
        self.tokens: list[str] = []
        self.silent = False
        """Take the request and hang up without an answer."""
        self.address = ""

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections.append(writer)
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                fields = dict(
                    line.split(": ", 1) for line in head.decode().lower().split("\r\n")[1:] if line
                )
                await reader.readexactly(int(fields.get("content-length", "0")))
                self.tokens.append(fields["authorization"].removeprefix("bearer "))
                if self.silent:
                    break
                body = json.dumps(SIGNED | {"events": [SIGNED]}).encode()
                writer.write(b"HTTP/1.1 201 Created\r\ncontent-type: application/json\r\n")
                writer.write(f"content-length: {len(body)}\r\n\r\n".encode() + body)
        except asyncio.IncompleteReadError:
            pass
        writer.close()


@asynccontextmanager
async def other() -> AsyncIterator[Other]:
    service = Other()
    server = await asyncio.start_server(service.serve, "127.0.0.1", 0)
    service.address = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        yield service
    finally:
        server.close()


EVENT: dict[str, Any] = {"decision_id": "d", "event_type": "FILL", "payload": {}}
BATCH: dict[str, Any] = {"decision_id": "d", "events": [("RISK_DECIDED", {})]}
SIGNED = {"decision_id": "d", "event_type": "RISK_DECIDED", "signature": "s", "event_hash": "h"}


def as_risk(address: str) -> Any:
    port = risk_ports.HttpDecisionRecord(address, Tokens())  # type: ignore[arg-type]
    return port, lambda now: port.append("t", **BATCH, event_time=now, idempotency_key="k")


def as_order_manager(address: str) -> Any:
    port = oms_ports.HttpPassport(address, Tokens())
    return port, lambda now: port.append("t", **EVENT, event_time=now, key="k")


both = pytest.mark.parametrize(
    ("asker", "unavailable"),
    [(as_risk, risk_ports.Unavailable), (as_order_manager, oms_ports.Unavailable)],
    ids=["risk", "oms"],
)


@both
async def test_one_connection_serves_many_requests_each_with_its_own_token(
    asker: Callable[[str], Any], unavailable: type[Exception]
) -> None:
    async with other() as service:
        port, ask = asker(service.address)
        for _ in range(5):
            await ask(datetime.now(UTC))
        await port.close()
        assert len(service.connections) == 1
        assert service.tokens == [f"token-{n}" for n in range(1, 6)]


@both
async def test_a_connection_closed_while_idle_is_replaced_and_is_no_refusal(
    asker: Callable[[str], Any], unavailable: type[Exception]
) -> None:
    async with other() as service:
        port, ask = asker(service.address)
        await ask(datetime.now(UTC))
        service.connections[0].close()  # the other service starts again
        await asyncio.sleep(0.05)
        await ask(datetime.now(UTC))
        await port.close()
        assert len(service.connections) == 2 and len(service.tokens) == 2


@both
async def test_a_request_without_an_answer_is_not_sent_again(
    asker: Callable[[str], Any], unavailable: type[Exception]
) -> None:
    async with other() as service:
        port, ask = asker(service.address)
        await ask(datetime.now(UTC))
        service.silent = True
        with pytest.raises(unavailable):
            await ask(datetime.now(UTC))
        await port.close()
        assert len(service.tokens) == 2, "whether it was carried out is not known"
