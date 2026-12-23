"""Post-trade cost learning and the calibration registry.

Evidence for V3-09.21 (execution is reconciled against the estimate; expected and actual
costs, slippage and failure are attributed; drift is flagged; nothing is retrained or
changed without a new, reapproved version) and V3-28.11 (calibrations are versioned by
venue, instrument class and window, carry uncertainty and drift, are approved by a person,
export no raw customer data and never update the live cost model).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research import cli
from aadhi_research.main import create_app
from aadhi_research.voro import learning
from aadhi_research.voro.calibration import (
    STATEMENT,
    CalibrationService,
    CalibrationStore,
    InMemoryCalibrationStore,
    PostgresCalibrationStore,
)
from aadhi_research.voro.costs import PAPER_SCHEDULE, CostInput, ScheduleBook, estimate_costs
from aadhi_research.voro.learning import Cohort, Observation
from aadhi_research.voro.ports import (
    InMemoryCandidateStore,
    MarketUnavailable,
    UnconfiguredPassport,
)
from aadhi_research.voro.service import VoroService
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-09.21", "V3-28.11")]

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
DAY = NOW - timedelta(hours=3)
PAPER = Cohort("PAPER", "EQUITY", "INR")
TURNOVER = Decimal("100000")
ORDER = CostInput(
    side="BUY", quantity=Decimal(100), multiplier=Decimal(1), currency="INR",
    asset_class="EQUITY", bid=Decimal("999.50"), ask=Decimal("1000.50"),
    bid_size=Decimal(5000), ask_size=Decimal(5000),
)  # fmt: skip


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def expected(side: str = "BUY", turnover: Decimal = TURNOVER) -> Decimal:
    return sum(PAPER_SCHEDULE.explicit_costs([side], turnover).values(), Decimal(0))


def seen(
    extra_bps: Decimal = Decimal(0),
    *,
    side: str = "BUY",
    turnover: Decimal = TURNOVER,
    recorded: bool = True,
    at: datetime = DAY,
    cohort: Cohort = PAPER,
) -> Observation:
    """An order whose recorded fees are the model's figure plus ``extra_bps`` of turnover."""
    version, explicit, slippage = learning.expected_one_way(
        learning.model_for(cohort.venue_id),
        side=side, turnover=turnover, asset_class=cohort.asset_class, currency=cohort.currency,
    )  # fmt: skip
    return Observation(
        cohort=cohort,
        side=side,
        turnover=turnover,
        executed_at=at,
        cost_model_version=version,
        expected_explicit=explicit,
        actual_explicit=(
            explicit + turnover * extra_bps / 10000 if recorded and explicit is not None else None
        ),
        expected_slippage=slippage,
        actual_slippage=turnover * Decimal("0.0003"),
        intended_quantity=Decimal(100),
        executed_quantity=Decimal(80),
        simulated=True,
    )


# -- the maths ---------------------------------------------------------------------------


def test_the_expected_cost_is_the_models_own_figure_for_one_order() -> None:
    version, explicit, slippage = learning.expected_one_way(
        PAPER_SCHEDULE, side="SELL", turnover=TURNOVER, asset_class="EQUITY", currency="INR"
    )
    assert version == "paper-assumed@1"
    assert explicit == expected("SELL")
    assert slippage == TURNOVER * PAPER_SCHEDULE.slippage_base_rate


def test_a_venue_without_a_schedule_has_no_expected_cost_and_no_verdict() -> None:
    lse = Cohort("LSE", "EQUITY", "GBP")
    assert learning.expected_one_way(
        learning.model_for("LSE"), side="BUY", turnover=TURNOVER, asset_class="EQUITY", currency="GBP"
    ) == (None, None, None)  # fmt: skip
    [summary] = learning.summarise([seen(cohort=lse) for _ in range(40)])
    assert summary.cost_model_version is None
    assert (summary.drift, summary.drift_reasons) == ("NO_MODEL", ("NO_FEE_SCHEDULE",))
    assert summary.explicit_error_bps.observations == 0


def test_too_few_orders_are_never_called_drift() -> None:
    [summary] = learning.summarise(
        [seen(Decimal(50)) for _ in range(learning.MIN_OBSERVATIONS - 1)]
    )
    assert summary.drift == "NOT_ENOUGH_DATA"
    assert summary.explicit_error_bps.mean == Decimal("50.0000")


def test_a_model_that_is_too_low_is_flagged_with_its_range() -> None:
    errors = [Decimal(4) + Decimal(n % 5) for n in range(40)]
    [summary] = learning.summarise([seen(e) for e in errors])
    spread = summary.explicit_error_bps
    assert summary.drift == "DRIFT" and summary.drift_reasons == ("MODEL_TOO_LOW",)
    assert spread.observations == 40 and spread.mean == Decimal("6.0000")
    assert spread.low is not None and spread.high is not None
    assert Decimal(4) < spread.low < spread.mean < spread.high < Decimal(8)
    assert summary.actual_explicit - summary.expected_explicit == TURNOVER * 40 * 6 / 10000


def test_a_model_that_is_too_high_is_flagged_the_other_way() -> None:
    [summary] = learning.summarise([seen(Decimal(-3) - Decimal(n % 2)) for n in range(40)])
    assert (summary.drift, summary.drift_reasons) == ("DRIFT", ("MODEL_TOO_HIGH",))


def test_noise_around_the_model_is_within_range() -> None:
    [summary] = learning.summarise([seen(Decimal(n % 7) - 3) for n in range(70)])
    assert summary.drift == "WITHIN_RANGE" and summary.drift_reasons == ()


def test_a_steady_error_below_the_tolerance_is_not_drift() -> None:
    [summary] = learning.summarise([seen(Decimal("0.4")) for _ in range(60)])
    assert summary.drift == "WITHIN_RANGE"


def test_estimated_fees_are_not_counted_as_actual_fees() -> None:
    orders = [seen(Decimal(9), recorded=n < 35) for n in range(50)]
    [summary] = learning.summarise(orders)
    assert summary.observations == 50
    assert summary.explicit_error_bps.observations == 35
    assert summary.expected_explicit == expected() * 35


def test_slippage_and_failure_are_attributed() -> None:
    [summary] = learning.summarise([seen() for _ in range(5)])
    assert summary.expected_slippage_bps == Decimal("2.0000")
    assert summary.actual_slippage_bps.mean == Decimal("3.0000")
    assert summary.fill_rate == Decimal("0.8000")


@settings(max_examples=60, deadline=None)
@given(
    errors=st.lists(st.decimals(min_value=-50, max_value=50, places=2), min_size=2, max_size=60),
    shift=st.decimals(min_value=-20, max_value=20, places=2),
    turnover=st.decimals(min_value=1000, max_value=10_000_000, places=2),
)
def test_shifting_every_cost_shifts_the_error_and_nothing_else(
    errors: list[Decimal], shift: Decimal, turnover: Decimal
) -> None:
    [base] = learning.summarise([seen(e, turnover=turnover) for e in errors])
    [moved] = learning.summarise([seen(e + shift, turnover=turnover) for e in errors])
    a, b = base.explicit_error_bps, moved.explicit_error_bps
    assert a.mean is not None and b.mean is not None and a.low is not None and a.high is not None
    assert b.low is not None and b.high is not None
    tolerance = Decimal("0.0002")
    assert abs((b.mean - a.mean) - shift) <= tolerance
    assert abs((b.high - b.low) - (a.high - a.low)) <= tolerance
    assert a.low <= a.mean <= a.high
    assert base.expected_explicit == moved.expected_explicit
    # The verdict follows from the published rule alone.
    if len(errors) < learning.MIN_OBSERVATIONS:
        assert moved.drift == "NOT_ENOUGH_DATA"
    elif moved.drift == "DRIFT":
        assert abs(b.mean) >= learning.TOLERANCE_BPS and (b.low > 0 or b.high < 0)


# -- the service -------------------------------------------------------------------------


class Tokens:
    def __init__(self) -> None:
        self.tenant, self.other = new_id("tenant"), new_id("tenant")
        self.callers: dict[str, dict[str, Any]] = {
            "tca": self._service(self.tenant, "tca"),
            "tca-other": self._service(self.other, "tca"),
            "oms": self._service(self.tenant, "oms"),
            "research-service": self._service(self.tenant, "research"),
            "researcher": {"tenant_id": self.tenant, "roles": ["RESEARCHER"]},
            "risk": {"tenant_id": self.tenant, "roles": ["RISK_OFFICER"]},
            "admin": {"tenant_id": self.tenant, "roles": ["TENANT_ADMIN"]},
            "compliance": {"tenant_id": self.tenant, "roles": ["COMPLIANCE_OFFICER"]},
            "trader": {"tenant_id": self.tenant, "roles": ["RETAIL_TRADER"]},
            "risk-other": {"tenant_id": self.other, "roles": ["RISK_OFFICER"]},
            # A service token that claims a deciding role is still a service.
            "service-with-role": {
                **self._service(self.tenant, "research"), "roles": ["RISK_OFFICER", "TENANT_ADMIN"],
            },
        }  # fmt: skip

    @staticmethod
    def _service(tenant: str, name: str) -> dict[str, Any]:
        return {"tenant_id": tenant, "actor_type": "SERVICE", "scopes": [f"service:{name}"]}

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "sub": new_id("user"), "roles": [], "mfa": True, "mode_ceiling": "PAPER",
            "actor_type": "USER",
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class Instruments:
    """Stands in for the market data service's instrument master."""

    def __init__(self) -> None:
        self.known: dict[str, models.Instrument] = {}
        self.down = False

    def add(self, venue: str = "NSE", currency: str = "INR") -> str:
        instrument_id = new_id("instrument")
        self.known[instrument_id] = models.Instrument.model_validate(
            {
                "instrument_id": instrument_id, "symbol": "TEST", "venue": venue,
                "asset_class": "EQUITY", "quote_currency": currency, "tick_size": "0.05",
                "lot_size": "1", "status": "ACTIVE", "data_source": "SYNTHETIC",
            }
        )  # fmt: skip
        return instrument_id

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        if self.down:
            raise MarketUnavailable("down")
        return self.known.get(instrument_id)

    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot | None:
        return None


class World:
    def __init__(self, store: CalibrationStore | None = None) -> None:
        self.tokens = Tokens()
        self.instruments = Instruments()
        self.instrument = self.instruments.add()
        self.store = store or InMemoryCalibrationStore()
        self.service = CalibrationService(self.store, self.instruments, clock=lambda: NOW)
        self.voro = VoroService(InMemoryCandidateStore(), UnconfiguredPassport())
        self.client = TestClient(
            create_app(voro=self.voro, calibrations=self.service, token_verifier=self.tokens)
        )
        self._n = 0

    def report(self, extra_bps: Decimal | str = "0", **changes: Any) -> dict[str, Any]:
        turnover = Decimal(str(changes.pop("turnover", TURNOVER)))
        side = changes.get("side", "BUY")
        fees = PAPER_SCHEDULE.explicit_costs([side], turnover)
        fees["brokerage"] += turnover * Decimal(str(extra_bps)) / 10000
        costs = {name: format(amount, "f") for name, amount in fees.items()}
        report: dict[str, Any] = {
            "tca_id": new_id("tca"),
            "subject_id": new_id("order"),
            "account_id": new_id("account"),
            "instrument_id": self.instrument,
            "stage": "EXECUTION_OBSERVED",
            "coverage": "FULL_SHORTFALL",
            "side": side,
            "intended_quantity": "100",
            "executed_quantity": "80",
            "fill_vwap": "1250",
            "reference_price": "1249.5",
            "arrival_slippage": {"amount": format(turnover * Decimal("0.0003"), "f"), "currency": "INR"},
            "explicit_costs": {
                "currency": "INR", **costs,
                "total": format(sum(fees.values(), Decimal(0)), "f"),
            },
            "cost_source": "RECORDED",
            "turnover": {"amount": format(turnover, "f"), "currency": "INR"},
            "first_executed_at": stamp(DAY),
            "calculated_at": stamp(DAY + timedelta(minutes=1)),
            "model_version": "tca@1",
            "simulated": True,
        }  # fmt: skip
        return {**report, **changes}

    def event(self, report: dict[str, Any], *, topic: str = "tca.calculated/v1", tenant: str | None = None) -> dict[str, Any]:  # fmt: skip
        self._n += 1
        envelope = new_event(
            topic,
            models.TcaReport.model_validate(report),
            producer="tca",
            correlation_id=report["subject_id"],
            sequence=self._n,
            tenant_id=tenant or self.tokens.tenant,
            simulated=report["simulated"],
        )
        return envelope.model_dump(mode="json")  # type: ignore[no-any-return]

    def call(self, method: str, path: str, token: str, body: Any = None) -> Any:
        self._n += 1
        headers = {"Authorization": f"Bearer {token}"}
        if method == "POST":
            headers["Idempotency-Key"] = f"cost-learning-key-{self._n:08d}"
        return self.client.request(method, path, json=body, headers=headers)

    def deliver(self, reports: list[dict[str, Any]], token: str = "tca", **options: Any) -> Any:
        events = [self.event(r, **options) for r in reports]
        return self.call("POST", "/internal/v1/cost-observations", token, {"events": events})

    def window(self, **changes: Any) -> dict[str, Any]:
        return {
            "venue_id": "PAPER", "asset_class": "EQUITY", "currency": "INR",
            "from": stamp(NOW - timedelta(days=1)), "to": stamp(NOW), **changes,
        }  # fmt: skip

    def propose(self, token: str = "researcher", **changes: Any) -> Any:
        return self.call("POST", "/v1/cost-calibrations", token, self.window(**changes))

    def decide(self, calibration_id: str, token: str, decision: str = "APPROVE") -> Any:
        return self.call(
            "POST", f"/v1/cost-calibrations/{calibration_id}/decision", token,
            {"decision": decision, "note": "Reviewed against the contract notes."},
        )  # fmt: skip


@pytest.fixture
def world() -> World:
    return World()


def test_cost_analysis_delivers_and_a_calibration_is_registered(world: World) -> None:
    reports = [world.report(4 + n % 5) for n in range(40)]
    assert world.deliver(reports).json() == {
        "received": 40, "applied": 40, "duplicates": 0, "skipped": 0,
    }  # fmt: skip
    response = world.propose()
    assert response.status_code == 201, response.text
    [made] = response.json()["items"]
    assert made["version"] == 1 and made["status"] == "PROPOSED"
    assert made["calibration_id"].startswith("cal_")
    assert (made["venue_id"], made["asset_class"], made["currency"]) == ("PAPER", "EQUITY", "INR")
    assert made["cost_model_version"] == "paper-assumed@1"
    assert made["observations"] == 40 and made["turnover"] == "4000000"
    assert made["explicit_error_bps"]["mean"] == "6.0000"
    assert (
        Decimal(made["explicit_error_bps"]["low"]) < 6 < Decimal(made["explicit_error_bps"]["high"])
    )
    assert (made["drift"], made["drift_reasons"]) == ("DRIFT", ["MODEL_TOO_LOW"])
    assert made["drift_rule"] == learning.DRIFT_RULE
    assert made["expected_slippage_bps"] == "2.0000"
    assert made["actual_slippage_bps"]["mean"] == "3.0000"
    assert made["fill_rate"] == "0.8000"
    assert made["statement"] == STATEMENT and made["simulated"] is True
    assert made["decided_by"] is None
    listed = world.call("GET", "/v1/cost-calibrations", "compliance").json()
    assert listed == {"items": [made], "simulated": True}


def test_a_simulated_fill_is_compared_with_the_paper_model_wherever_it_is_listed(
    world: World,
) -> None:
    world.deliver([world.report()])
    assert world.propose(venue_id="NSE").status_code == 422
    [made] = world.propose().json()["items"]
    assert made["venue_id"] == "PAPER" and made["explicit_error_bps"]["mean"] == "0.0000"


def test_delivery_is_idempotent_and_a_revision_replaces_what_it_supersedes(world: World) -> None:
    first = world.report(20)
    assert world.deliver([first]).json()["applied"] == 1
    assert world.deliver([first]).json() == {
        "received": 1, "applied": 0, "duplicates": 1, "skipped": 0,
    }  # fmt: skip
    revised = world.report(2, stage="POST_TRADE_RECONCILED", supersedes_tca_id=first["tca_id"])
    assert world.deliver([revised], topic="tca.revised/v1").json()["applied"] == 1
    [made] = world.propose().json()["items"]
    assert made["observations"] == 1 and made["explicit_error_bps"]["mean"] == "2.0000"


def test_what_is_not_an_executed_order_is_skipped(world: World) -> None:
    unknown = world.report(instrument_id=new_id("instrument"))
    forecast = world.report(stage="PRE_TRADE_ESTIMATE")
    unpriced = world.report()
    del unpriced["turnover"]
    assert world.deliver([unknown, forecast, unpriced]).json() == {
        "received": 3, "applied": 0, "duplicates": 0, "skipped": 3,
    }  # fmt: skip
    assert world.propose().status_code == 422


def test_fees_estimated_from_a_schedule_are_left_out_and_said_so(world: World) -> None:
    world.deliver(
        [world.report(9)] + [world.report(9, cost_source="SCHEDULE_ESTIMATE") for _ in range(3)]
    )
    [made] = world.propose().json()["items"]
    assert made["observations"] == 4 and made["explicit_error_bps"]["observations"] == 1
    assert any("3 of 4 orders carry no recorded fees" in note for note in made["notes"])
    assert any("base rate only" in note for note in made["notes"])


def test_only_cost_analysis_may_deliver(world: World) -> None:
    for token in ("oms", "research-service", "risk", "researcher"):
        assert world.deliver([world.report()], token=token).status_code == 403, token
    # The tenant is the token's. An event for another workspace is refused.
    assert world.deliver([world.report()], tenant=world.tokens.other).status_code == 403
    other = world.event(world.report())
    other["event_type"] = "order.filled/v1"
    refused = world.call("POST", "/internal/v1/cost-observations", "tca", {"events": [other]})
    assert refused.status_code == 422
    assert world.propose().status_code == 422


def test_nothing_is_guessed_when_the_instrument_cannot_be_looked_up(world: World) -> None:
    world.instruments.down = True
    assert world.deliver([world.report()]).status_code == 503
    world.instruments.down = False
    assert world.propose().status_code == 422


def test_versions_count_up_within_a_cohort(world: World) -> None:
    world.deliver([world.report(1) for _ in range(3)])
    versions = [world.propose().json()["items"][0]["version"] for _ in range(3)]
    assert versions == [1, 2, 3]
    listed = world.call("GET", "/v1/cost-calibrations", "risk").json()["items"]
    assert [item["version"] for item in listed] == [3, 2, 1]
    assert all(item["drift"] == "NOT_ENOUGH_DATA" for item in listed)


def test_a_window_must_be_real(world: World) -> None:
    world.deliver([world.report()])
    assert world.propose(to=stamp(NOW + timedelta(hours=1))).status_code == 422
    assert world.propose(to=stamp(NOW - timedelta(days=2))).status_code == 422
    # Orders outside the window are not in it.
    assert world.propose(to=stamp(DAY - timedelta(hours=1))).status_code == 422
    assert world.propose(extra="field").status_code == 422


def test_a_person_with_the_right_role_decides_once(world: World) -> None:
    world.deliver([world.report()])
    [made] = world.propose().json()["items"]
    calibration_id = made["calibration_id"]
    for token in ("researcher", "trader", "compliance", "risk-other"):
        assert world.decide(calibration_id, token).status_code in (403, 404), token
    approved = world.decide(calibration_id, "risk")
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "APPROVED" and body["decided_at"] == stamp(NOW)
    assert body["decided_by"].startswith("usr_")
    assert body["decision_note"] == "Reviewed against the contract notes."
    # The summary itself is unchanged by the decision.
    unchanged = {k: v for k, v in body.items() if not k.startswith("deci") and k != "status"}
    assert unchanged == {
        k: v for k, v in made.items() if not k.startswith("deci") and k != "status"
    }
    assert world.decide(calibration_id, "admin", "REJECT").status_code == 409
    assert world.decide(new_id("calibration"), "risk").status_code == 404


def test_a_service_can_never_approve_or_propose(world: World) -> None:
    world.deliver([world.report()])
    [made] = world.propose().json()["items"]
    for token in ("tca", "oms", "research-service", "service-with-role"):
        assert world.decide(made["calibration_id"], token).status_code == 403, token
        assert world.propose(token=token).status_code == 403, token
        assert world.call("GET", "/v1/cost-calibrations", token).status_code == 403, token
    [still] = world.call("GET", "/v1/cost-calibrations", "risk").json()["items"]
    assert still["status"] == "PROPOSED"


def test_an_approval_never_changes_the_rates_voro_uses(world: World) -> None:
    def estimate() -> tuple[str | None, dict[str, str]]:
        made = estimate_costs(ORDER, ScheduleBook().for_venue("PAPER"))
        return made.fee_schedule_version, made.to_wire()

    before = estimate()
    world.deliver([world.report(25) for _ in range(40)])
    [made] = world.propose().json()["items"]
    assert made["drift"] == "DRIFT"
    assert world.decide(made["calibration_id"], "admin").json()["status"] == "APPROVED"
    assert estimate() == before
    assert before[0] == "paper-assumed@1" == learning.model_for("PAPER").version  # type: ignore[union-attr]


def test_no_single_trade_can_be_read_from_the_registry(world: World) -> None:
    reports = [world.report(3) for _ in range(3)]
    world.deliver(reports)
    world.propose()
    text = world.call("GET", "/v1/cost-calibrations", "admin").text
    for report in reports:
        for private in ("tca_id", "subject_id", "account_id", "instrument_id"):
            assert report[private] not in text
    # There is no operation that returns observations.
    paths = world.client.get("/openapi.json").json()["paths"]
    assert {
        p: sorted(methods)
        for p, methods in paths.items()
        if "cost-observ" in p or "calibration" in p
    } == {
        "/internal/v1/cost-observations": ["post"],
        "/v1/cost-calibrations": ["get", "post"],
        "/v1/cost-calibrations/{calibration_id}/decision": ["post"],
    }
    assert world.call("GET", "/internal/v1/cost-observations", "admin").status_code == 405


def test_another_workspace_sees_nothing(world: World) -> None:
    world.deliver([world.report()])
    [made] = world.propose().json()["items"]
    assert world.call("GET", "/v1/cost-calibrations", "risk-other").json()["items"] == []
    assert world.decide(made["calibration_id"], "risk-other").status_code == 404
    # Its own orders, and only those, are in its own calibration.
    other = world.event(world.report(7), tenant=world.tokens.other)
    world.call("POST", "/internal/v1/cost-observations", "tca-other", {"events": [other]})
    assert world.call("GET", "/v1/cost-calibrations", "risk-other").json()["items"] == []


def test_a_deployed_service_without_a_database_refuses() -> None:
    world = World()
    world.service._kept = None
    assert world.deliver([world.report()]).status_code == 503
    assert world.call("GET", "/v1/cost-calibrations", "risk").status_code == 503


# -- the stores --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    asyncio.run(
        migrate(
            db.service_dsn("research"), service="research", directory=cli.migrations_directory()
        )
    )
    return db


@pytest.fixture(params=["memory", "postgres"])
async def store(
    request: pytest.FixtureRequest, database: testing.TestDatabase
) -> AsyncIterator[CalibrationStore]:
    if request.param == "memory":
        yield InMemoryCalibrationStore()
        return
    pg = Database(database.service_dsn("research"), service="research")
    yield PostgresCalibrationStore(pg)
    await pg.close()


def record(n: int = 0) -> dict[str, Any]:
    return {
        "calibration_id": new_id("calibration"), "version": 0, "venue_id": "PAPER",
        "asset_class": "EQUITY", "currency": "INR", "status": "PROPOSED",
        "created_at": stamp(NOW + timedelta(seconds=n)), "simulated": True,
    }  # fmt: skip


async def test_observations_are_kept_exactly_once_per_tenant(store: CalibrationStore) -> None:
    tenant, other = new_id("tenant"), new_id("tenant")
    first, second = new_id("tca"), new_id("tca")
    odd = seen(Decimal("1.23"), turnover=Decimal("12345.67"))
    assert await store.add(tenant, first, None, odd) is True
    assert await store.add(tenant, first, None, seen(Decimal(9))) is False
    assert await store.add(other, first, None, seen(Decimal(9))) is True
    start, end = DAY - timedelta(hours=1), DAY + timedelta(hours=1)
    assert await store.window(tenant, PAPER, start, end) == [odd]
    assert await store.window(tenant, PAPER, start, DAY) == []
    assert await store.window(tenant, Cohort("NSE", "EQUITY", "INR"), start, end) == []
    assert await store.add(tenant, second, first, seen(Decimal(2))) is True
    assert await store.window(tenant, PAPER, start, end) == [seen(Decimal(2))]
    assert len(await store.window(other, PAPER, start, end)) == 1


async def test_versions_have_no_gaps_or_repeats_under_concurrency(store: CalibrationStore) -> None:
    tenant = new_id("tenant")
    kept = await asyncio.gather(*(store.register(tenant, PAPER, [record(n)]) for n in range(12)))
    assert sorted(r["version"] for [r] in kept) == list(range(1, 13))
    pair = await store.register(tenant, PAPER, [record(20), record(21)])
    assert [r["version"] for r in pair] == [13, 14]
    assert (await store.register(new_id("tenant"), PAPER, [record()]))[0]["version"] == 1
    assert [r["version"] for r in await store.all(tenant)][:2] == [14, 13]


async def test_a_decision_is_set_once_and_only_in_its_own_tenant(store: CalibrationStore) -> None:
    tenant = new_id("tenant")
    [made] = await store.register(tenant, PAPER, [record()])
    calibration_id = made["calibration_id"]
    assert await store.get(new_id("tenant"), calibration_id) is None
    assert await store.decide(new_id("tenant"), calibration_id, {"status": "APPROVED"}) is None
    results = await asyncio.gather(
        *(store.decide(tenant, calibration_id, {"status": s}) for s in ("APPROVED", "REJECTED"))
    )
    assert sum(r is not None for r in results) == 1
    winner = next(r for r in results if r is not None)
    assert await store.get(tenant, calibration_id) == winner


async def test_the_tables_are_closed_to_other_tenants_in_the_database(
    database: testing.TestDatabase,
) -> None:
    pg = Database(database.service_dsn("research"), service="research")
    store = PostgresCalibrationStore(pg)
    tenant, other = new_id("tenant"), new_id("tenant")
    await store.add(tenant, new_id("tca"), None, seen())
    await store.register(tenant, PAPER, [record()])
    try:
        for table in ("cost_observations", "cost_calibrations"):
            async with pg.tenant(other) as conn:
                rows = await (await conn.execute(f"SELECT * FROM {table}")).fetchall()
                assert rows == []
            async with pg.tenant(tenant) as conn:
                rows = await (await conn.execute(f"SELECT * FROM {table}")).fetchall()
                assert len(rows) == 1
    finally:
        await pg.close()
