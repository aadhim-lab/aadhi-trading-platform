"""The replay service through its API. The replay behaviour itself is proven scenario by
scenario in ``tests/acceptance/AT-20``; this covers the contract, access and failure paths.

Evidence for V3-28.09 (POST and GET replays, immutable scenario, no exposure side effects,
replay.completed/v1), V3-27.13 (replay workers have no order access) and V3-13.15.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_replay.main import SERVICE, create_app
from aadhi_replay.ports import DecisionNotFound, InMemoryReplayStore, PassportUnavailable
from aadhi_replay.service import ReplayService
from aadhi_sdk import conformance
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-28.09", "V3-27.13", "V3-13.15"), pytest.mark.at("AT-20")]

TENANT, OTHER, ACCOUNT = new_id("tenant"), new_id("tenant"), new_id("account")
CALLERS: dict[str, dict[str, Any]] = {
    "trader": {"tenant_id": TENANT, "roles": ["RETAIL_TRADER"], "account_ids": [ACCOUNT]},
    "stranger": {
        "tenant_id": TENANT,
        "roles": ["RETAIL_TRADER"],
        "account_ids": [new_id("account")],
    },
    "risk": {"tenant_id": TENANT, "roles": ["RISK_OFFICER"]},
    "other": {"tenant_id": OTHER, "roles": ["TENANT_ADMIN"], "account_ids": [ACCOUNT]},
}


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in CALLERS:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "mfa": True, "mode_ceiling": "PAPER", "actor_type": "USER", **CALLERS[token],
            }
        )  # fmt: skip


class Records:
    """Stands in for the Passport service: one decision of TENANT, not a VORO record."""

    def __init__(self) -> None:
        self.decision_id = new_id("decision")
        self.down = False
        self.calls = 0

    async def verified_events(self, tenant_id: str, decision_id: str, request_key: str) -> Any:
        self.calls += 1
        if self.down:
            raise PassportUnavailable("down")
        if (tenant_id, decision_id) != (TENANT, self.decision_id):
            raise DecisionNotFound
        event = {
            "decision_id": decision_id, "event_type": "CANDIDATE_ADMITTED", "event_hash": "ab" * 32,
            "event_time": "2026-12-23T09:30:00Z",
            "payload": {"account_scope": ACCOUNT, "decision_code": "RECEIVED", "policy_version": "manual@1"},
        }  # fmt: skip
        return [event], {"valid": True, "status": "VALID"}


@pytest.fixture
def records() -> Records:
    return Records()


@pytest.fixture
def store() -> InMemoryReplayStore:
    return InMemoryReplayStore()


@pytest.fixture
def client(records: Records, store: InMemoryReplayStore) -> TestClient:
    return TestClient(create_app(replay=ReplayService(store, records), token_verifier=Tokens()))


def post(
    client: TestClient,
    body: dict[str, Any],
    token: str = "trader",
    key: str = "replay-test-key-0001",
) -> Any:
    return client.post(
        "/v1/replays",
        json=body,
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
    )


def test_it_serves_exactly_its_contract() -> None:
    app = create_app()
    conformance.assert_implements(app, SERVICE, phase=None)
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok", "service": SERVICE}
    assert client.get("/version").json()["live_trading_enabled"] is False
    assert (
        client.post("/v1/replays", json={}, headers={"Idempotency-Key": "k" * 20}).status_code
        == 401
    )


async def test_a_replay_is_created_once_kept_and_announced(
    client: TestClient, records: Records, store: InMemoryReplayStore
) -> None:
    body = {"decision_id": records.decision_id, "replay_type": "EVIDENCE", "seed": 7}
    created = post(client, body)
    assert created.status_code == 202
    job = created.json()
    models.ScenarioJob.model_validate(job)
    # A record VORO did not write cannot be re-run, and the replay says so.
    assert (job["status"], job["unverifiable_reason"], job["seed"]) == (
        "UNVERIFIABLE",
        "NOT_PROVIDED",
        7,
    )
    assert job["simulated"] is True and "account_scope" not in job

    assert post(client, body).json() == job and records.calls == 1, (
        "the same request is not run twice"
    )
    assert post(client, {**body, "seed": 8}).json()["code"] == "IDEMPOTENCY_CONFLICT"
    fetched = client.get(
        f"/v1/replays/{job['replay_id']}", headers={"Authorization": "Bearer risk"}
    )
    assert fetched.json() == job

    (raw,) = await store.outbox(TENANT)
    envelope, payload = parse_event(raw)
    assert (envelope.event_type, envelope.producer, envelope.tenant_id) == (
        "replay.completed/v1",
        "replay",
        TENANT,
    )
    assert (
        envelope.partition_key == records.decision_id
        and payload.to_wire()["replay_id"] == job["replay_id"]
    )


def test_only_those_who_may_see_the_account_may_replay_its_decisions(
    client: TestClient, records: Records
) -> None:
    body = {"decision_id": records.decision_id, "replay_type": "EVIDENCE"}
    assert post(client, body, "stranger", "replay-stranger-key-01").status_code == 403
    assert post(client, body, "other", "replay-other-key-00001").status_code == 404, (
        "another tenant finds nothing"
    )
    job = post(client, body).json()
    assert post(client, body, "stranger").status_code == 403, "nor through someone else's key"
    path = f"/v1/replays/{job['replay_id']}"
    assert client.get(path, headers={"Authorization": "Bearer stranger"}).status_code == 403
    assert client.get(path, headers={"Authorization": "Bearer other"}).status_code == 404
    assert client.get(path).status_code == 401
    assert (
        client.get(
            f"/v1/replays/{new_id('replay')}", headers={"Authorization": "Bearer trader"}
        ).status_code
        == 404
    )


def test_requests_it_cannot_serve_are_refused_plainly(client: TestClient, records: Records) -> None:
    counterfactual = post(
        client, {"decision_id": records.decision_id, "replay_type": "COUNTERFACTUAL"}
    )
    assert (counterfactual.status_code, counterfactual.json()["code"]) == (
        422,
        "VALIDATION_FAILED",
    )
    assert "needs an alternative" in counterfactual.json()["detail"]
    assert records.calls == 0
    assert (
        post(
            client,
            {"decision_id": new_id("decision"), "replay_type": "EVIDENCE"},
            key="replay-missing-key-001",
        ).status_code
        == 404
    )
    for body in [
        {},
        {"decision_id": "42", "replay_type": "EVIDENCE"},
        {"decision_id": records.decision_id, "replay_type": "EVIDENCE", "tenant_id": OTHER},
    ]:
        assert post(client, body, key="replay-invalid-key-001").status_code == 422
    records.down = True
    down = post(
        client,
        {"decision_id": records.decision_id, "replay_type": "EVIDENCE"},
        key="replay-down-key-000001",
    )
    assert (down.status_code, down.json()["code"]) == (503, "DEPENDENCY_UNAVAILABLE")


def test_without_a_passport_service_replay_is_unavailable() -> None:
    client = TestClient(create_app(token_verifier=Tokens()))
    refused = post(client, {"decision_id": new_id("decision"), "replay_type": "EVIDENCE"})
    assert refused.status_code == 503
