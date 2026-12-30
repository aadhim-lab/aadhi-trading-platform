"""Governed changes of the cost model VORO prices with.

Evidence for V3-31.03: a model changes only through a holdout, a signed promotion by a
second person, a canary and, when needed, a rollback; nothing changes itself.

The second cost schedule version used here exists only in these tests. It is the paper
schedule with a higher stamp duty, so that it is closer to the recorded costs the tests
make up.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_research import cli
from aadhi_research.main import create_app
from aadhi_research.voro import learning, releases
from aadhi_research.voro.calibration import CalibrationService, InMemoryCalibrationStore
from aadhi_research.voro.costs import PAPER_SCHEDULE, SCHEDULES, ScheduleBook
from aadhi_research.voro.learning import Cohort, Observation
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.releases import (
    InMemoryReleaseStore,
    OpenChangeExists,
    PostgresReleaseStore,
    ReleaseService,
    ReleaseStore,
)
from aadhi_research.voro.service import VoroService
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-31.03")]

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
PAPER = Cohort("PAPER", "EQUITY", "INR")
TURNOVER = Decimal("100000")
V1 = PAPER_SCHEDULE
V2 = dataclasses.replace(
    V1, version="paper-assumed@2-test", stamp_duty_buy_rate=V1.stamp_duty_buy_rate + Decimal("0.0006")
)  # fmt: skip
"""Six basis points dearer on a purchase than version 1."""
RELEASED = {**SCHEDULES, ("PAPER", V2.version): V2}


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def seen(extra_bps: Decimal | int, at: datetime, *, recorded: bool = True) -> Observation:
    """A purchase whose recorded fees are version 1's figure plus ``extra_bps``."""
    version, explicit, slippage = learning.expected_one_way(
        V1, side="BUY", turnover=TURNOVER, asset_class="EQUITY", currency="INR"
    )
    assert explicit is not None
    return Observation(
        cohort=PAPER, side="BUY", turnover=TURNOVER, executed_at=at, cost_model_version=version,
        expected_explicit=explicit,
        actual_explicit=explicit + TURNOVER * Decimal(extra_bps) / 10000 if recorded else None,
        expected_slippage=slippage, actual_slippage=None, intended_quantity=Decimal(100),
        executed_quantity=Decimal(100), simulated=True,
    )  # fmt: skip


# -- the rules -----------------------------------------------------------------------------


def test_the_holdout_passes_only_when_the_new_version_is_closer() -> None:
    at = T0
    closer = releases.holdout([seen(4 + n % 5, at) for n in range(40)], V1, V2, PAPER)
    assert closer["passes"] is True and closer["reasons"] == []
    assert (closer["observations"], closer["current_error_bps"], closer["target_error_bps"]) == (
        40, "6.0000", "0.0000",
    )  # fmt: skip
    # An average just below nothing is "0.0000" and not "-0.0000", here as in the signed record.
    near = releases.holdout([seen(Decimal("5.99999"), at) for _ in range(40)], V1, V2, PAPER)
    assert near["passes"] is True and near["target_error_bps"] == "0.0000"
    # Version 1 already matches these orders: version 2 would be six basis points too dear.
    worse = releases.holdout([seen(0, at) for _ in range(40)], V1, V2, PAPER)
    assert worse["passes"] is False and worse["reasons"] == ["HOLDOUT_NOT_BETTER"]
    assert worse["target_error_bps"] == "-6.0000"
    # The same distance on the other side is not closer either.
    level = releases.holdout([seen(3, at) for _ in range(40)], V1, V2, PAPER)
    assert level["passes"] is False


def test_a_small_holdout_or_one_without_recorded_costs_proves_nothing() -> None:
    few = releases.holdout([seen(6, T0) for _ in range(releases.MIN_HOLDOUT - 1)], V1, V2, PAPER)
    assert few["passes"] is False and few["reasons"] == ["HOLDOUT_TOO_SMALL"]
    assert few["current_error_bps"] is None and few["target_error_bps"] is None
    unrecorded = [seen(6, T0, recorded=False) for _ in range(60)]
    assert releases.holdout(unrecorded, V1, V2, PAPER)["observations"] == 0


def test_only_a_change_in_force_prices_and_a_canary_prices_its_share() -> None:
    # A fixed ID, so the share below is the same on every run and never fails by chance.
    change = {"model_change_id": "mch_fixed", "from_version": "a", "to_version": "b"}
    keys = [f"key-{n}" for n in range(2000)]
    for status in ("PROPOSED", "REJECTED", "ROLLED_BACK"):
        assert {releases.priced_with({**change, "status": status}, k) for k in keys} == {None}
    assert releases.priced_with(None, "k") is None
    assert {releases.priced_with({**change, "status": "ACTIVE"}, k) for k in keys} == {"b"}
    canary = {**change, "status": "CANARY", "canary_percent": 10}
    share = sum(releases.priced_with(canary, k) == "b" for k in keys)
    assert 150 < share < 250, share
    # The same candidate always gets the same version, so a retry never reprices it.
    assert [releases.priced_with(canary, k) for k in keys] == [
        releases.priced_with(canary, k) for k in keys
    ]


@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=1, max_value=49), st.text(min_size=1, max_size=40))
def test_a_larger_canary_never_takes_a_candidate_out(percent: int, key: str) -> None:
    change = {"model_change_id": "mch_fixed", "from_version": "a", "to_version": "b"}
    small = releases.priced_with({**change, "status": "CANARY", "canary_percent": percent}, key)
    large = releases.priced_with({**change, "status": "CANARY", "canary_percent": percent + 1}, key)
    assert small == "a" or large == "b"
    assert 0 <= releases.canary_bucket("mch_fixed", key) < 100


# -- the operations ------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Tokens:
    def __init__(self) -> None:
        self.callers: dict[str, dict[str, Any]] = {}

    def add(self, token: str, tenant_id: str, **claims: Any) -> None:
        self.callers[token] = {"tenant_id": tenant_id, "sub": new_id("user"), **claims}

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "roles": [], "mfa": True, "mode_ceiling": "PAPER", "actor_type": "USER",
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class World:
    def __init__(self) -> None:
        self.clock = Clock()
        self.tenant, self.other = new_id("tenant"), new_id("tenant")
        self.account = new_id("account")
        tokens = self.tokens = Tokens()
        for name, role in (
            ("researcher", "RESEARCHER"), ("officer", "RISK_OFFICER"), ("admin", "TENANT_ADMIN"),
            ("compliance", "COMPLIANCE_OFFICER"),
        ):  # fmt: skip
            tokens.add(name, self.tenant, roles=[role])
        tokens.add("trader", self.tenant, roles=["RETAIL_TRADER"], account_ids=[self.account])
        tokens.add("officer-other", self.other, roles=["RISK_OFFICER"])
        tokens.add("bot", self.tenant, actor_type="SERVICE", scopes=["service:research"])
        tokens.add("tca", self.tenant, actor_type="SERVICE", scopes=["service:tca"])
        for tenant in (self.tenant, self.other):
            tokens.add(f"research@{tenant}", tenant, actor_type="SERVICE", scopes=["service:research"])  # fmt: skip
        key = generate_signing_key(T0 - timedelta(days=1))
        passport_app = create_passport_app(
            signing_key=key, keys=KeyRing([key.public_record()]), token_verifier=tokens,
            clock=self.clock,
        )  # fmt: skip
        self.passport = TestClient(passport_app)
        self.passport_down = False

        async def gate(request: httpx.Request) -> None:
            if self.passport_down:
                raise httpx.ConnectError("passport is down", request=request)

        async def token_for(tenant_id: str) -> str:
            return f"research@{tenant_id}"

        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=passport_app), base_url="http://passport",
            event_hooks={"request": [gate]},
        )  # fmt: skip
        port = HttpPassportPort(http, token_for)
        book = ScheduleBook(released=RELEASED)
        self.observations = InMemoryCalibrationStore()
        self.changes = InMemoryReleaseStore()
        self.releases = ReleaseService(
            self.changes, self.observations, port, schedules=book, clock=self.clock
        )
        voro = VoroService(
            InMemoryCandidateStore(), port, schedules=book, clock=self.clock,
            releases=self.releases,
        )  # fmt: skip
        self.client = TestClient(
            create_app(
                voro=voro,
                calibrations=CalibrationService(self.observations, None, clock=self.clock),
                releases=self.releases,
                token_verifier=tokens,
            )
        )
        self._n = 0

    def call(self, method: str, path: str, token: str, body: Any = None) -> Any:
        self._n += 1
        headers = {"Authorization": f"Bearer {token}"}
        if method == "POST":
            headers["Idempotency-Key"] = f"model-change-key-{self._n:08d}"
        return self.client.request(method, path, json=body, headers=headers)

    def orders(self, extra_bps: int, count: int = 40, *, recorded: bool = True) -> None:
        """Executed orders an hour before now."""
        at = self.clock.now - timedelta(hours=1)
        for _ in range(count):
            kept = self.observations.add(
                self.tenant, new_id("tca"), None, seen(extra_bps, at, recorded=recorded)
            )
            assert asyncio.run(kept) is True

    def calibration(self, *, approve: bool = True) -> str:
        """A calibration over the last day, approved by the risk officer."""
        now = self.clock.now
        window = {
            "venue_id": "PAPER", "asset_class": "EQUITY", "currency": "INR",
            "from": stamp(now - timedelta(days=1)), "to": stamp(now),
        }  # fmt: skip
        made = self.call("POST", "/v1/cost-calibrations", "researcher", window)
        assert made.status_code == 201, made.text
        calibration_id = str(made.json()["items"][0]["calibration_id"])
        if approve:
            path = f"/v1/cost-calibrations/{calibration_id}/decision"
            assert self.call("POST", path, "officer", {"decision": "APPROVE"}).status_code == 200
        return calibration_id

    def ready(self) -> str:
        """An approved calibration that found version 1 six basis points too low, and a
        day of later orders that say the same."""
        self.orders(6)
        calibration_id = self.calibration()
        self.clock.now += timedelta(days=1)
        self.orders(6)
        return calibration_id

    def propose(self, calibration_id: str, token: str = "researcher", **more: Any) -> Any:
        body = {"calibration_id": calibration_id, "to_version": V2.version, **more}
        return self.call("POST", "/v1/model-changes", token, body)

    def step(self, change: str, action: str, token: str = "officer", **more: Any) -> Any:
        path = f"/v1/model-changes/{change}/transitions"
        return self.call("POST", path, token, {"action": action, **more})

    def priced(self, count: int = 200) -> list[str]:
        """The cost schedule version each of ``count`` new candidates was priced with."""
        versions = []
        for _ in range(count):
            now = self.clock.now
            body = {
                "account_id": self.account, "strategy_version": "momentum@3",
                "instrument_id": new_id("instrument"), "venue_id": "PAPER", "asset_class": "EQUITY",
                "side": "BUY", "quantity": "100", "currency": "INR",
                "quote": {"as_of": stamp(now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000", "snapshot_id": "q-1"},
                "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
                "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "model_version": "trend-model@2",
                "feature_snapshot_id": "snap-7", "observation_time": stamp(now),
                "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
            }  # fmt: skip
            answer = self.call("POST", "/internal/v1/opportunities", "bot", body)
            assert answer.status_code == 201, answer.text
            versions.append(str(answer.json()["candidate"]["assumptions_id"]))
        return versions

    def signed(self, record_id: str, token: str = "compliance") -> list[dict[str, Any]]:
        answer = self.passport.get(
            f"/v1/model-change-records/{record_id}", headers={"Authorization": f"Bearer {token}"}
        )
        assert answer.status_code == 200, answer.text
        return answer.json()["events"]  # type: ignore[no-any-return]


@pytest.fixture
def world() -> World:
    return World()


@pytest.mark.at("AT-27")
def test_a_change_goes_from_holdout_to_signed_promotion_canary_and_completion(world: World) -> None:
    calibration_id = world.ready()
    assert set(world.priced(20)) == {V1.version}

    proposed = world.propose(calibration_id, note="Stamp duty rose.")
    assert proposed.status_code == 201, proposed.text
    change = proposed.json()
    assert change["model_change_id"].startswith("mch_") and change["status"] == "PROPOSED"
    assert (change["from_version"], change["to_version"]) == (V1.version, V2.version)
    assert (change["venue_id"], change["asset_class"], change["currency"]) == ("PAPER", "EQUITY", "INR")  # fmt: skip
    assert change["rules_version"] == releases.RULES and change["statement"] == releases.STATEMENT
    assert change["simulated"] is True and change["calibration_id"] == calibration_id
    held_out = change["holdout"]
    assert held_out["passes"] is True and held_out["observations"] == 40
    assert (held_out["current_error_bps"], held_out["target_error_bps"]) == ("6.0000", "0.0000")
    # The holdout starts where the calibration's window ended: orders it never saw.
    assert held_out["from"] == stamp(T0) and held_out["to"] == stamp(world.clock.now)
    # Proposing prices nothing.
    assert set(world.priced(20)) == {V1.version}

    promoted = world.step(change["model_change_id"], "PROMOTE", canary_percent=20)
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "CANARY" and promoted.json()["canary_percent"] == 20
    assert promoted.json()["promoted_by"] != change["created_by"]
    during = world.priced(300)
    assert set(during) == {V1.version, V2.version}
    assert 30 < during.count(V2.version) < 95, during.count(V2.version)

    # Not before the canary has run for a day.
    world.clock.now += timedelta(hours=23)
    early = world.step(change["model_change_id"], "COMPLETE")
    assert early.status_code == 409 and "24 hours" in early.json()["detail"]
    world.clock.now += timedelta(hours=1)
    done = world.step(change["model_change_id"], "COMPLETE", "admin")
    assert done.status_code == 200 and done.json()["status"] == "ACTIVE"
    assert set(world.priced(40)) == {V2.version}

    events = world.signed(change["record_id"])
    assert [e["event_type"] for e in events] == ["MODEL_CHANGE"] * 3
    assert [e["payload"]["action"] for e in events] == ["PROPOSED", "PROMOTED", "COMPLETED"]
    assert all(e["signature"] and e["payload"]["simulated"] is True for e in events)
    assert events[0]["payload"]["holdout"]["target_error_bps"] == "0.0000"
    assert events[0]["payload"]["actor"] == change["created_by"]
    assert events[1]["payload"]["actor"] == promoted.json()["promoted_by"]
    assert events[1]["payload"]["canary_percent"] == 20
    listed = world.call("GET", "/v1/model-changes", "compliance").json()
    assert listed == {"items": [done.json()], "simulated": True}


@pytest.mark.at("AT-27")
def test_a_rollback_returns_pricing_to_the_version_before_at_once(world: World) -> None:
    change = world.propose(world.ready()).json()
    world.step(change["model_change_id"], "PROMOTE", canary_percent=50)
    assert V2.version in world.priced(60)
    # One person is enough, the proposer included, and there is no waiting.
    back = world.step(change["model_change_id"], "ROLL_BACK", note="Fees misread.")
    assert back.status_code == 200, back.text
    assert back.json()["status"] == "ROLLED_BACK" and back.json()["note"] == "Fees misread."
    assert set(world.priced(60)) == {V1.version}
    assert world.signed(change["record_id"])[-1]["payload"]["action"] == "ROLLED_BACK"
    # Nothing follows a rollback.
    for action in ("PROMOTE", "COMPLETE", "REJECT", "ROLL_BACK"):
        assert world.step(change["model_change_id"], action, canary_percent=10).status_code == 409

    # An active change is rolled back the same way.
    world.orders(6)
    second = world.propose(change["calibration_id"]).json()
    world.step(second["model_change_id"], "PROMOTE", canary_percent=10)
    world.clock.now += timedelta(days=1)
    assert world.step(second["model_change_id"], "COMPLETE").json()["status"] == "ACTIVE"
    assert set(world.priced(30)) == {V2.version}
    assert world.step(second["model_change_id"], "ROLL_BACK", "admin").status_code == 200
    assert set(world.priced(30)) == {V1.version}


def test_a_proposal_without_a_supporting_holdout_is_refused_and_nothing_is_kept(
    world: World,
) -> None:
    world.orders(6)
    calibration_id = world.calibration()
    world.clock.now += timedelta(days=1)
    # No orders after the calibration's window yet.
    small = world.propose(calibration_id)
    assert small.status_code == 422 and small.json()["reason_codes"] == ["HOLDOUT_TOO_SMALL"]
    # Later orders that version 1 already matches.
    world.orders(0)
    worse = world.propose(calibration_id)
    assert worse.status_code == 422 and worse.json()["reason_codes"] == ["HOLDOUT_NOT_BETTER"]
    assert world.call("GET", "/v1/model-changes", "officer").json()["items"] == []
    assert set(world.priced(10)) == {V1.version}


def test_a_proposal_needs_an_approved_calibration_and_a_released_version(world: World) -> None:
    world.orders(6)
    pending = world.calibration(approve=False)
    world.clock.now += timedelta(days=1)
    world.orders(6)
    assert world.propose(pending).status_code == 409
    assert world.propose(new_id("calibration")).status_code == 404
    path = f"/v1/cost-calibrations/{pending}/decision"
    assert world.call("POST", path, "officer", {"decision": "APPROVE"}).status_code == 200
    assert world.propose(pending, to_version="paper-assumed@9").status_code == 422
    assert world.propose(pending, to_version=V1.version).status_code == 422
    assert world.propose(pending, to_version=V2.version, tenant_id=world.other).status_code == 422
    assert world.propose(pending).status_code == 201
    # One open change per venue.
    assert world.propose(pending).status_code == 409


def test_every_step_is_a_person_s_and_promotion_needs_a_second_person(world: World) -> None:
    calibration_id = world.ready()
    for token in ("trader", "compliance", "bot", "tca"):
        assert world.propose(calibration_id, token).status_code == 403
    change = world.propose(calibration_id, "officer").json()
    name = change["model_change_id"]
    # The proposer cannot promote their own change, and nobody without the role can.
    own = world.step(name, "PROMOTE", "officer", canary_percent=10)
    assert own.status_code == 409 and "cannot promote" in own.json()["detail"]
    for token in ("researcher", "trader", "compliance", "bot", "tca"):
        assert world.step(name, "PROMOTE", token, canary_percent=10).status_code == 403
        assert world.step(name, "ROLL_BACK", token).status_code == 403
    assert world.step(name, "PROMOTE", "admin").status_code == 422, "a canary needs its share"
    assert world.step(name, "PROMOTE", "admin", canary_percent=51).status_code == 422
    assert world.step(name, "PROMOTE", "admin", canary_percent=0).status_code == 422
    assert world.step(name, "COMPLETE", "admin").status_code == 409, "no canary yet"
    assert world.step(name, "ROLL_BACK", "admin").status_code == 409, "nothing to roll back"
    assert world.step(name, "PROMOTE", "admin", canary_percent=10).status_code == 200
    assert world.step(name, "REJECT", "admin").status_code == 409
    # Who may read it.
    assert world.call("GET", "/v1/model-changes", "trader").status_code == 403
    assert world.call("GET", "/v1/model-changes", "bot").status_code == 403
    assert world.call("GET", "/v1/model-changes", "researcher").status_code == 200
    assert world.client.get("/v1/model-changes").status_code == 401


def test_a_rejected_proposal_prices_nothing_and_leaves_the_venue_free(world: World) -> None:
    calibration_id = world.ready()
    change = world.propose(calibration_id).json()
    rejected = world.step(change["model_change_id"], "REJECT")
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert rejected.json()["closed_by"] and set(world.priced(10)) == {V1.version}
    assert world.signed(change["record_id"])[-1]["payload"]["action"] == "REJECTED"
    assert world.propose(calibration_id).status_code == 201


def test_another_workspace_neither_sees_nor_moves_nor_is_priced_by_a_change(world: World) -> None:
    change = world.propose(world.ready()).json()
    name = change["model_change_id"]
    assert world.call("GET", "/v1/model-changes", "officer-other").json()["items"] == []
    assert world.step(name, "PROMOTE", "officer-other", canary_percent=50).status_code == 404
    world.step(name, "PROMOTE", canary_percent=50)
    world.clock.now += timedelta(days=1)
    world.step(name, "COMPLETE")
    assert asyncio.run(world.releases.version_for(world.tenant, "PAPER", "k")) == V2.version
    assert asyncio.run(world.releases.version_for(world.other, "PAPER", "k")) is None
    assert asyncio.run(world.releases.version_for(world.tenant, "NSE", "k")) is None
    headers = {"Authorization": "Bearer officer-other"}
    path = f"/v1/model-change-records/{change['record_id']}"
    assert world.passport.get(path, headers=headers).status_code == 404


def test_a_step_that_cannot_be_signed_does_not_happen(world: World) -> None:
    calibration_id = world.ready()
    world.passport_down = True
    assert world.propose(calibration_id).status_code == 503
    assert world.call("GET", "/v1/model-changes", "officer").json()["items"] == []
    world.passport_down = False
    change = world.propose(calibration_id).json()
    world.passport_down = True
    assert world.step(change["model_change_id"], "PROMOTE", canary_percent=50).status_code == 503
    world.passport_down = False
    [listed] = world.call("GET", "/v1/model-changes", "officer").json()["items"]
    assert listed["status"] == "PROPOSED" and len(world.signed(change["record_id"])) == 1
    # Asked again, the step is signed once and taken.
    assert world.step(change["model_change_id"], "PROMOTE", canary_percent=50).status_code == 200
    assert len(world.signed(change["record_id"])) == 2


def test_voro_prices_nothing_when_the_registry_cannot_answer(world: World) -> None:
    class Broken:
        async def in_force(self, tenant_id: str, venue_id: str) -> None:
            raise RuntimeError("database is down")

    world.releases._kept = Broken()  # type: ignore[assignment]
    now = world.clock.now
    body = {
        "account_id": world.account, "strategy_version": "momentum@3",
        "instrument_id": new_id("instrument"), "venue_id": "PAPER", "asset_class": "EQUITY",
        "side": "BUY", "quantity": "100", "currency": "INR", "eligibility_status": "ELIGIBLE",
        "observation_time": stamp(now), "expiry_time": stamp(now + timedelta(minutes=5)),
        "mode": "PAPER",
    }  # fmt: skip
    assert world.call("POST", "/internal/v1/opportunities", "bot", body).status_code == 503


def test_a_version_in_force_that_this_build_does_not_hold_is_never_substituted() -> None:
    class Elsewhere:
        async def version_for(self, tenant_id: str, venue_id: str, key: str) -> str:
            return "paper-assumed@7"

    voro = VoroService(InMemoryCandidateStore(), None, releases=Elsewhere())  # type: ignore[arg-type]
    with pytest.raises(ApiError) as refused:
        asyncio.run(voro._book(new_id("tenant"), "PAPER", "k"))
    assert refused.value.status == 503


def test_without_a_store_nothing_can_be_proposed_and_the_default_prices() -> None:
    service = ReleaseService(None, None, None)  # type: ignore[arg-type]
    assert asyncio.run(service.version_for(new_id("tenant"), "PAPER", "k")) is None
    tokens = Tokens()
    tokens.add("officer", new_id("tenant"), roles=["RISK_OFFICER"])
    client = TestClient(create_app(token_verifier=tokens))
    headers = {"Authorization": "Bearer officer"}
    assert client.get("/v1/model-changes", headers=headers).status_code == 503


# -- the stores ----------------------------------------------------------------------------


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
) -> AsyncIterator[ReleaseStore]:
    if request.param == "memory":
        yield InMemoryReleaseStore()
        return
    pg = Database(database.service_dsn("research"), service="research")
    yield PostgresReleaseStore(pg)
    await pg.close()


def record(venue: str = "PAPER", n: int = 0) -> dict[str, Any]:
    return {
        "model_change_id": new_id("model_change"), "venue_id": venue, "status": "PROPOSED",
        "from_version": "a", "to_version": "b", "canary_percent": None,
        "created_at": stamp(T0 + timedelta(seconds=n)), "promoted_at": None,
    }  # fmt: skip


async def test_a_venue_has_one_open_change_and_each_workspace_its_own(store: ReleaseStore) -> None:
    tenant, other = new_id("tenant"), new_id("tenant")
    first = await store.create(tenant, record())
    with pytest.raises(OpenChangeExists):
        await store.create(tenant, record())
    await store.create(tenant, record("NSE", 1))
    await store.create(other, record())
    assert await store.get(other, first["model_change_id"]) is None
    assert await store.get(tenant, first["model_change_id"]) == first
    assert [r["venue_id"] for r in await store.all(tenant)] == ["NSE", "PAPER"]
    assert await store.in_force(tenant, "PAPER") is None
    # A step is taken once, from the status it expects.
    promoted = {"status": "CANARY", "canary_percent": 10, "promoted_at": stamp(T0)}
    name = first["model_change_id"]
    assert await store.move(other, name, ["PROPOSED"], promoted) is None
    moved = await asyncio.gather(*(store.move(tenant, name, ["PROPOSED"], promoted) for _ in range(6)))  # fmt: skip
    assert sum(m is not None for m in moved) == 1
    assert (await store.in_force(tenant, "PAPER") or {})["model_change_id"] == name
    assert await store.in_force(other, "PAPER") is None
    with pytest.raises(OpenChangeExists):
        await store.create(tenant, record())
    done = {"status": "ACTIVE"}
    assert (await store.move(tenant, name, ["CANARY"], done) or {})["status"] == "ACTIVE"
    # Active, the venue is free for the next change, and the latest promoted one prices.
    later = await store.create(tenant, record(n=5))
    after = {"status": "CANARY", "canary_percent": 5, "promoted_at": stamp(T0 + timedelta(days=2))}
    await store.move(tenant, later["model_change_id"], ["PROPOSED"], after)
    assert (await store.in_force(tenant, "PAPER") or {})["model_change_id"] == later["model_change_id"]  # fmt: skip
    await store.move(tenant, later["model_change_id"], ["CANARY", "ACTIVE"], {"status": "ROLLED_BACK"})  # fmt: skip
    assert (await store.in_force(tenant, "PAPER") or {})["model_change_id"] == name
