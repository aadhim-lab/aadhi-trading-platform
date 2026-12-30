"""Checking a record for anybody, with or without an account (ADR 0091).

The process that checks records also signs every decision, so a stranger must not be able to
keep it busy. Without a valid token a file is small, one is checked at a time, a few may wait
and the rest are told to come back. Callers with a token have none of these limits but the
larger size: a replay checks a record here and must not wait behind strangers.

Every check runs in a thread of its own, so that signing goes on beside it. Nothing about the
file is stored or logged, and the answer never repeats what the record says.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from aadhi_sdk.auth import get_principal
from aadhi_sdk.errors import ApiError
from fastapi import Request

from aadhi_passport.service import PassportService

__all__ = ["MAX_BYTES", "MAX_STRANGERS", "MAX_STRANGER_BYTES", "Checker"]

MAX_BYTES: Final = 5 * 1024 * 1024
MAX_STRANGER_BYTES: Final = 512 * 1024
"""A record of an order has 12 kB or a little more. The worst file of this size takes about 0.2 seconds."""
MAX_STRANGERS: Final = 8
"""One that is checked and seven that wait."""
RETRY_SECONDS: Final = 5


class Checker:
    def __init__(self, service: PassportService) -> None:
        self._service = service
        self._strangers = 0
        self._turn = asyncio.Lock()

    async def check(self, request: Request) -> dict[str, Any]:
        if await _has_account(request):
            return await self._verify(await _read(request, MAX_BYTES))
        if self._strangers >= MAX_STRANGERS:
            raise ApiError.rate_limited(RETRY_SECONDS)
        text = await _read(request, MAX_STRANGER_BYTES)
        # Asked again: others may have come while this file was on its way.
        if self._strangers >= MAX_STRANGERS:
            raise ApiError.rate_limited(RETRY_SECONDS)
        self._strangers += 1
        try:
            async with self._turn:
                return await self._verify(text)
        finally:
            self._strangers -= 1

    async def _verify(self, text: bytes) -> dict[str, Any]:
        # The file is checked as received. Parsing it into a model first could change the
        # very bytes whose hashes are being checked.
        try:
            return await asyncio.to_thread(self._service.verify, text)
        except ValueError:
            raise ApiError.validation("The request body is not JSON.") from None


async def _has_account(request: Request) -> bool:
    """A token that is missing, ended or forged makes the caller a stranger, not an error:
    whoever was signed in yesterday may check a record too."""
    if "authorization" not in request.headers:
        return False
    try:
        await get_principal(request)
    except ApiError:
        return False
    return True


async def _read(request: Request, limit: int) -> bytes:
    """The body, given up as soon as it is larger than ``limit``."""
    parts: list[bytes] = []
    size = 0
    async for part in request.stream():
        size += len(part)
        if size > limit:
            raise ApiError.validation("The file is too large to check here.")
        parts.append(part)
    return b"".join(parts)
