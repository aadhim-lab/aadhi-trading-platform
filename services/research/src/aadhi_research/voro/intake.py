"""Every input VORO is given is counted, and so is what became of it (COMP-27.1).

An input is counted as received when it arrives from a caller that may send one, before
anything can refuse it. It then ends as one of four: admitted (a candidate with a decision
of its own), repeated (the same request again), a duplicate of a signal already seen, or
refused, with the reason. So the counts add up, and what is missing was cut off midway.

A request the platform turns away at the door, without a valid sign-in, the right identity
or an idempotency key, is not an input.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, Protocol

from aadhi_sdk.auth import Principal, get_principal
from aadhi_sdk.errors import ApiError
from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

__all__ = ["Count", "Intake", "IntakeStore", "counting_route", "reconcile"]

RECEIVED: Final = "RECEIVED"
ADMITTED: Final = "ADMITTED"
REPEATED: Final = "REPEATED"
DUPLICATE: Final = "DUPLICATE"
REFUSED: Final = "REFUSED"

log = logging.getLogger("aadhi.research.voro.intake")


@dataclass(frozen=True, slots=True)
class Count:
    day: date
    outcome: str
    reason: str
    inputs: int


class IntakeStore(Protocol):
    async def count(self, tenant_id: str, day: date, outcome: str, reason: str = "") -> None: ...

    async def counts(self, tenant_id: str) -> tuple[list[Count], int]:
        """The counts and the number of stored candidates, read at one moment."""
        ...


class Outcome:
    """What the code handling one input says became of it. Admission is counted by the store,
    in the transaction that keeps the candidate."""

    def __init__(self) -> None:
        self.counted: str | None = None
        self.storing = False
        """The candidate is being stored. An error from here on does not say whether it was, so
        it is no refusal: a candidate that was not stored shows as an unfinished input."""


def _reason(exc: BaseException) -> str:
    if isinstance(exc, ApiError):
        return exc.reason_codes[0] if exc.reason_codes else exc.code.value
    return "INTERNAL"


class Intake:
    def __init__(self, store: IntakeStore, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    def today(self) -> date:
        return self._clock().astimezone(UTC).date()

    @asynccontextmanager
    async def input(self, tenant_id: str) -> AsyncIterator[Outcome]:
        """Around the handling of one input. An error that leaves the block is its refusal."""
        await self._store.count(tenant_id, self.today(), RECEIVED)
        outcome = Outcome()
        try:
            yield outcome
        except Exception as exc:
            if not outcome.storing:
                await self._ended(tenant_id, REFUSED, _reason(exc))
            raise
        if outcome.counted is not None:
            await self._ended(tenant_id, outcome.counted)

    async def refuse(self, tenant_id: str, reason: str) -> None:
        """An input that never reached its handler."""
        await self._store.count(tenant_id, self.today(), RECEIVED)
        await self._ended(tenant_id, REFUSED, reason)

    async def _ended(self, tenant_id: str, outcome: str, reason: str = "") -> None:
        try:
            await self._store.count(tenant_id, self.today(), outcome, reason)
        except Exception:
            # The caller still gets the real answer. The input shows as not finished.
            log.exception("the end of an input could not be counted")


def reconcile(counts: list[Count], stored: int, as_of: datetime) -> dict[str, Any]:
    def total(outcome: str) -> int:
        return sum(c.inputs for c in counts if c.outcome == outcome)

    reasons: dict[str, int] = {}
    for count in counts:
        if count.outcome == REFUSED:
            reasons[count.reason] = reasons.get(count.reason, 0) + count.inputs
    received, admitted = total(RECEIVED), total(ADMITTED)
    unfinished = received - admitted - total(REPEATED) - total(DUPLICATE) - total(REFUSED)
    return {
        "since": min((c.day for c in counts), default=None),
        "as_of": as_of,
        "received": received,
        "admitted": admitted,
        "repeated": total(REPEATED),
        "duplicates": total(DUPLICATE),
        "refused": total(REFUSED),
        "refused_by_reason": [
            {"reason": reason, "inputs": inputs} for reason, inputs in sorted(reasons.items())
        ],
        "unfinished": unfinished,
        "candidates_on_record": stored,
        "reconciled": unfinished == 0 and admitted == stored,
        "simulated": True,
    }


def counting_route(intake: Intake, senders: frozenset[str]) -> type[APIRoute]:
    """A route that also counts an input whose content is not what the contract asks for.
    Such a request is answered before any handler sees it."""

    class CountingRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:  # type: ignore[override]
            handle = super().get_route_handler()

            async def counted(request: Request) -> Response:
                try:
                    return await handle(request)
                except RequestValidationError:
                    sender = await _sender(request, senders)
                    if sender is not None:
                        await intake.refuse(sender.tenant_id, "VALIDATION_FAILED")
                    raise

            return counted

    return CountingRoute


async def _sender(request: Request, senders: frozenset[str]) -> Principal | None:
    try:
        principal = await get_principal(request)
    except ApiError:
        return None
    if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(senders):
        return None
    return principal
