"""The cost calibration registry and the intake of cost observations.

Cost analysis delivers its results here (``tca.calculated/v1``, ``tca.revised/v1``). Each
executed order becomes one observation (``learning.Observation``). A person then asks for
a calibration over a window; the summary of that window is registered as an immutable,
versioned record with status PROPOSED, and a risk officer or the workspace administrator
approves or rejects it.

Three things this module will not do (Version 3.0 section 28.11):

- change a rate. VORO prices with the schedules in ``costs.py`` and ``aadhi_sdk.fees``
  whatever the registry holds. An approval is a person's recorded review of evidence.
- let a service decide. Only a signed-in person with the right role can approve or reject.
- give out a single trade. Observations cannot be read through any operation; the registry
  serves totals and averages only, and an observation holds no account, order or person.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Final, Protocol

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.tokens import service_scope
from fastapi import APIRouter, Path

from aadhi_research.voro import learning
from aadhi_research.voro.learning import Cohort, Observation, Summary
from aadhi_research.voro.ports import MarketPort, MarketUnavailable

__all__ = [
    "STATEMENT",
    "CalibrationService",
    "CalibrationStore",
    "InMemoryCalibrationStore",
    "PostgresCalibrationStore",
    "build_router",
]

R = models.Role
_SOURCES: Final = frozenset({service_scope("tca")})
_READERS: Final = frozenset(
    {R.RESEARCHER, R.PORTFOLIO_MANAGER, R.RISK_OFFICER, R.COMPLIANCE_OFFICER, R.TENANT_ADMIN}
)
_PROPOSERS: Final = frozenset({R.RESEARCHER, R.RISK_OFFICER, R.TENANT_ADMIN})
_DECIDERS: Final = frozenset({R.RISK_OFFICER, R.TENANT_ADMIN})
_TOPICS: Final = frozenset({"tca.calculated/v1", "tca.revised/v1"})
_EXECUTED: Final = frozenset({"EXECUTION_OBSERVED", "POST_TRADE_RECONCILED"})
_EXPLICIT: Final = (
    "brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees", "depository",
)  # fmt: skip
PAPER_VENUE: Final = "PAPER"
STATEMENT: Final = (
    "A calibration is evidence for review. Approving it records that a person reviewed the "
    "comparison; it does not change any rate VORO uses. New rates are a new fee schedule "
    "version, written, reviewed and released like any other change."
)

Record = dict[str, Any]
CohortKey = tuple[str, str, str]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


class CalibrationStore(Protocol):
    async def add(
        self, tenant_id: str, tca_id: str, supersedes: str | None, o: Observation
    ) -> bool:
        """Keep one observation. False when this analysis was already kept."""
        ...  # fmt: skip

    async def window(
        self, tenant_id: str, cohort: Cohort, start: datetime, end: datetime
    ) -> list[Observation]: ...

    async def register(
        self, tenant_id: str, cohort: Cohort, records: Sequence[Record]
    ) -> list[Record]:
        """Store the records, giving each the cohort's next version number."""
        ...  # fmt: skip

    async def get(self, tenant_id: str, calibration_id: str) -> Record | None: ...

    async def decide(self, tenant_id: str, calibration_id: str, changes: Record) -> Record | None:
        """Set the decision of a PROPOSED record. None when it was already decided."""
        ...

    async def all(self, tenant_id: str) -> list[Record]: ...


class InMemoryCalibrationStore:
    """For tests and local development only."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._observations: dict[tuple[str, str], tuple[Observation, bool]] = {}
        self._records: dict[tuple[str, str], Record] = {}

    async def add(self, tenant_id: str, tca_id: str, supersedes: str | None, o: Observation) -> bool:  # fmt: skip
        async with self._lock:
            if (tenant_id, tca_id) in self._observations:
                return False
            self._observations[(tenant_id, tca_id)] = (o, False)
            old = self._observations.get((tenant_id, supersedes or ""))
            if old is not None:
                self._observations[(tenant_id, supersedes or "")] = (old[0], True)
            return True

    async def window(
        self, tenant_id: str, cohort: Cohort, start: datetime, end: datetime
    ) -> list[Observation]:
        return [
            o
            for (tenant, _), (o, superseded) in self._observations.items()
            if tenant == tenant_id
            and not superseded
            and o.cohort == cohort
            and start <= o.executed_at < end
        ]

    async def register(self, tenant_id: str, cohort: Cohort, records: Sequence[Record]) -> list[Record]:  # fmt: skip
        async with self._lock:
            taken = [
                r["version"]
                for (tenant, _), r in self._records.items()
                if tenant == tenant_id
                and (r["venue_id"], r["asset_class"], r["currency"])
                == (cohort.venue_id, cohort.asset_class, cohort.currency)
            ]
            version = max(taken, default=0)
            kept = []
            for record in records:
                version += 1
                stored = {**record, "version": version}
                self._records[(tenant_id, stored["calibration_id"])] = stored
                kept.append(stored)
            return kept

    async def get(self, tenant_id: str, calibration_id: str) -> Record | None:
        return self._records.get((tenant_id, calibration_id))

    async def decide(self, tenant_id: str, calibration_id: str, changes: Record) -> Record | None:
        async with self._lock:
            record = self._records.get((tenant_id, calibration_id))
            if record is None or record["status"] != "PROPOSED":
                return None
            self._records[(tenant_id, calibration_id)] = {**record, **changes}
            return self._records[(tenant_id, calibration_id)]

    async def all(self, tenant_id: str) -> list[Record]:
        mine = [r for (tenant, _), r in self._records.items() if tenant == tenant_id]
        return sorted(mine, key=lambda r: (r["created_at"], r["calibration_id"]), reverse=True)


class PostgresCalibrationStore:
    """Keeps observations and the registry in the research service's own schema."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def add(self, tenant_id: str, tca_id: str, supersedes: str | None, o: Observation) -> bool:  # fmt: skip
        async with self._db.tenant(tenant_id) as conn:
            cursor = await conn.execute(
                "INSERT INTO cost_observations (tenant_id, tca_id, venue_id, asset_class, "
                "currency, side, turnover, executed_at, cost_model_version, expected_explicit, "
                "actual_explicit, expected_slippage, actual_slippage, intended_quantity, "
                "executed_quantity, simulated) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                [
                    tenant_id, tca_id, o.cohort.venue_id, o.cohort.asset_class,
                    o.cohort.currency, o.side, o.turnover, o.executed_at, o.cost_model_version,
                    o.expected_explicit, o.actual_explicit, o.expected_slippage,
                    o.actual_slippage, o.intended_quantity, o.executed_quantity, o.simulated,
                ],
            )  # fmt: skip
            if cursor.rowcount == 0:
                return False
            if supersedes:
                await conn.execute(
                    "UPDATE cost_observations SET superseded = true "
                    "WHERE tenant_id = %s AND tca_id = %s",
                    [tenant_id, supersedes],
                )
            return True

    async def window(
        self, tenant_id: str, cohort: Cohort, start: datetime, end: datetime
    ) -> list[Observation]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM cost_observations WHERE tenant_id = %s AND NOT superseded "
                    "AND venue_id = %s AND asset_class = %s AND currency = %s "
                    "AND executed_at >= %s AND executed_at < %s ORDER BY executed_at, tca_id",
                    [tenant_id, cohort.venue_id, cohort.asset_class, cohort.currency, start, end],
                )
            ).fetchall()
        return [
            Observation(
                cohort=cohort,
                side=row["side"],
                turnover=row["turnover"],
                executed_at=row["executed_at"],
                cost_model_version=row["cost_model_version"],
                expected_explicit=row["expected_explicit"],
                actual_explicit=row["actual_explicit"],
                expected_slippage=row["expected_slippage"],
                actual_slippage=row["actual_slippage"],
                intended_quantity=row["intended_quantity"],
                executed_quantity=row["executed_quantity"],
                simulated=row["simulated"],
            )
            for row in rows
        ]

    async def register(self, tenant_id: str, cohort: Cohort, records: Sequence[Record]) -> list[Record]:  # fmt: skip
        key = [tenant_id, cohort.venue_id, cohort.asset_class, cohort.currency]
        async with self._db.tenant(tenant_id) as conn:
            # One writer per cohort at a time, so version numbers have no gaps or repeats.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [":".join(key)]
            )
            row = await (
                await conn.execute(
                    "SELECT COALESCE(max(version), 0) AS last FROM cost_calibrations "
                    "WHERE tenant_id = %s AND venue_id = %s AND asset_class = %s "
                    "AND currency = %s",
                    key,
                )
            ).fetchone()
            version = int(row["last"]) if row else 0
            kept = []
            for record in records:
                version += 1
                stored = {**record, "version": version}
                await conn.execute(
                    "INSERT INTO cost_calibrations (tenant_id, calibration_id, venue_id, "
                    "asset_class, currency, version, status, record, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        *key[:1], stored["calibration_id"], *key[1:], version,
                        stored["status"], json.dumps(stored), stored["created_at"],
                    ],
                )  # fmt: skip
                kept.append(stored)
            return kept

    async def get(self, tenant_id: str, calibration_id: str) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM cost_calibrations "
                    "WHERE tenant_id = %s AND calibration_id = %s",
                    [tenant_id, calibration_id],
                )
            ).fetchone()
        return None if row is None else json.loads(row["record"])

    async def decide(self, tenant_id: str, calibration_id: str, changes: Record) -> Record | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM cost_calibrations WHERE tenant_id = %s "
                    "AND calibration_id = %s AND status = 'PROPOSED' FOR UPDATE",
                    [tenant_id, calibration_id],
                )
            ).fetchone()
            if row is None:
                return None
            decided: Record = {**json.loads(row["record"]), **changes}
            await conn.execute(
                "UPDATE cost_calibrations SET status = %s, record = %s "
                "WHERE tenant_id = %s AND calibration_id = %s",
                [decided["status"], json.dumps(decided), tenant_id, calibration_id],
            )
            return decided

    async def all(self, tenant_id: str) -> list[Record]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT record FROM cost_calibrations WHERE tenant_id = %s "
                    "ORDER BY created_at DESC, calibration_id DESC",
                    [tenant_id],
                )
            ).fetchall()
        return [json.loads(row["record"]) for row in rows]


def _range(spread: learning.Spread) -> Record:
    return {
        "observations": spread.observations,
        "mean": _text(spread.mean),
        "low": _text(spread.low),
        "high": _text(spread.high),
    }


def _record(summary: Summary, start: datetime, end: datetime, by: str, now: datetime) -> Record:
    notes = [learning.SLIPPAGE_NOTE]
    left_out = summary.observations - summary.explicit_error_bps.observations
    if left_out:
        notes.append(
            f"{left_out} of {summary.observations} orders carry no recorded fees and are "
            "not in the explicit cost comparison."
        )
    return {
        "calibration_id": new_id("calibration"),
        "version": 0,
        "venue_id": summary.cohort.venue_id,
        "asset_class": summary.cohort.asset_class,
        "currency": summary.cohort.currency,
        "cost_model_version": summary.cost_model_version,
        "window_from": _stamp(start),
        "window_to": _stamp(end),
        "observations": summary.observations,
        "turnover": _text(summary.turnover),
        "expected_explicit": _text(summary.expected_explicit),
        "actual_explicit": _text(summary.actual_explicit),
        "explicit_error_bps": _range(summary.explicit_error_bps),
        "expected_slippage_bps": _text(summary.expected_slippage_bps),
        "actual_slippage_bps": _range(summary.actual_slippage_bps),
        "fill_rate": _text(summary.fill_rate),
        "drift": summary.drift,
        "drift_reasons": list(summary.drift_reasons),
        "drift_rule": learning.DRIFT_RULE,
        "status": "PROPOSED",
        "created_by": by,
        "created_at": _stamp(now),
        "decided_by": None,
        "decided_at": None,
        "decision_note": None,
        "statement": STATEMENT,
        "notes": notes,
        "simulated": summary.simulated,
    }


class CalibrationService:
    def __init__(
        self,
        store: CalibrationStore | None,
        market: MarketPort | None,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._kept = store
        self._market = market
        self._clock = clock

    @property
    def _store(self) -> CalibrationStore:
        if self._kept is None:
            raise ApiError.dependency_unavailable("The cost learning store")
        return self._kept

    # -- intake ----------------------------------------------------------------------

    async def _observation(self, tenant_id: str, report: models.TcaReport) -> Observation | None:
        if report.stage.value not in _EXECUTED or report.instrument_id is None:
            return None
        if report.turnover is None or report.turnover.amount <= 0:
            return None
        if self._market is None:
            raise ApiError.dependency_unavailable("Market data")
        try:
            instrument = await self._market.instrument(tenant_id, report.instrument_id)
        except MarketUnavailable:
            raise ApiError.dependency_unavailable("Market data") from None
        if instrument is None:
            return None
        # A simulated fill was made by the paper venue, wherever the instrument is listed.
        venue = PAPER_VENUE if report.simulated else instrument.venue
        currency = report.turnover.currency
        turnover = report.turnover.amount
        side = report.side.value
        asset_class = instrument.asset_class.value
        version, expected, expected_slippage = learning.expected_one_way(
            learning.model_for(venue),
            side=side, turnover=turnover, asset_class=asset_class, currency=currency,
        )  # fmt: skip
        actual: Decimal | None = None
        if report.cost_source is models.CostSource.RECORDED:
            costs = report.explicit_costs
            actual = sum(
                (getattr(costs, name, None) or Decimal(0) for name in _EXPLICIT), Decimal(0)
            )
        slippage = report.arrival_slippage
        return Observation(
            cohort=Cohort(venue, asset_class, currency),
            side=side,
            turnover=turnover,
            executed_at=report.first_executed_at or report.calculated_at,
            cost_model_version=version,
            expected_explicit=expected,
            actual_explicit=actual,
            expected_slippage=expected_slippage,
            actual_slippage=(
                slippage.amount if slippage is not None and slippage.currency == currency else None
            ),
            intended_quantity=report.intended_quantity,
            executed_quantity=report.executed_quantity,
            simulated=report.simulated,
        )  # fmt: skip

    async def apply(
        self, principal: Principal, batch: models.CostObservationBatch
    ) -> models.CostObservationResult:
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(_SOURCES):
            raise ApiError.forbidden("Only cost analysis may deliver cost observations.")
        applied = duplicates = skipped = 0
        for envelope in batch.events:
            if envelope.event_type not in _TOPICS:
                raise ApiError.validation(f"{envelope.event_type} is not a cost analysis event.")
            if envelope.tenant_id != principal.tenant_id:
                raise ApiError.forbidden("The event belongs to another workspace.")
            try:
                _, payload = parse_event(envelope.model_dump(mode="json"))
            except ValueError as exc:
                raise ApiError.validation(str(exc)) from None
            assert isinstance(payload, models.TcaReport)
            observation = await self._observation(principal.tenant_id, payload)
            if observation is None:
                skipped += 1
            elif await self._store.add(
                principal.tenant_id, payload.tca_id, payload.supersedes_tca_id, observation
            ):
                applied += 1
            else:
                duplicates += 1
        return models.CostObservationResult(
            received=len(batch.events), applied=applied, duplicates=duplicates, skipped=skipped
        )

    # -- registry --------------------------------------------------------------------

    @staticmethod
    def _person(principal: Principal, roles: frozenset[models.Role]) -> None:
        if principal.actor_type != "USER" or not principal.has_any_role(roles):
            raise ApiError.forbidden()

    @staticmethod
    def _listing(records: Sequence[Record]) -> models.CostCalibrationList:
        return models.CostCalibrationList.model_validate(
            {"items": list(records), "simulated": all(r["simulated"] for r in records)}
        )

    async def create(
        self, principal: Principal, request: models.CostCalibrationRequest
    ) -> models.CostCalibrationList:
        self._person(principal, _PROPOSERS)
        start, end = request.from_.astimezone(UTC), request.to.astimezone(UTC)
        now = self._clock()
        if not start < end:
            raise ApiError.validation("The window must end after it starts.")
        if end > now:
            raise ApiError.validation("The window cannot end in the future.")
        cohort = Cohort(request.venue_id, request.asset_class.value, request.currency)
        observations = await self._store.window(principal.tenant_id, cohort, start, end)
        summaries = learning.summarise(observations)
        if not summaries:
            raise ApiError.validation(
                "There are no executed orders for this venue, instrument class and currency "
                "in the window, so there is nothing to compare."
            )
        records = [_record(s, start, end, principal.subject, now) for s in summaries]
        kept = await self._store.register(principal.tenant_id, cohort, records)
        return self._listing(kept)

    async def list(self, principal: Principal) -> models.CostCalibrationList:
        self._person(principal, _READERS)
        return self._listing(await self._store.all(principal.tenant_id))

    async def decide(
        self, principal: Principal, calibration_id: str, body: models.CostCalibrationDecision
    ) -> models.CostCalibration:
        # A person decides. No service identity, whatever its scopes, can approve.
        self._person(principal, _DECIDERS)
        if await self._store.get(principal.tenant_id, calibration_id) is None:
            raise ApiError.not_found("Calibration")
        decided = await self._store.decide(
            principal.tenant_id,
            calibration_id,
            {
                "status": "APPROVED" if body.decision == "APPROVE" else "REJECTED",
                "decided_by": principal.subject,
                "decided_at": _stamp(self._clock()),
                "decision_note": body.note,
            },
        )
        if decided is None:
            raise ApiError.conflict("This calibration has already been decided.")
        return models.CostCalibration.model_validate(decided)


def build_router(service: CalibrationService) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/internal/v1/cost-observations",
        response_model=models.CostObservationResult,
        operation_id="applyCostObservations",
    )
    async def apply_cost_observations(
        principal: CurrentPrincipal, body: models.CostObservationBatch
    ) -> models.CostObservationResult:
        return await service.apply(principal, body)

    @router.get(
        "/v1/cost-calibrations",
        response_model=models.CostCalibrationList,
        operation_id="listCostCalibrations",
    )
    async def list_cost_calibrations(principal: CurrentPrincipal) -> models.CostCalibrationList:
        return await service.list(principal)

    @router.post(
        "/v1/cost-calibrations",
        response_model=models.CostCalibrationList,
        status_code=201,
        operation_id="createCostCalibration",
    )
    async def create_cost_calibration(
        principal: CurrentPrincipal, body: models.CostCalibrationRequest
    ) -> models.CostCalibrationList:
        return await service.create(principal, body)

    @router.post(
        "/v1/cost-calibrations/{calibration_id}/decision",
        response_model=models.CostCalibration,
        operation_id="decideCostCalibration",
    )
    async def decide_cost_calibration(
        principal: CurrentPrincipal,
        calibration_id: Annotated[str, Path(max_length=64)],
        body: models.CostCalibrationDecision,
    ) -> models.CostCalibration:
        return await service.decide(principal, calibration_id, body)

    return router
