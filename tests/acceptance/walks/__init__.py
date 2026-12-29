"""What a busy organisation does, one file per area.

``Workspace.exercise`` runs every file in this folder, so a new area or service adds a file
and edits none. Each file has a ``walk`` that uses its operations once, successfully, and a
``WALK`` that says when it runs and what the isolation tests (AT-01) should expect of its
operations. The tests fail while an implemented operation is in no walk.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Awaitable, Callable, Mapping, Set
from dataclasses import dataclass, field, fields
from functools import cache
from typing import TYPE_CHECKING

from aadhi_contracts import models, operations

if TYPE_CHECKING:
    from .._platform import Workspace


@dataclass(frozen=True)
class Rules:
    """What AT-01 expects of operations, by operation ID. An operation that is named in none
    of these is refused to a researcher and to everybody outside the workspace."""

    everyone: Set[str] = frozenset()
    """Open to every signed-in person: about oneself, about nothing anyone in the workspace
    may not know, or a list filtered to what the person may see. Naming one is a decision."""
    lacks: Mapping[str, models.Role] = field(default_factory=dict)
    """A role that lacks the permission, where a researcher has it."""
    keeps_own_copy: Set[str] = frozenset()
    """Stores something in the caller's own workspace under an ID the caller typed. An ID of
    another workspace is then only a name that matches nothing."""
    carries_tenant: Set[str] = frozenset()
    """The message names a tenant, which must be the caller's."""
    risk_answers: Set[str] = frozenset()
    """Answers in the caller's own workspace, and the answer about foreign IDs is no."""
    empty_for_services: Set[str] = frozenset()
    """A service may ask about any account of its tenant and gets nothing for a foreign one."""
    stateless: Set[str] = frozenset()
    """Checks a document the caller already holds. It reads no stored data."""
    own_code: Set[str] = frozenset()
    """Open to every signed-in person with the code that was sent to them alone. The code of
    somebody else is refused as a wrong one."""


@dataclass(frozen=True, kw_only=True)
class Walk(Rules):
    order: int
    """When it runs. Walks with the same number run by file name."""
    run: Callable[[Workspace], Awaitable[None]]


@cache
def every() -> tuple[Walk, ...]:
    """The walks in the order they run."""
    found = []
    for module in pkgutil.iter_modules(__path__):
        walk = importlib.import_module(f"{__name__}.{module.name}").WALK
        found.append((walk.order, module.name, walk))
    return tuple(walk for _, _, walk in sorted(found, key=lambda entry: entry[:2]))


@cache
def rules() -> Rules:
    """The rules of every walk together."""
    known = {operation.operation_id for operation in operations.OPERATIONS}
    together: dict[str, dict[str, object]] = {}
    for rule in fields(Rules):
        entries: dict[str, object] = {}
        for walk in every():
            named = getattr(walk, rule.name)
            entries |= dict(named) if isinstance(named, Mapping) else dict.fromkeys(named)
        assert entries.keys() <= known, f"{rule.name}: {entries.keys() - known} is no operation"
        together[rule.name] = entries
    lacks = together.pop("lacks")
    return Rules(lacks=lacks, **{name: frozenset(ids) for name, ids in together.items()})  # type: ignore[arg-type]
