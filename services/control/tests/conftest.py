"""Shared set-up for the control service tests: a real PostgreSQL with the service's own
role and migrations, the real app, and helpers that take a person through sign-in."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_control import cli, security
from aadhi_control.main import create_app
from aadhi_control.settings import Settings
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

PASSWORD = "correct horse battery staple 42"
SERVICE_SECRET = "risk-service-secret-for-tests-only-0001"


@pytest.fixture(scope="session")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    asyncio.run(
        migrate(db.service_dsn("control"), service="control", directory=cli.migrations_directory())
    )
    return db


@pytest.fixture(scope="session")
def settings(database: testing.TestDatabase) -> Settings:
    return Settings(
        signing_key=Ed25519PrivateKey.generate(),
        data_key=secrets.token_bytes(32),
        environment="test",
        database_url=database.service_dsn("control"),
        service_secret_hashes={"risk": hashlib.sha256(SERVICE_SECRET.encode()).hexdigest()},
        # Cheap hashing keeps the tests fast; production uses the defaults.
        password_time_cost=1,
        password_memory_kib=64,
    )


class Authenticator:
    """Stands in for an authenticator app. Each code is for a later 30-second step than
    the one before, because the service refuses a step it has already seen."""

    def __init__(self) -> None:
        self.offset = 0.0

    def now(self) -> float:
        import time

        return time.time() + self.offset

    def code(self, secret: str) -> str:
        self.offset += security.TOTP_PERIOD_SECONDS
        raw = base64.b32decode(secret + "=" * (-len(secret) % 8))
        return security.totp_code(raw, int(self.now() // security.TOTP_PERIOD_SECONDS))


@pytest.fixture
def authenticator(monkeypatch: pytest.MonkeyPatch) -> Authenticator:
    app = Authenticator()
    monkeypatch.setattr(security, "_clock", app.now)
    return app


@dataclass
class Person:
    email: str
    user_id: str
    tenant_id: str
    totp_secret: str
    recovery_codes: list[str]
    tokens: models.TokenPair

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens.access_token}"}


def key() -> dict[str, str]:
    return {"Idempotency-Key": f"test-{secrets.token_hex(12)}"}


class World:
    """Drives the service the way a client would."""

    def __init__(self, client: TestClient, settings: Settings, database: testing.TestDatabase, authenticator: Authenticator) -> None:  # fmt: skip
        self.client = client
        self.settings = settings
        self.database = database
        self.authenticator = authenticator

    def run(self, coroutine_factory: Any) -> Any:
        """Run an operator command against the database on its own connection."""

        async def go() -> Any:
            db = Database(self.settings.database_url or "", service="control", max_size=2)
            try:
                return await coroutine_factory(db)
            finally:
                await db.close()

        return asyncio.run(go())

    def admin_sql(self, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        """Look at (or damage) the data as the database superuser, outside the service."""
        with psycopg.connect(self.database.admin_dsn, autocommit=True) as conn:
            conn.execute("SET search_path = control, shared")
            cursor = conn.execute(sql, params)  # type: ignore[arg-type]
            return cursor.fetchall() if cursor.description else []

    def new_workspace(self, kind: str = "ORGANIZATION", name: str | None = None) -> Person:
        email = f"{secrets.token_hex(6)}@example.com"
        issued = self.run(
            lambda db: cli.create_workspace(
                db,
                name=name or f"Workspace {secrets.token_hex(3)}",
                kind=kind,
                admin_email=email,
                invitation_ttl_seconds=3600,
            )
        )
        return self.join(issued.invitation_token, email)

    def accept(self, invitation_token: str, password: str = PASSWORD) -> Any:
        return self.client.post(
            "/v1/auth/invitations/accept",
            json={"invitation_token": invitation_token, "display_name": "Test Person", "password": password},
        )  # fmt: skip

    def password_step(self, email: str, password: str = PASSWORD) -> Any:
        return self.client.post("/v1/auth/sign-in", json={"email": email, "password": password})

    def join(self, invitation_token: str, email: str) -> Person:
        """Accept an invitation, enrol an authenticator and end up signed in."""
        accepted = self.accept(invitation_token)
        assert accepted.status_code == 201, accepted.text
        first = self.password_step(email)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "MFA_ENROLMENT_REQUIRED"
        mfa_token = first.json()["mfa_token"]
        enrol = self.client.post("/v1/auth/mfa/totp", json={"mfa_token": mfa_token})
        assert enrol.status_code == 200, enrol.text
        secret = enrol.json()["secret"]
        confirmed = self.client.post(
            "/v1/auth/mfa/totp/confirm",
            json={"mfa_token": mfa_token, "code": self.authenticator.code(secret)},
        )
        assert confirmed.status_code == 200, confirmed.text
        result = models.TotpEnrolmentResult.model_validate(confirmed.json())
        me = self.client.get(
            "/v1/me", headers={"Authorization": f"Bearer {result.tokens.access_token}"}
        ).json()
        return Person(
            email=email,
            user_id=accepted.json()["user_id"],
            tenant_id=me["tenant"]["tenant_id"],
            totp_secret=secret,
            recovery_codes=result.recovery_codes,
            tokens=result.tokens,
        )

    def sign_in(self, person: Person) -> models.TokenPair:
        first = self.password_step(person.email)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "MFA_REQUIRED"
        second = self.client.post(
            "/v1/auth/mfa/verify",
            json={
                "mfa_token": first.json()["mfa_token"],
                "code": self.authenticator.code(person.totp_secret),
            },
        )
        assert second.status_code == 200, second.text
        person.tokens = models.TokenPair.model_validate(second.json())
        return person.tokens

    def step_up(self, person: Person) -> None:
        response = self.client.post(
            "/v1/auth/step-up",
            headers=person.auth,
            json={"code": self.authenticator.code(person.totp_secret)},
        )
        assert response.status_code == 200, response.text

    def invite(self, admin: Person, roles: list[str]) -> Person:
        """An administrator invites a new person, who joins and signs in."""
        email = f"{secrets.token_hex(6)}@example.com"
        self.step_up(admin)
        response = self.client.post(
            "/v1/invitations", headers=admin.auth | key(), json={"email": email, "roles": roles}
        )
        assert response.status_code == 201, response.text
        return self.join(response.json()["invitation_token"], email)


@pytest.fixture
def world(
    settings: Settings, database: testing.TestDatabase, authenticator: Authenticator
) -> Iterator[World]:
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield World(client, settings, database, authenticator)
