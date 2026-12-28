"""The decision services running together the way they are deployed: the control service
issues each service its own token, VORO has every step signed by the Passport service over
HTTP, every service keeps its records in its own PostgreSQL schema, and replay reads it back and re-runs
the decision. No stand-in verifier, store or token is used."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_control import cli as control_cli
from aadhi_control.main import create_app as create_control_app
from aadhi_control.settings import Settings
from aadhi_passport import cli as passport_cli
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import OUTBOX as PASSPORT_OUTBOX
from aadhi_passport.main import create_app as create_passport_app
from aadhi_passport.pgstore import PostgresPassportStore
from aadhi_passport.verifier import verify_manifest
from aadhi_replay import cli as replay_cli
from aadhi_replay.main import create_app as create_replay_app
from aadhi_replay.pgstore import PostgresReplayStore
from aadhi_replay.ports import HttpPassportReader
from aadhi_replay.service import ReplayService
from aadhi_research import cli as research_cli
from aadhi_research.main import create_app as create_research_app
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import HttpPassportPort
from aadhi_research.voro.service import VoroService
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import (
    JwksUrlKeySource,
    JwtTokenVerifier,
    ServiceTokenClient,
    require_service,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Depends

pytestmark = [
    pytest.mark.req("V3-06.25", "V3-27.01", "V3-27.13", "V3-28.09", "V3-13.15"),
    pytest.mark.at("AT-20"),
]

FROM_PASSPORT = Depends(require_service("passport"))
SERVICES = ("research", "replay", "risk", "oms", "passport")


async def new_tenant(control_db: Database, database: testing.TestDatabase) -> str:
    """Create a workspace the way an operator does and return its tenant ID."""
    name = f"Real run {secrets.token_hex(6)}"
    await control_cli.create_workspace(
        control_db, name=name, kind="INDIVIDUAL",
        admin_email=f"owner-{secrets.token_hex(4)}@example.com", invitation_ttl_seconds=600,
    )  # fmt: skip
    with psycopg.connect(database.admin_dsn) as conn:
        row = conn.execute(
            "SELECT tenant_id FROM control.tenants WHERE name = %s", [name]
        ).fetchone()
    assert row is not None
    return str(row[0])


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Platform:
    control: httpx.AsyncClient
    passport: httpx.AsyncClient
    research: httpx.AsyncClient
    replay: httpx.AsyncClient
    stores: dict[str, Any]
    verifier: Any
    tokens: dict[str, ServiceTokenClient]
    keys: KeyRing
    tenant: str
    account: str
    person: str
    """A trader's access token, signed by the control service."""
    other_tenant: str
    _n: int = 0

    def key(self) -> str:
        self._n += 1
        return f"real-run-request-{self._n:08d}"

    async def bearer(self, service: str, tenant: str | None = None) -> dict[str, str]:
        token = await self.tokens[service].token_for(tenant or self.tenant)
        return {"Authorization": f"Bearer {token}"}

    def submission(self, **overrides: Any) -> dict[str, Any]:
        now = datetime.now(UTC)
        body: dict[str, Any] = {
            "account_id": self.account, "strategy_version": "momentum@3", "instrument_id": new_id("instrument"),
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return body

    async def submit(self, **overrides: Any) -> dict[str, Any]:
        response = await self.research.post(
            "/internal/v1/opportunities",
            json=self.submission(**overrides),
            headers={**await self.bearer("research"), "Idempotency-Key": self.key()},
        )
        assert response.status_code == 201, response.text
        return response.json()["candidate"]  # type: ignore[no-any-return]


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    for service, module in (
        ("control", control_cli), ("passport", passport_cli),
        ("research", research_cli), ("replay", replay_cli),
    ):  # fmt: skip
        asyncio.run(
            migrate(db.service_dsn(service), service=service, directory=module.migrations_directory())
        )  # fmt: skip
    return db


@pytest.fixture
async def platform(database: testing.TestDatabase) -> AsyncIterator[Platform]:
    service_secrets = {name: secrets.token_urlsafe(32) for name in SERVICES}
    settings = Settings(
        signing_key=Ed25519PrivateKey.generate(),
        data_key=secrets.token_bytes(32),
        environment="test",
        database_url=database.service_dsn("control"),
        service_secret_hashes={
            name: hashlib.sha256(secret.encode()).hexdigest()
            for name, secret in service_secrets.items()
        },
    )
    control_app = create_control_app(settings)
    to_control = httpx.ASGITransport(app=control_app)
    control = httpx.AsyncClient(transport=to_control, base_url="http://control")

    def verifier() -> JwtTokenVerifier:
        # Each service reads the control service's published keys, as verifier_from_env does.
        source = JwksUrlKeySource("http://control/v1/auth/jwks", transport=to_control)
        return JwtTokenVerifier(source, issuer=settings.issuer)

    tokens = {
        name: ServiceTokenClient("http://control", service=name, secret=secret, transport=to_control)
        for name, secret in service_secrets.items()
    }  # fmt: skip

    signing_key = generate_signing_key(datetime.now(UTC) - timedelta(days=1))
    keys = KeyRing([signing_key.public_record()])
    store = PostgresPassportStore(Database(database.service_dsn("passport"), service="passport"))
    candidates = PostgresCandidateStore(
        Database(database.service_dsn("research"), service="research")
    )
    jobs = PostgresReplayStore(Database(database.service_dsn("replay"), service="replay"))
    passport_app = create_passport_app(
        store=store, signing_key=signing_key, keys=keys, token_verifier=verifier()
    )
    passport = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=passport_app), base_url="http://passport"
    )
    research_app = create_research_app(
        voro=VoroService(candidates, HttpPassportPort(passport, tokens["research"].token_for)),
        token_verifier=verifier(),
    )
    replay_app = create_replay_app(
        replay=ReplayService(jobs, HttpPassportReader(passport, tokens["replay"].token_for)),
        token_verifier=verifier(),
    )

    control_state = control_app.state.control
    tenant, account = await new_tenant(control_state.db, database), new_id("account")
    person, _ = control_state.access_token(
        subject=new_id("user"), tenant_id=tenant, token_id=f"test.{secrets.token_hex(8)}",
        roles=[models.Role.RETAIL_TRADER], account_ids=[account],
        mode_ceiling=models.ExecutionMode.PAPER,
    )  # fmt: skip
    research = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=research_app), base_url="http://research"
    )
    replay = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=replay_app), base_url="http://replay"
    )
    try:
        other = await new_tenant(control_state.db, database)
        yield Platform(
            control,
            passport,
            research,
            replay,
            {"passport": store, "research": candidates, "replay": jobs},
            verifier,
            tokens,
            keys,
            tenant,
            account,
            person,
            other,
        )
    finally:
        for client in (control, passport, research, replay):
            await client.aclose()
        for closing in (store, candidates, jobs):
            await closing.close()
        if control_state.database is not None:
            await control_state.database.close()


async def test_a_decision_is_signed_stored_and_replayed_across_services(
    platform: Platform,
) -> None:
    person = {"Authorization": f"Bearer {platform.person}"}
    proposed = await platform.submit()
    declined = await platform.submit(confidence="0.30")
    assert (proposed["decision_code"], declined["decision_code"]) == ("PROPOSED", "NO_TRADE")

    for candidate in (proposed, declined):
        decision_id = candidate["decision_id"]
        # The trader reads the signed record from the Passport service with their own token.
        passport = await platform.passport.get(
            f"/v1/decisions/{decision_id}/passport", headers=person
        )
        assert passport.status_code == 200, passport.text
        assert passport.json()["candidate_hash"] == candidate["candidate_hash"]
        assert passport.json()["simulated"] is True

        export = await platform.passport.post(
            f"/v1/decisions/{decision_id}/exports", json={"formats": ["JSON_MANIFEST"]},
            headers={**person, "Idempotency-Key": platform.key()},
        )  # fmt: skip
        manifest = await platform.passport.get(
            export.json()["download_urls"]["JSON_MANIFEST"], headers=person
        )
        assert verify_manifest(manifest.json(), platform.keys)["valid"]

        # Replay fetches the evidence with its own service token and reaches the same answer.
        job = await platform.replay.post(
            "/v1/replays", json={"decision_id": decision_id, "replay_type": "EVIDENCE"},
            headers={**person, "Idempotency-Key": platform.key()},
        )  # fmt: skip
        assert job.status_code in (200, 201, 202), job.text
        body = job.json()
        assert body["status"] == "MATCHED" and body["simulated"] is True, body
        assert body["outcome_kind"] == "VERIFICATION" and body["differences"] == []

    # Each service stored the events it owes the bus, in its own schema.
    topics = {
        name: sorted({e["event_type"] for e in await store.outbox(platform.tenant)})
        for name, store in platform.stores.items()
    }
    assert topics["passport"] == ["passport.event/v1"]
    assert "opportunity.candidate/v1" in topics["research"]
    assert "decision.abstained/v1" in topics["research"]
    assert topics["replay"] == ["replay.completed/v1"]
    listed = await platform.research.get("/v1/opportunities", headers=person)
    assert {c["decision_id"] for c in listed.json()["items"]} == {
        proposed["decision_id"], declined["decision_id"],
    }  # fmt: skip


async def test_a_service_token_opens_only_that_services_part(platform: Platform) -> None:
    candidate = await platform.submit()
    decision_id = candidate["decision_id"]

    async def record(service: str, event_type: str, payload: dict[str, Any]) -> int:
        response = await platform.passport.post(
            "/internal/v1/passport/events",
            json={"decision_id": decision_id, "event_type": event_type,
                  "event_time": stamp(datetime.now(UTC)), "payload": payload},
            headers={**await platform.bearer(service), "Idempotency-Key": platform.key()},
        )  # fmt: skip
        return response.status_code

    approval = {"decision_code": "APPROVED", "reason_codes": ["OK"]}
    order = {"order_id": new_id("order"), "state": "WORKING"}
    assert await record("research", "DECISION_MADE", approval) == 403
    assert await record("research", "ORDER_STATE", order) == 403
    assert await record("replay", "DECISION_MADE", approval) == 403
    assert await record("oms", "DECISION_MADE", approval) == 403
    # The order manager may record orders, but not for a decision nobody approved.
    assert await record("oms", "ORDER_STATE", order) == 409
    # A person's token records nothing.
    refused = await platform.passport.post(
        "/internal/v1/passport/events",
        json={"decision_id": decision_id, "event_type": "ORDER_STATE",
              "event_time": stamp(datetime.now(UTC)), "payload": order},
        headers={"Authorization": f"Bearer {platform.person}", "Idempotency-Key": platform.key()},
    )  # fmt: skip
    assert refused.status_code == 403


async def test_tokens_are_checked_for_real(platform: Platform) -> None:
    body = platform.submission()
    for headers in (
        {},
        {"Authorization": "Bearer not-a-token"},
        {"Authorization": f"Bearer {platform.person}"},
        await platform.bearer("oms"),
    ):
        response = await platform.research.post(
            "/internal/v1/opportunities", json=body,
            headers={**headers, "Idempotency-Key": platform.key()},
        )  # fmt: skip
        assert response.status_code in (401, 403), response.text

    # A service with a wrong secret gets no token, and so nothing signed.
    impostor = ServiceTokenClient(
        "http://control", service="research", secret="wrong-secret-for-the-test-000000",
        transport=platform.control._transport,
    )  # fmt: skip
    with pytest.raises(ApiError):
        await impostor.token_for(platform.tenant)


async def test_evidence_is_scoped_to_the_tenant_in_the_token(platform: Platform) -> None:
    candidate = await platform.submit()
    headers = await platform.bearer("replay", platform.other_tenant)
    seen = await platform.passport.get(
        f"/v1/decisions/{candidate['decision_id']}/timeline", headers=headers
    )
    assert seen.status_code == 404


async def test_stored_events_are_delivered_to_a_subscribed_service(platform: Platform) -> None:
    """The relay reads the Passport's real outbox and delivers each event to a subscriber
    with the Passport service's own token; the subscriber takes the tenant from that token."""
    received: list[tuple[str, dict[str, Any]]] = []
    router = APIRouter()

    @router.post("/internal/v1/audit-copy/events")
    async def intake(body: dict[str, Any], principal: Any = FROM_PASSPORT) -> dict[str, int]:
        received.extend((principal.tenant_id, event) for event in body["events"])
        return {"received": len(body["events"])}

    subscriber = create_service("tca", routers=[router], token_verifier=platform.verifier())
    subscriber.state.idempotency_exempt_paths = {"/internal/v1/audit-copy/events"}
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=subscriber))
    delivery = HttpDelivery(
        {"passport.event/v1": ["http://tca/internal/v1/audit-copy/events"]},
        platform.tokens["passport"].token_for,
        client,
    )
    relay = OutboxRelay(
        platform.stores["passport"].database, delivery, table=PASSPORT_OUTBOX, topics=delivery.topics
    )  # fmt: skip
    await relay.drain()  # whatever earlier tests left behind
    received.clear()

    candidate = await platform.submit(confidence="0.30")
    owed = await platform.stores["passport"].outbox(platform.tenant)
    assert len(owed) == 4, "candidate, eligibility, attestation and the decision"

    result = await relay.drain()
    assert (result.published, result.failed) == (4, 0)
    assert [tenant for tenant, _ in received] == [platform.tenant] * 4
    events = [event for _, event in received]
    assert [e["sequence"] for e in events] == [0, 1, 2, 3], "in the order they were signed"
    assert {e["partition_key"] for e in events} == {candidate["decision_id"]}
    assert all(e["payload"]["signature"] and e["simulated"] is True for e in events)
    assert await platform.stores["passport"].outbox(platform.tenant) == []
    assert (await relay.drain()).published == 0

    # A subscriber that is down loses nothing: the events wait and arrive afterwards.
    await platform.submit(confidence="0.30")
    broken = HttpDelivery(
        {"passport.event/v1": ["http://tca/internal/v1/not-there"]},
        platform.tokens["passport"].token_for,
        client,
    )
    stuck = await OutboxRelay(
        platform.stores["passport"].database, broken, table=PASSPORT_OUTBOX
    ).run_once()
    assert (stuck.published, stuck.failed, stuck.waiting) == (0, 1, 3)
    assert (await relay.drain()).published == 4 and len(received) == 8
    await client.aclose()
