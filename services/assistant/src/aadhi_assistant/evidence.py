"""Reading the records an agent works from.

Every read is a GET of a contract operation, made with the caller's own token, so an agent
sees exactly what the person asking may see and nothing else. ``READS`` is the complete
list; ``Reader`` refuses any operation that is not on it, is not a GET or is internal.
There is no other way out of this service to the rest of the platform.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from aadhi_contracts import operations
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError

from aadhi_assistant.guard import Source, screen

__all__ = ["READS", "Evidence", "Reader", "clients_from_env"]

READS: Final = frozenset(
    {
        "getAccount", "getRiskPolicy", "listHalts", "listRiskEvents", "listOrders",
        "getPortfolio", "getDecisionTimeline", "getInstrument", "listOpportunities",
        # Only for the next steps (``next_steps``). No agent has them.
        "listAccounts", "getRiskStatus", "getRiskPauses", "listBots", "listMandates",
        "listGuidedStarts",
    }
)  # fmt: skip
_BY_ID = {operation.operation_id: operation for operation in operations.OPERATIONS}
for _name in READS:
    _operation = _BY_ID[_name]
    if _operation.method != "GET" or _operation.internal or _operation.owner == "assistant":
        raise RuntimeError(f"{_name} is not a public read of another service")

Field = tuple[str, str, bool]
"""(name, value, is free text a person typed)."""


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def clients_from_env() -> dict[str, httpx.AsyncClient]:
    """One client per service this one reads, at ``AADHI_<SERVICE>_URL`` or the service's
    name on the private network."""
    owners = sorted({_BY_ID[name].owner for name in READS})
    clients = {}
    for owner in owners:
        default = f"http://{owner}:8000"
        url = os.environ.get(f"AADHI_{owner.upper()}_URL", "").strip()
        if owner == "data":
            url = url or os.environ.get("AADHI_DATA_SERVICE_URL", "").strip()
        clients[owner] = httpx.AsyncClient(base_url=url or default, timeout=5.0)
    return clients


@dataclass(slots=True)
class Evidence:
    """What one run collected."""

    clock: Callable[[], datetime]
    sources: list[Source] = field(default_factory=list)
    absences: list[dict[str, str]] = field(default_factory=list)
    text_withheld: bool = False
    account_scope: str | None = None
    """The account the subject belongs to, when it belongs to one."""

    def add(
        self,
        operation: str,
        title: str,
        link: str,
        record: Any,
        fields: list[Field],
        *,
        candidate_id: str | None = None,
    ) -> Source:
        kept, withheld = screen(fields)
        self.text_withheld = self.text_withheld or withheld
        source = Source(
            source_id=f"S{len(self.sources) + 1}",
            operation=operation,
            title=title[:200],
            link=link,
            record_sha256=sha256_hex(record),
            fetched_at=_stamp(self.clock()),
            fields=kept,
            text_withheld=withheld,
            candidate_id=candidate_id,
        )
        self.sources.append(source)
        return source

    def absent(self, operation: str, reason: str = "NOT_YET_AVAILABLE") -> None:
        self.absences.append({"operation": operation, "reason": reason})


class Reader:
    """GETs a listed operation as the caller."""

    def __init__(self, clients: Mapping[str, httpx.AsyncClient], authorization: str) -> None:
        self._clients = clients
        self._headers = {"Authorization": authorization}

    @staticmethod
    def link(operation_id: str, **path: str) -> str:
        return _BY_ID[operation_id].path.format(**path)

    async def get(
        self,
        operation_id: str,
        *,
        what: str,
        params: Mapping[str, str] | None = None,
        required: bool = False,
        **path: str,
    ) -> Any:
        """The record, or None when it cannot be read and is not ``required``. A refusal
        is passed on as it is: what the person may not see, the agent may not see."""
        if operation_id not in READS:
            raise RuntimeError(f"{operation_id} is not a read this service may make")
        operation = _BY_ID[operation_id]
        try:
            response = await self._clients[operation.owner].get(
                operation.path.format(**path), params=params, headers=self._headers
            )
        except httpx.HTTPError:
            if required:
                raise ApiError.dependency_unavailable(f"The {operation.owner} service") from None
            return None
        if response.status_code == 200:
            return response.json()
        if response.status_code == 401:
            raise ApiError.unauthenticated()
        if response.status_code == 403:
            raise ApiError.forbidden()
        if response.status_code == 404 and required:
            raise ApiError.not_found(what)
        if required:
            raise ApiError.dependency_unavailable(f"The {operation.owner} service")
        return None

    async def look(
        self, operation_id: str, *, params: Mapping[str, str] | None = None, **path: str
    ) -> tuple[bool, Any]:
        """Whether the operation answered, and its record: None when there is none. What the
        person may not read counts as not answered, so nothing is concluded from it."""
        if operation_id not in READS:
            raise RuntimeError(f"{operation_id} is not a read this service may make")
        operation = _BY_ID[operation_id]
        try:
            response = await self._clients[operation.owner].get(
                operation.path.format(**path), params=params, headers=self._headers
            )
        except httpx.HTTPError:
            return False, None
        if response.status_code == 401:
            raise ApiError.unauthenticated()
        if response.status_code == 200:
            return True, response.json()
        return response.status_code == 404, None


def money(value: Mapping[str, Any] | None) -> str:
    return f"{value['amount']} {value['currency']}" if value else ""


def scalars(record: Mapping[str, Any], names: tuple[str, ...]) -> list[Field]:
    """The named values of a record that are present, as text. Money is "amount currency",
    a list is its items joined."""
    fields: list[Field] = []
    for name in names:
        value = record.get(name)
        if value is None or value == [] or value == "":
            continue
        if isinstance(value, Mapping) and "amount" in value and "currency" in value:
            text = money(value)
        elif isinstance(value, bool):
            text = "yes" if value else "no"
        elif isinstance(value, list | tuple):
            text = ", ".join(str(item) for item in value if not isinstance(item, Mapping | list))
        elif isinstance(value, Mapping):
            continue
        else:
            text = str(value)
        if text:
            fields.append((name, text, False))
    return fields
