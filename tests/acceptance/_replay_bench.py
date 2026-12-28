"""VORO, the Passport service and the replay service together, for the replay tests."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_replay.ports import HttpPassportReader, InMemoryReplayStore
from aadhi_replay.service import ReplayService
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import evaluate
from aadhi_research.voro.policy import DEFAULT_POLICY
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService
from aadhi_sdk.auth import Principal
from aadhi_sdk.ids import new_id

TENANT, ACCOUNT = new_id("tenant"), new_id("account")
T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)


def principal(*scopes: str) -> Principal:
    return Principal(
        subject=new_id("user"), tenant_id=TENANT, roles=frozenset(), mfa=True,
        mode_ceiling=models.ExecutionMode.PAPER, scopes=frozenset(scopes), actor_type="SERVICE",
    )  # fmt: skip


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "tenant_id": TENANT, "mfa": True, "mode_ceiling": "PAPER", "roles": [],
                "scopes": ["service:research"], "actor_type": "SERVICE",
            }
        )  # fmt: skip


class Bench:
    def __init__(self) -> None:
        self.now = T0
        self.requests: list[str] = []
        key = generate_signing_key(T0 - timedelta(days=1))
        passport = create_passport_app(
            signing_key=key,
            keys=KeyRing([key.public_record()]),
            token_verifier=Tokens(),
            clock=lambda: self.now,
        )

        async def note(request: httpx.Request) -> None:
            self.requests.append(f"{request.method} {request.url.path}")

        async def token(_: str) -> str:
            return "service"

        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=passport),
            base_url="http://passport",
            event_hooks={"request": [note]},
        )
        self.voro = VoroService(
            InMemoryCandidateStore(), HttpPassportPort(self.http, token), clock=lambda: self.now
        )
        self.store = InMemoryReplayStore()
        self.replays = ReplayService(
            self.store, HttpPassportReader(self.http, token), clock=lambda: self.now
        )
        self._n = 0

    def key(self) -> str:
        self._n += 1
        return f"at20-request-{self._n:08d}"

    def submission(self, **overrides: Any) -> models.OpportunitySubmission:
        body: dict[str, Any] = {
            "account_id": ACCOUNT, "strategy_version": "momentum@3", "instrument_id": new_id("instrument"),
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(self.now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "observation_time": stamp(self.now),
            "expiry_time": stamp(self.now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return models.OpportunitySubmission.model_validate(body)

    async def decide(self, **overrides: Any) -> dict[str, Any]:
        record = await self.voro.submit(
            principal("service:research"), self.submission(**overrides), self.key()
        )
        return record["candidate"]  # type: ignore[no-any-return]

    async def replay(self, decision_id: str) -> dict[str, Any]:
        body = models.ReplayRequest.model_validate(
            {"decision_id": decision_id, "replay_type": "EVIDENCE"}
        )
        job = await self.replays.create(principal(), body, self.key())
        models.ScenarioJob.model_validate(job)
        assert job["simulated"] is True and job["hypothetical_outcome"] is None
        return job

    async def alternative(
        self, decision_id: str, alternative: dict[str, Any], **extra: Any
    ) -> dict[str, Any]:
        body = models.ReplayRequest.model_validate(
            {
                "decision_id": decision_id,
                "replay_type": "COUNTERFACTUAL",
                "alternative": alternative,
                **extra,
            }
        )
        job = await self.replays.create(principal(), body, self.key())
        models.ScenarioJob.model_validate(job)
        return job

    async def append(
        self, decision_id: str, event_type: str, payload: dict[str, Any], **extra: Any
    ) -> None:
        response = await self.http.post(
            "/internal/v1/passport/events",
            json={"decision_id": decision_id, "event_type": event_type, "event_time": stamp(self.now), "payload": payload, **extra},
            headers={"Authorization": "Bearer service", "Idempotency-Key": self.key()},
        )  # fmt: skip
        assert response.status_code == 201, response.text

    async def events(self, decision_id: str) -> list[dict[str, Any]]:
        response = await self.http.get(
            f"/v1/decisions/{decision_id}/timeline", headers={"Authorization": "Bearer service"}
        )
        return response.json()["events"]  # type: ignore[no-any-return]

    def hand_made(self, **changes: Any) -> dict[str, Any]:
        """A candidate as VORO would record it, for writing to the Passport directly."""
        candidate = evaluate(
            self.submission(), tenant_id=TENANT, policy=DEFAULT_POLICY, schedules=ScheduleBook(), now=self.now,
            candidate_id=new_id("candidate"), decision_id=new_id("decision"), trace_id="at-20",
        ).candidate  # fmt: skip
        candidate.update(changes)
        return candidate
