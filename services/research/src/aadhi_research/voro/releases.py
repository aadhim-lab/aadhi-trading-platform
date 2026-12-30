"""Governed changes of the cost model VORO prices with (Version 3.0 section 31.2).

A cost schedule version is written, reviewed and released in code (``costs.SCHEDULES``).
Releasing it does not make VORO use it. A version starts pricing only through the steps
here, each one a person's act and each one signed by the Passport service into the
change's own record:

1. PROPOSED. A person names an approved calibration and the version to move to. The two
   versions are compared on a holdout: executed orders from after the calibration's window,
   which the calibration never saw. The proposal is refused unless the new version's
   expected explicit costs are closer to what those orders cost.
2. CANARY. A second person promotes it, naming a share of 1 to 50 percent. That share of
   candidates is priced with the new version, the rest with the old. Which one priced a
   candidate is fixed by the candidate's request key and recorded on it.
3. ACTIVE. After the canary has run for at least ``MIN_CANARY`` a person completes it.
4. ROLLED_BACK, at any time after promotion, by one person and at once: pricing returns to
   the version before.

Nothing here runs by itself. No service can take a step, nothing is promoted on a timer or
on a measurement, and no strategy or model changes what it is priced with.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Final, Protocol

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi import APIRouter, Path

from aadhi_research.voro import learning
from aadhi_research.voro.calibration import CalibrationStore
from aadhi_research.voro.context import rounded_text
from aadhi_research.voro.costs import Schedule, ScheduleBook
from aadhi_research.voro.learning import Cohort, Observation
from aadhi_research.voro.ports import PassportUnavailable

__all__ = [
    "MIN_CANARY",
    "MIN_HOLDOUT",
    "RULES",
    "STATEMENT",
    "InMemoryReleaseStore",
    "OpenChangeExists",
    "PostgresReleaseStore",
    "ReleaseService",
    "ReleaseStore",
    "build_router",
    "canary_bucket",
    "holdout",
    "priced_with",
]

R = models.Role
RULES: Final = "model-change@1"
MODEL: Final = "COST_SCHEDULE"
MIN_HOLDOUT: Final = 30
"""Fewer held-out orders with recorded costs than this prove nothing."""
MIN_CANARY: Final = timedelta(hours=24)
_READERS: Final = frozenset(
    {R.RESEARCHER, R.PORTFOLIO_MANAGER, R.RISK_OFFICER, R.COMPLIANCE_OFFICER, R.TENANT_ADMIN}
)
_PROPOSERS: Final = frozenset({R.RESEARCHER, R.RISK_OFFICER, R.TENANT_ADMIN})
_DECIDERS: Final = frozenset({R.RISK_OFFICER, R.TENANT_ADMIN})
_IN_FORCE: Final = ("CANARY", "ACTIVE")
_BPS: Final = Decimal(10_000)
_PLACES: Final = Decimal("0.0001")
STATEMENT: Final = (
    "A change of the cost model VORO prices with. It takes effect only by a person's signed "
    "promotion after a comparison on held-out orders, first for a canary share, and one "
    "person can roll it back at once. It says nothing about what any strategy will earn."
)

Record = dict[str, Any]


class OpenChangeExists(Exception):
    """The venue already has a change that is proposed or in its canary."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def canary_bucket(model_change_id: str, key: str) -> int:
    """0 to 99, fixed by the change and the candidate's request key."""
    digest = hashlib.sha256(f"{model_change_id}:{key}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


def priced_with(change: Record | None, key: str) -> str | None:
    """The version that prices the candidate with this key, or None for the released
    default when no change is in force for the venue."""
    if change is None:
        return None
    if change["status"] == "ACTIVE":
        return str(change["to_version"])
    if change["status"] == "CANARY":
        inside = canary_bucket(change["model_change_id"], key) < int(change["canary_percent"])
        return str(change["to_version" if inside else "from_version"])
    return None


def holdout(
    observations: Sequence[Observation], current: Schedule, target: Schedule, cohort: Cohort
) -> Record:
    """Both versions' expected explicit costs against what the held-out orders cost.

    Only orders with recorded costs count. The error of an order is what it cost minus
    what the version expects, in basis points of its turnover. The new version passes when
    its average error is closer to zero than the current version's.
    """
    errors_now: list[Decimal] = []
    errors_new: list[Decimal] = []
    for o in observations:
        if o.actual_explicit is None or o.turnover <= 0:
            continue
        expected = [
            learning.expected_one_way(
                schedule, side=o.side, turnover=o.turnover,
                asset_class=cohort.asset_class, currency=cohort.currency,
            )[1]
            for schedule in (current, target)
        ]  # fmt: skip
        if expected[0] is None or expected[1] is None:
            continue
        errors_now.append((o.actual_explicit - expected[0]) / o.turnover * _BPS)
        errors_new.append((o.actual_explicit - expected[1]) / o.turnover * _BPS)
    count = len(errors_now)
    answer: Record = {
        "observations": count,
        "current_error_bps": None,
        "target_error_bps": None,
        "passes": False,
        "reasons": [],
    }
    if count < MIN_HOLDOUT:
        answer["reasons"].append("HOLDOUT_TOO_SMALL")
        return answer
    now, new = sum(errors_now, Decimal(0)) / count, sum(errors_new, Decimal(0)) / count
    answer["current_error_bps"] = rounded_text(now, _PLACES)
    answer["target_error_bps"] = rounded_text(new, _PLACES)
    if abs(new) < abs(now):
        answer["passes"] = True
    else:
        answer["reasons"].append("HOLDOUT_NOT_BETTER")
    return answer


class ModelChangeSigner(Protocol):
    """Signs one step into the model change's own record at the Passport service."""

    async def append_model_change(
        self,
        tenant_id: str,
        *,
        record_id: str,
        event_time: datetime,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]: ...


class ReleaseStore(Protocol):
    async def create(self, tenant_id: str, record: Record) -> Record:
        """Keep a proposal. Raises ``OpenChangeExists`` when the venue has an open one."""
        ...

    async def get(self, tenant_id: str, model_change_id: str) -> Record | None: ...

    async def all(self, tenant_id: str) -> list[Record]: ...

    async def move(
        self, tenant_id: str, model_change_id: str, expected: Sequence[str], changes: Record
    ) -> Record | None:
        """Apply the changes if the status is one of ``expected``. None when it is not."""
        ...

    async def in_force(self, tenant_id: str, venue_id: str) -> Record | None:
        """The change pricing the venue: the latest promoted one in its canary or active."""
        ...


def _latest_in_force(records: Sequence[Record]) -> Record | None:
    live = [r for r in records if r["status"] in _IN_FORCE]
    return max(live, key=lambda r: (r["promoted_at"], r["model_change_id"]), default=None)


class InMemoryReleaseStore:
    """For tests and local development only."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._records: dict[tuple[str, str], Record] = {}

    def _of(self, tenant_id: str) -> list[Record]:
        return [r for (tenant, _), r in self._records.items() if tenant == tenant_id]

    async def create(self, tenant_id: str, record: Record) -> Record:
        async with self._lock:
            if any(
                r["venue_id"] == record["venue_id"] and r["status"] in ("PROPOSED", "CANARY")
                for r in self._of(tenant_id)
            ):
                raise OpenChangeExists
            self._records[(tenant_id, record["model_change_id"])] = dict(record)
            return dict(record)

    async def get(self, tenant_id: str, model_change_id: str) -> Record | None:
        found = self._records.get((tenant_id, model_change_id))
        return None if found is None else dict(found)

    async def all(self, tenant_id: str) -> list[Record]:
        return sorted(
            (dict(r) for r in self._of(tenant_id)),
            key=lambda r: (r["created_at"], r["model_change_id"]),
            reverse=True,
        )

    async def move(
        self, tenant_id: str, model_change_id: str, expected: Sequence[str], changes: Record
    ) -> Record | None:
        async with self._lock:
            record = self._records.get((tenant_id, model_change_id))
            if record is None or record["status"] not in expected:
                return None
            self._records[(tenant_id, model_change_id)] = {**record, **changes}
            return dict(self._records[(tenant_id, model_change_id)])

    async def in_force(self, tenant_id: str, venue_id: str) -> Record | None:
        return _latest_in_force([r for r in self._of(tenant_id) if r["venue_id"] == venue_id])


class PostgresReleaseStore:
    """Keeps model changes in the research service's own schema."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def create(self, tenant_id: str, record: Record) -> Record:
        async with self._db.tenant(tenant_id) as conn:
            # The partial unique index allows one open change per venue.
            cursor = await conn.execute(
                "INSERT INTO model_changes (tenant_id, model_change_id, venue_id, status, "
                "record, created_at) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [
                    tenant_id, record["model_change_id"], record["venue_id"], record["status"],
                    json.dumps(record), record["created_at"],
                ],
            )  # fmt: skip
            if cursor.rowcount == 0:
                raise OpenChangeExists
        return dict(record)

    async def get(self, tenant_id: str, model_change_id: str) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM model_changes "
                    "WHERE tenant_id = %s AND model_change_id = %s",
                    [tenant_id, model_change_id],
                )
            ).fetchone()
        return None if row is None else json.loads(row["record"])

    async def all(self, tenant_id: str) -> list[Record]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT record FROM model_changes WHERE tenant_id = %s "
                    "ORDER BY created_at DESC, model_change_id DESC",
                    [tenant_id],
                )
            ).fetchall()
        return [json.loads(row["record"]) for row in rows]

    async def move(
        self, tenant_id: str, model_change_id: str, expected: Sequence[str], changes: Record
    ) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM model_changes WHERE tenant_id = %s "
                    "AND model_change_id = %s AND status = ANY(%s) FOR UPDATE",
                    [tenant_id, model_change_id, list(expected)],
                )
            ).fetchone()
            if row is None:
                return None
            moved: Record = {**json.loads(row["record"]), **changes}
            await conn.execute(
                "UPDATE model_changes SET status = %s, record = %s, promoted_at = %s "
                "WHERE tenant_id = %s AND model_change_id = %s",
                [
                    moved["status"], json.dumps(moved), moved["promoted_at"],
                    tenant_id, model_change_id,
                ],
            )  # fmt: skip
            return moved

    async def in_force(self, tenant_id: str, venue_id: str) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM model_changes WHERE tenant_id = %s AND venue_id = %s "
                    "AND status = ANY(%s) ORDER BY promoted_at DESC, model_change_id DESC LIMIT 1",
                    [tenant_id, venue_id, list(_IN_FORCE)],
                )
            ).fetchone()
        return None if row is None else json.loads(row["record"])


class ReleaseService:
    def __init__(
        self,
        store: ReleaseStore | None,
        calibrations: CalibrationStore | None,
        passport: ModelChangeSigner,
        *,
        schedules: ScheduleBook | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._kept = store
        self._calibrations = calibrations
        self._passport = passport
        self._schedules = schedules or ScheduleBook()
        self._clock = clock

    @property
    def _store(self) -> ReleaseStore:
        if self._kept is None:
            raise ApiError.dependency_unavailable("The model change store")
        return self._kept

    @staticmethod
    def _person(principal: Principal, roles: frozenset[models.Role]) -> None:
        # A person takes every step. No service identity, whatever its scopes, can.
        if principal.actor_type != "USER" or not principal.has_any_role(roles):
            raise ApiError.forbidden()

    # -- pricing -----------------------------------------------------------------------

    async def version_for(self, tenant_id: str, venue_id: str, key: str) -> str | None:
        """The version that prices this candidate, or None for the released default. VORO
        calls this before it prices; when the store cannot answer, VORO refuses."""
        if self._kept is None:
            return None
        return priced_with(await self._kept.in_force(tenant_id, venue_id), key)

    async def _current(self, tenant_id: str, venue_id: str) -> Schedule | None:
        change = await self._store.in_force(tenant_id, venue_id)
        if change is not None and change["status"] == "ACTIVE":
            return self._schedules.known(venue_id, str(change["to_version"]))
        return self._schedules.for_venue(venue_id)

    # -- steps -------------------------------------------------------------------------

    async def _sign(self, tenant_id: str, record: Record, action: str, now: datetime) -> None:
        actor = {
            "PROPOSED": "created_by", "PROMOTED": "promoted_by", "COMPLETED": "completed_by",
        }.get(action, "closed_by")  # fmt: skip
        payload = {
            "model_change_id": record["model_change_id"],
            "action": action,
            "model": MODEL,
            "venue_id": record["venue_id"],
            "from_version": record["from_version"],
            "to_version": record["to_version"],
            "actor": record[actor],
            "calibration_id": record["calibration_id"],
            "holdout": record["holdout"] if action == "PROPOSED" else None,
            "canary_percent": record["canary_percent"],
            "note": record["note"],
            "simulated": True,
        }
        try:
            await self._passport.append_model_change(
                tenant_id,
                record_id=str(record["record_id"]),
                event_time=now,
                payload=payload,
                idempotency_key=f"{record['model_change_id']}-{action}",
            )
        except PassportUnavailable:
            # Fail closed: a step that is not signed did not happen.
            raise ApiError.dependency_unavailable("The Passport service") from None

    async def propose(
        self, principal: Principal, body: models.ModelChangeProposal
    ) -> models.ModelChange:
        self._person(principal, _PROPOSERS)
        if self._calibrations is None:
            raise ApiError.dependency_unavailable("The cost learning store")
        tenant_id = principal.tenant_id
        calibration = await self._calibrations.get(tenant_id, body.calibration_id)
        if calibration is None:
            raise ApiError.not_found("Calibration")
        if calibration["status"] != "APPROVED":
            raise ApiError.conflict("A model change rests on an approved calibration.")
        venue = str(calibration["venue_id"])
        cohort = Cohort(venue, str(calibration["asset_class"]), str(calibration["currency"]))
        target = self._schedules.known(venue, body.to_version)
        if target is None or not target.covers(cohort.asset_class, cohort.currency):
            raise ApiError.validation(
                "That version is not a released cost schedule for this venue, instrument "
                "class and currency."
            )
        current = await self._current(tenant_id, venue)
        if current is None:
            raise ApiError.validation("This venue has no cost schedule to change.")
        if current.version == target.version:
            raise ApiError.validation("That version is already the one in force.")
        now = self._clock()
        held_out_from = _when(str(calibration["window_to"]))
        observations = await self._calibrations.window(tenant_id, cohort, held_out_from, now)
        evidence = holdout(observations, current, target, cohort)
        evidence |= {"from": _stamp(held_out_from), "to": _stamp(now)}
        if not evidence["passes"]:
            detail = (
                f"The holdout has {evidence['observations']} orders with recorded costs after "
                f"the calibration's window; at least {MIN_HOLDOUT} are needed."
                if "HOLDOUT_TOO_SMALL" in evidence["reasons"]
                else "On the held-out orders the new version is not closer to what they cost "
                f"({evidence['target_error_bps']} against {evidence['current_error_bps']} "
                "basis points)."
            )
            raise ApiError(
                models.ErrorCode.UNSUPPORTED_OPERATION, 422, "The holdout does not support it",
                detail, reason_codes=evidence["reasons"],
            )  # fmt: skip
        record: Record = {
            "model_change_id": new_id("model_change"),
            "record_id": new_id("decision"),
            "model": MODEL,
            "venue_id": venue,
            "asset_class": cohort.asset_class,
            "currency": cohort.currency,
            "from_version": current.version,
            "to_version": target.version,
            "calibration_id": body.calibration_id,
            "holdout": evidence,
            "status": "PROPOSED",
            "canary_percent": None,
            "created_by": principal.subject,
            "created_at": _stamp(now),
            "promoted_by": None,
            "promoted_at": None,
            "completed_by": None,
            "completed_at": None,
            "closed_by": None,
            "closed_at": None,
            "note": body.note,
            "rules_version": RULES,
            "statement": STATEMENT,
            "simulated": True,
        }
        if (await self._store.in_force(tenant_id, venue) or {}).get("status") == "CANARY":
            raise ApiError.conflict("This venue has a change in its canary. Finish it first.")
        await self._sign(tenant_id, record, "PROPOSED", now)
        try:
            kept = await self._store.create(tenant_id, record)
        except OpenChangeExists:
            raise ApiError.conflict("This venue already has an open model change.") from None
        return models.ModelChange.model_validate(kept)

    async def list(self, principal: Principal) -> models.ModelChangeList:
        self._person(principal, _READERS)
        return models.ModelChangeList.model_validate(
            {"items": await self._store.all(principal.tenant_id), "simulated": True}
        )

    async def transition(
        self, principal: Principal, model_change_id: str, body: models.ModelChangeTransition
    ) -> models.ModelChange:
        self._person(principal, _DECIDERS)
        tenant_id, now, who = principal.tenant_id, self._clock(), principal.subject
        record = await self._store.get(tenant_id, model_change_id)
        if record is None:
            raise ApiError.not_found("Model change")
        action = body.action.value
        status = str(record["status"])
        changes: Record = {"note": body.note if body.note is not None else record["note"]}
        expected: tuple[str, ...]
        if action == "PROMOTE":
            expected, signed = ("PROPOSED",), "PROMOTED"
            if status == "PROPOSED" and who == record["created_by"]:
                raise ApiError.conflict("The person who proposed a model change cannot promote it.")
            if body.canary_percent is None:
                raise ApiError.validation("Name the share of candidates in the canary.")
            changes |= {
                "status": "CANARY", "canary_percent": body.canary_percent,
                "promoted_by": who, "promoted_at": _stamp(now),
            }  # fmt: skip
        elif action == "COMPLETE":
            expected, signed = ("CANARY",), "COMPLETED"
            if status == "CANARY" and now - _when(record["promoted_at"]) < MIN_CANARY:
                raise ApiError.conflict(
                    "The canary has not run for 24 hours yet. It can be rolled back at any time."
                )
            changes |= {"status": "ACTIVE", "completed_by": who, "completed_at": _stamp(now)}
        elif action == "REJECT":
            expected, signed = ("PROPOSED",), "REJECTED"
            changes |= {"status": "REJECTED", "closed_by": who, "closed_at": _stamp(now)}
        else:
            expected, signed = _IN_FORCE, "ROLLED_BACK"
            in_force = await self._store.in_force(tenant_id, str(record["venue_id"]))
            if status in _IN_FORCE and (in_force or {}).get("model_change_id") != model_change_id:
                raise ApiError.conflict(
                    "A later change prices this venue. Roll that one back first."
                )
            changes |= {"status": "ROLLED_BACK", "closed_by": who, "closed_at": _stamp(now)}
        if status not in expected:
            raise ApiError.conflict(f"A change that is {status} cannot take this step.")
        await self._sign(tenant_id, {**record, **changes}, signed, now)
        moved = await self._store.move(tenant_id, model_change_id, expected, changes)
        if moved is None:
            raise ApiError.conflict("Someone else has just changed this model change.")
        return models.ModelChange.model_validate(moved)


def build_router(service: ReleaseService) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/v1/model-changes", response_model=models.ModelChangeList, operation_id="listModelChanges"
    )
    async def list_model_changes(principal: CurrentPrincipal) -> models.ModelChangeList:
        return await service.list(principal)

    @router.post(
        "/v1/model-changes",
        response_model=models.ModelChange,
        status_code=201,
        operation_id="proposeModelChange",
    )
    async def propose_model_change(
        principal: CurrentPrincipal, body: models.ModelChangeProposal
    ) -> models.ModelChange:
        return await service.propose(principal, body)

    @router.post(
        "/v1/model-changes/{model_change_id}/transitions",
        response_model=models.ModelChange,
        operation_id="transitionModelChange",
    )
    async def transition_model_change(
        principal: CurrentPrincipal,
        model_change_id: Annotated[str, Path(max_length=64)],
        body: models.ModelChangeTransition,
    ) -> models.ModelChange:
        return await service.transition(principal, model_change_id, body)

    return router
