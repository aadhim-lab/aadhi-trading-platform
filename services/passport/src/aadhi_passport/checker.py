"""Checking a record for anybody, with or without an account (ADR 0091).

The service that checks records also signs every decision, so no check may keep it busy. A
thread would not do: a check holds the interpreter, and signing would wait for it. So the
checks run in processes of their own (``worker.py``), one for strangers and one for callers
with a valid token, because a replay checks a record here and must not wait behind strangers.
Each does one check at a time, a few may wait and the rest are told to come back.

Nothing about the file is stored or logged, and the answer never repeats what the record says.
"""

from __future__ import annotations

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Final

from aadhi_sdk.auth import get_principal
from aadhi_sdk.errors import ApiError
from fastapi import Request

from aadhi_passport import worker
from aadhi_passport.service import PassportService

__all__ = ["MAX_ACCOUNT_BYTES", "MAX_STRANGERS", "MAX_STRANGER_BYTES", "Checker", "Lane", "close"]

MAX_ACCOUNT_BYTES: Final = 1024 * 1024
MAX_STRANGER_BYTES: Final = 512 * 1024
"""A record of an order has 12 kB or a little more."""
MAX_STRANGERS: Final = 8
"""One that is checked and seven that wait."""
MAX_WITH_ACCOUNT: Final = 32
RETRY_SECONDS: Final = 5


class Lane:
    """One process that checks, and those who wait for it. It starts with the first check."""

    def __init__(self, *, most: int, limit: int) -> None:
        self._most = most
        self._limit = limit
        self._inside = 0
        self._pool: ProcessPoolExecutor | None = None

    async def check(self, request: Request, keys: dict[str, Any]) -> dict[str, Any]:
        self._full()
        text = await self._read(request)
        self._full()  # others may have come while this file was on its way
        self._inside += 1
        try:
            return await self.run(text, keys)
        except ValueError:
            raise ApiError.validation("The request body is not JSON.") from None
        finally:
            self._inside -= 1

    async def run(self, text: bytes, keys: dict[str, Any]) -> dict[str, Any]:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(
                1, multiprocessing.get_context("spawn"), initializer=worker.settle
            )
        pool = self._pool
        try:
            # The file is checked as received. Parsing it into a model first could change the
            # very bytes whose hashes are being checked.
            future = pool.submit(worker.check, text, keys)
            return await asyncio.wrap_future(future)
        except BrokenProcessPool:
            # The process ended, for example for want of memory. The next check starts another.
            if self._pool is pool:
                self._pool = None
            raise ApiError.dependency_unavailable("Checking records") from None

    async def close(self) -> None:
        """End the process with the service. Whoever still waits gets no answer."""
        pool, self._pool = self._pool, None
        if pool is not None:
            await asyncio.to_thread(pool.shutdown, cancel_futures=True)

    def _full(self) -> None:
        if self._inside >= self._most:
            raise ApiError.rate_limited(RETRY_SECONDS)

    async def _read(self, request: Request) -> bytes:
        """The body, given up as soon as it is too large."""
        parts: list[bytes] = []
        size = 0
        async for part in request.stream():
            size += len(part)
            if size > self._limit:
                raise ApiError.validation("The file is too large to check here.")
            parts.append(part)
        return b"".join(parts)


# For the whole program, so that there are never more than two such processes.
STRANGERS: Final = Lane(most=MAX_STRANGERS, limit=MAX_STRANGER_BYTES)
WITH_ACCOUNT: Final = Lane(most=MAX_WITH_ACCOUNT, limit=MAX_ACCOUNT_BYTES)


async def close() -> None:
    for lane in (STRANGERS, WITH_ACCOUNT):
        await lane.close()


class Checker:
    def __init__(self, service: PassportService) -> None:
        self._service = service

    async def check(self, request: Request) -> dict[str, Any]:
        lane = WITH_ACCOUNT if await _has_account(request) else STRANGERS
        return await lane.check(request, self._service.keys())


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
