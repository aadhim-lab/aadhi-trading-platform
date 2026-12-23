"""Opening the live connection (ADR 0027)."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlsplit

from aadhi_contracts import models
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi import APIRouter, WebSocket

from aadhi_control import stream
from aadhi_control.context import Control, ControlDep, CurrentCaller, load_session, now_utc
from aadhi_control.security import new_opaque_token, parse_opaque_token

router = APIRouter()

TICKET_KIND = "st1"
TICKET_LIFETIME = timedelta(seconds=30)
TICKET_PATH = "/v1/stream/tickets"


@router.post(TICKET_PATH, status_code=201, response_model=models.StreamTicket)
async def create_stream_ticket(caller: CurrentCaller, control: ControlDep) -> models.StreamTicket:
    """A browser cannot send a token when it opens a WebSocket. It sends this instead, which
    is worthless after one use or thirty seconds."""
    ticket_id = new_id("stream_ticket")
    ticket, secret_hash = new_opaque_token(TICKET_KIND, caller.tenant_id, ticket_id)
    expires_at = now_utc() + TICKET_LIFETIME
    async with control.db.tenant(caller.tenant_id) as conn:
        await conn.execute("DELETE FROM stream_tickets WHERE expires_at < now()")
        await conn.execute(
            "INSERT INTO stream_tickets (ticket_id, tenant_id, session_id, secret_hash, expires_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            [ticket_id, caller.tenant_id, caller.session_id, secret_hash, expires_at],
        )
    return models.StreamTicket(ticket=ticket, expires_at=expires_at)


async def _redeem(control: Control, ticket: str) -> tuple[str, str, str] | None:
    """(tenant, user, session) of a ticket that is used now for the first time."""
    parsed = parse_opaque_token(ticket, TICKET_KIND)
    if parsed is None:
        return None
    async with control.db.tenant(parsed.tenant_id) as conn:
        row = await (
            await conn.execute(
                "DELETE FROM stream_tickets WHERE ticket_id = %s AND secret_hash = %s "
                "RETURNING session_id, expires_at",
                [parsed.record_id, parsed.secret_hash],
            )
        ).fetchone()
        if row is None or row["expires_at"] <= now_utc():
            return None
        session = await load_session(conn, row["session_id"])
    if session is None:
        return None
    return parsed.tenant_id, session["user_id"], session["session_id"]


def _origin_allowed(socket: WebSocket, control: Control) -> bool:
    """A page may open the connection only from the site's own address. Apps send no origin."""
    origin = socket.headers.get("origin")
    if origin is None:
        return True
    parts = urlsplit(origin)
    if control.settings.environment in {"development", "test"} and parts.hostname == "localhost":
        return True
    return parts.scheme == "https" and parts.netloc == socket.headers.get("host")


@router.websocket("/v1/stream")
async def open_stream(socket: WebSocket, ticket: str = "") -> None:
    control: Control = socket.app.state.control
    hub: stream.Hub | None = socket.app.state.stream
    if hub is None or not _origin_allowed(socket, control):
        await socket.close(1008)  # before accepting: the client sees 403
        return
    await socket.accept()
    try:
        who = await _redeem(control, ticket)
    except ApiError:
        await socket.close(stream.CLOSE_TRY_LATER)
        return
    if who is None:
        await socket.close(stream.CLOSE_ENDED)
        return
    await hub.serve(socket, *who)
