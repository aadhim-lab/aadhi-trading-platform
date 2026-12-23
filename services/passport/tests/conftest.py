"""Shared pieces for the Passport tests: a stand-in token verifier, a movable clock and
builders for the payloads other services send.

The ``world`` fixture runs every test that uses it twice: once with the in-memory store and
once with the real PostgreSQL store, on a throwaway server with the service's own role and
migrations."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_passport import cli
from aadhi_passport.keys import KeyRing, SigningKey, generate_signing_key
from aadhi_passport.main import create_app
from aadhi_passport.pgstore import PostgresPassportStore
from aadhi_passport.store import InMemoryPassportStore, PassportStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
ALL_WRITERS = ["service:research", "service:risk", "service:oms", "service:ledger"]


def wire(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeVerifier:
    """Stands in for the control service's verifier (WP-02). The token text picks the caller."""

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


@dataclass
class World:
    """One running service with two tenants and the callers the tests need."""

    client: TestClient
    clock: Clock
    store: PassportStore
    signing_key: SigningKey
    keys: KeyRing
    tenant: str
    other_tenant: str
    account: str
    _counter: int = field(default=0)

    def key(self) -> str:
        self._counter += 1
        return f"passport-test-key-{self._counter:08d}"

    def headers(self, token: str, *, idempotent: bool = False) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if idempotent:
            headers["Idempotency-Key"] = self.key()
        return headers

    def append(
        self,
        decision_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        token: str = "svc",
        event_time: datetime | None = None,
        supersedes: int | None = None,
        key: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            "decision_id": decision_id,
            "event_type": event_type,
            "event_time": wire(event_time or self.clock.now),
            "payload": payload,
        }
        if supersedes is not None:
            body["supersedes_sequence"] = supersedes
        headers = self.headers(token)
        headers["Idempotency-Key"] = key or self.key()
        return self.client.post("/internal/v1/passport/events", json=body, headers=headers)

    def must_append(
        self, decision_id: str, event_type: str, payload: dict[str, Any], **kw: Any
    ) -> dict[str, Any]:
        response = self.append(decision_id, event_type, payload, **kw)
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    # -- payload builders ------------------------------------------------------------

    def candidate(self, decision_id: str | None = None, **overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "candidate_id": new_id("candidate"),
            "decision_id": decision_id or new_id("decision"),
            "tenant_id": self.tenant,
            "account_scope": self.account,
            "strategy_version": "momentum@3",
            "instrument_ids": [new_id("instrument")],
            "venue_ids": ["PAPER"],
            "side": "BUY",
            "observation_time": wire(self.clock.now - timedelta(seconds=2)),
            "expiry_time": wire(self.clock.now + timedelta(minutes=5)),
            "feature_snapshot_id": "snap-001",
            "model_version": "voro-rules@1",
            "gross_edge": {"amount": "125.50", "currency": "INR"},
            "net_edge": {"amount": "80.25", "currency": "INR"},
            "confidence": "0.71",
            "policy_version": "policy@7",
            "eligibility_status": "ELIGIBLE",
            "decision_code": "RECEIVED",
            "decision_reason": "OK",
            "candidate_hash": "ab" * 32,
            "trace_id": "trace-1",
            "mode": "PAPER",
            "simulated": True,
        }
        payload.update(overrides)
        return payload

    def attestation(self, candidate: dict[str, Any], **overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attestation_id": new_id("attestation"),
            "candidate_id": candidate["candidate_id"],
            "candidate_hash": candidate["candidate_hash"],
            "validator_identity": "validator@1",
            "checklist_version": "checks@2",
            "inputs_hash": "cd" * 32,
            "result": "ATTESTED",
            "reason_codes": ["OK"],
            "attested_at": wire(self.clock.now),
            "expires_at": wire(self.clock.now + timedelta(minutes=2)),
        }
        payload.update(overrides)
        return payload

    def risk(self, outcome: str = "APPROVED", **overrides: Any) -> dict[str, Any]:
        approved = outcome == "APPROVED"
        payload: dict[str, Any] = {
            "risk_decision_id": new_id("risk_decision"),
            "account_id": self.account,
            "intent_id": new_id("intent"),
            "intent_hash": "ef" * 32,
            "outcome": outcome,
            "reason_codes": ["OK"] if approved else ["RISK_LIMIT"],
            "checks": [],
            "policy_version": 7,
            "kill_epoch": 0,
            "decided_at": wire(self.clock.now),
            "expires_at": wire(self.clock.now + timedelta(seconds=30)) if approved else None,
            "mode": "PAPER",
            "simulated": True,
        }
        payload.update(overrides)
        return payload

    def admitted(self, **overrides: Any) -> tuple[str, dict[str, Any]]:
        candidate = self.candidate(**overrides)
        self.must_append(candidate["decision_id"], "CANDIDATE_ADMITTED", candidate)
        return candidate["decision_id"], candidate

    def approved(self) -> tuple[str, dict[str, Any]]:
        """A decision taken all the way to a signed approval."""
        decision_id, candidate = self.admitted()
        self.must_append(decision_id, "VALIDATION_ATTESTED", self.attestation(candidate))
        self.must_append(
            decision_id,
            "ELIGIBILITY_CHECKED",
            {"eligibility_status": "ELIGIBLE", "reason_codes": ["OK"]},
        )
        self.must_append(
            decision_id,
            "PROPOSED",
            {"cost_estimate_ref": "cost-9", "uncertainty": "0.12", "mandate_ref": "man-1"},
        )
        self.must_append(decision_id, "RISK_DECIDED", self.risk())
        self.must_append(
            decision_id,
            "DECISION_MADE",
            {"decision_code": "APPROVED", "reason_codes": ["OK"], "decided_by": "voro-rules@1"},
        )
        return decision_id, candidate

    def manifest(self, decision_id: str, token: str = "trader") -> dict[str, Any]:
        created = self.client.post(
            f"/v1/decisions/{decision_id}/exports",
            json={"formats": ["JSON_MANIFEST"]},
            headers=self.headers(token, idempotent=True),
        )
        assert created.status_code == 202, created.text
        url = created.json()["download_urls"]["JSON_MANIFEST"]
        return self.client.get(url, headers=self.headers(token)).json()  # type: ignore[no-any-return]


WorldFactory = Callable[..., World]


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    """A throwaway PostgreSQL database with the Passport migrations applied as svc_passport."""
    db = testing.postgres().create_database()
    asyncio.run(
        migrate(
            db.service_dsn("passport"), service="passport", directory=cli.migrations_directory()
        )
    )
    return db


@pytest.fixture
def make_world(request: pytest.FixtureRequest) -> Iterator[WorldFactory]:
    with ExitStack() as stack:

        def build(
            *,
            store: PassportStore | None = None,
            signing_key: SigningKey | None = None,
            keys: KeyRing | None = None,
            with_signer: bool = True,
            postgres: bool = False,
        ) -> World:
            clock = Clock()
            key = signing_key or generate_signing_key(T0 - timedelta(days=1))
            ring = keys or KeyRing([key.public_record()])
            passport_store = store
            if passport_store is None and postgres:
                db: testing.TestDatabase = request.getfixturevalue("database")
                passport_store = PostgresPassportStore(
                    Database(db.service_dsn("passport"), service="passport", max_size=4)
                )
            if passport_store is None:
                passport_store = InMemoryPassportStore()
            tenant, other, account = new_id("tenant"), new_id("tenant"), new_id("account")
            verifier = FakeVerifier()
            # "svc" speaks for every writing service, so one caller can take a decision
            # from candidate to reconciliation. Real tokens name one service each.
            verifier.add("svc", tenant, actor_type="SERVICE", scopes=ALL_WRITERS)
            for name in ("research", "risk", "oms", "ledger", "replay"):
                verifier.add(name, tenant, actor_type="SERVICE", scopes=[f"service:{name}"])
            verifier.add("svc-no-scope", tenant, actor_type="SERVICE", scopes=[])
            verifier.add("svc-other", other, actor_type="SERVICE", scopes=ALL_WRITERS)
            verifier.add("trader", tenant, roles=["RETAIL_TRADER"], account_ids=[account])
            verifier.add(
                "stranger", tenant, roles=["RETAIL_TRADER"], account_ids=[new_id("account")]
            )
            verifier.add("compliance", tenant, roles=["COMPLIANCE_OFFICER"])
            verifier.add("trader-other", other, roles=["TENANT_ADMIN"], account_ids=[account])
            app = create_app(
                store=passport_store,
                signing_key=key if with_signer else None,
                keys=ring,
                token_verifier=verifier,
                clock=clock,
            )
            # Entered, so the app keeps one event loop and its database pool for the test.
            client = stack.enter_context(TestClient(app))
            return World(client, clock, passport_store, key, ring, tenant, other, account)

        yield build


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest, make_world: WorldFactory) -> World:
    """One service per store: every test that takes ``world`` proves both."""
    return make_world(postgres=request.param == "postgres")


@pytest.fixture
def memory_world(make_world: WorldFactory) -> World:
    """For tests that reach into the store from their own event loop."""
    return make_world()
