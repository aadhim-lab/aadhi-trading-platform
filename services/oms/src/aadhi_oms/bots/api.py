"""The bot endpoints of ``packages/contracts/openapi/oms.yaml``. The tenant always comes
from the verified token."""

from __future__ import annotations

import base64
from typing import Annotated, Literal

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import APIRouter, Depends, Path, Query, Request, Response

from aadhi_oms.bots import track
from aadhi_oms.bots.core import Bots

__all__ = ["router"]

router = APIRouter()
SIMULATED = {"X-Aadhi-Simulated": "true"}
IdStr = Annotated[str, Path(pattern=ID_PATTERN.pattern)]


def _bots(request: Request) -> Bots:
    bots: Bots | None = getattr(request.app.state, "bots", None)
    if bots is None:
        raise ApiError.dependency_unavailable("The bot runtime")
    return bots


BotsDep = Annotated[Bots, Depends(_bots)]


def _answer(
    bot: models.Bot | models.BotPage | models.BotTrackRecord, status: int = 200
) -> Response:
    return Response(bot.model_dump_json(), status_code=status, media_type="application/json", headers=SIMULATED)  # fmt: skip


def _cursor(value: str | None) -> str | None:
    if not value:
        return None
    try:
        text = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError.validation("The cursor is not valid.") from exc
    if not ID_PATTERN.match(text):
        raise ApiError.validation("The cursor is not valid.")
    return text


@router.get("/v1/bots", response_model=models.BotPage, operation_id="listBots")
async def list_bots(
    principal: CurrentPrincipal,
    bots: BotsDep,
    account_id: Annotated[str | None, Query(pattern=ID_PATTERN.pattern)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Response:
    items, following = await bots.listing(principal, account_id, _cursor(cursor), limit)
    token = base64.urlsafe_b64encode(following.encode()).decode().rstrip("=") if following else None
    return _answer(models.BotPage(items=items, next_cursor=token))


@router.get("/v1/bot-track-record", response_model=models.BotTrackRecord, operation_id="getBotTrackRecord")  # fmt: skip
async def get_bot_track_record(
    principal: CurrentPrincipal,
    bots: BotsDep,
    account_id: Annotated[str | None, Query(pattern=ID_PATTERN.pattern)] = None,
) -> Response:
    return _answer(await track.record(bots, principal, account_id))


@router.post("/v1/bots", status_code=201, response_model=models.Bot, operation_id="createBot")
async def create_bot(body: models.BotCreate, request: Request, principal: CurrentPrincipal, bots: BotsDep) -> Response:  # fmt: skip
    bot, _ = await bots.create(principal, body, request.headers["idempotency-key"])
    return _answer(bot, 201)


@router.get("/v1/bots/{bot_id}", response_model=models.Bot, operation_id="getBot")
async def get_bot(bot_id: IdStr, principal: CurrentPrincipal, bots: BotsDep) -> Response:
    return _answer(await bots.get(principal, bot_id))


@router.post("/v1/bots/{bot_id}/{action}", response_model=models.Bot, operation_id="controlBot")
async def control_bot(
    bot_id: IdStr,
    action: Literal["start", "pause", "resume", "stop"],
    principal: CurrentPrincipal,
    bots: BotsDep,
) -> Response:
    return _answer(await bots.control(principal, bot_id, action))
