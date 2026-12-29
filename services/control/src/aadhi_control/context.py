"""What every request handler of the control service works with: settings, the database,
the keys, and the dependencies that identify the caller."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import httpx
from aadhi_contracts import models
from aadhi_sdk import tokens
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import Depends, Request

from aadhi_control.openid import client_for
from aadhi_control.security import Passwords, SecretBox
from aadhi_control.settings import Settings

__all__ = ["Caller", "Control", "ControlDep", "CurrentCaller", "SteppedUpCaller", "now_utc"]


def now_utc() -> datetime:
    return datetime.now(UTC)


class Control:
    """Shared state of the service, built once in ``create_app``."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.database: Database | None = (
            Database(settings.database_url, service="control") if settings.database_url else None
        )
        self.passwords = Passwords(
            time_cost=settings.password_time_cost, memory_kib=settings.password_memory_kib
        )
        self._box = SecretBox(settings.data_key) if settings.data_key else None
        self.keys = tokens.StaticKeySource(settings.public_keys)
        self.verifier = tokens.JwtTokenVerifier(self.keys, issuer=settings.issuer)
        self._provider_client: httpx.AsyncClient | None = None
        self._brand: models.Brand | None = None

    @property
    def db(self) -> Database:
        """The database, or 503: without it nothing can be decided, so nothing is allowed."""
        if self.database is None:
            raise ApiError.dependency_unavailable("The database")
        return self.database

    @property
    def box(self) -> SecretBox:
        if self._box is None:
            raise ApiError.dependency_unavailable("Sign-in")
        return self._box

    @property
    def provider_client(self) -> httpx.AsyncClient:
        """Reaches the identity providers of organizations, and nothing else (ADR 0065)."""
        if self._provider_client is None:
            relay = self.settings.provider_relay
            if relay is None and not self.settings.development:
                raise ApiError.dependency_unavailable("Your organization's sign-in")
            self._provider_client = client_for(relay)
        return self._provider_client

    async def close(self) -> None:
        if self._provider_client is not None:
            await self._provider_client.aclose()
        if self.database is not None:
            await self.database.close()

    async def ready(self) -> bool:
        if self.settings.missing_secrets or self.database is None:
            return False
        return await self.database.ping()

    def jwks(self) -> dict[str, Any]:
        if not self.settings.public_keys:
            raise ApiError.dependency_unavailable("Sign-in")
        return {"keys": [tokens.public_jwk(key) for key in self.settings.public_keys]}

    def sign(self, claims: dict[str, Any]) -> str:
        if self.settings.signing_key is None:
            raise ApiError.dependency_unavailable("Sign-in")
        return tokens.sign_token(self.settings.signing_key, claims)

    async def hash_password(self, password: str) -> str:
        return await asyncio.to_thread(self.passwords.hash, password)

    async def verify_password(self, password_hash: str | None, password: str) -> bool:
        return await asyncio.to_thread(self.passwords.verify, password_hash, password)

    def brand(self) -> models.Brand:
        """Brand configuration from the one brand file (rule 9)."""
        if self._brand is None:
            path = self.settings.brand_file
            if path is None:
                for parent in Path(__file__).resolve().parents:
                    candidate = parent / "packages" / "brand" / "brand.json"
                    if candidate.exists():
                        path = candidate
                        break
            if path is None or not path.exists():
                raise ApiError.dependency_unavailable("Brand configuration")
            data = json.loads(path.read_text(encoding="utf-8"))
            self._brand = models.Brand.model_validate(
                {key: value for key, value in data.items() if value is not None}
            )
        return self._brand

    # Access tokens ---------------------------------------------------------------------

    def access_token(
        self,
        *,
        subject: str,
        tenant_id: str,
        token_id: str,
        roles: list[models.Role],
        account_ids: list[str],
        mode_ceiling: models.ExecutionMode,
        scopes: list[str] | None = None,
        actor_type: str = "USER",
        mfa: bool = True,
        lifetime_seconds: int | None = None,
    ) -> tuple[str, int]:
        lifetime = lifetime_seconds or self.settings.access_ttl_seconds
        now = int(time.time())
        claims = models.AccessTokenClaims.model_validate(
            {
                "iss": self.settings.issuer,
                "sub": subject,
                "aud": tokens.API_AUDIENCE,
                "exp": now + lifetime,
                "iat": now,
                "jti": token_id,
                "tenant_id": tenant_id,
                "roles": roles,
                "scopes": scopes or [],
                "account_ids": account_ids,
                "mfa": mfa,
                "mode_ceiling": mode_ceiling,
                "actor_type": actor_type,
            }
        )
        return self.sign(claims.model_dump(mode="json", exclude_none=True)), lifetime

    def own_token(self, tenant_id: str) -> str:
        """This service's own token for one workspace. It issues tokens, so it signs its own
        instead of asking for one."""
        token, _ = self.access_token(
            subject=tokens.service_subject("control"),
            tenant_id=tenant_id,
            token_id=f"svc.{secrets.token_hex(12)}",
            roles=[],
            account_ids=[],
            scopes=[tokens.service_scope("control")],
            mode_ceiling=models.ExecutionMode.PAPER,
            actor_type="SERVICE",
            mfa=False,
            lifetime_seconds=self.settings.service_token_ttl_seconds,
        )
        return token


def get_control(request: Request) -> Control:
    control: Control = request.app.state.control
    return control


ControlDep = Annotated[Control, Depends(get_control)]


def session_id_of(principal: Principal) -> str | None:
    """A user's token ID is "<session_id>.<random>"; a service token has no session."""
    head = principal.token_id.split(".", 1)[0]
    return head if ID_PATTERN.match(head) and head.startswith("ses_") else None


def new_token_id(session_id: str) -> str:
    return f"{session_id}.{secrets.token_hex(8)}"


@dataclass(frozen=True, slots=True)
class Caller:
    """A signed-in person whose session is still active right now."""

    principal: Principal
    session_id: str
    stepped_up: bool

    @property
    def tenant_id(self) -> str:
        return self.principal.tenant_id

    @property
    def user_id(self) -> str:
        return self.principal.subject


async def load_session(conn: Connection, session_id: str) -> dict[str, Any] | None:
    return await (
        await conn.execute(
            """
            SELECT * FROM sessions
            WHERE session_id = %s AND revoked_at IS NULL
              AND idle_expires_at > now() AND absolute_expires_at > now()
            """,
            [session_id],
        )
    ).fetchone()


async def get_caller(principal: CurrentPrincipal, control: ControlDep) -> Caller:
    """The control service checks its own sessions on every request, so signing out, a
    removed member or a revoked session takes effect here at once, not at token expiry."""
    session_id = session_id_of(principal)
    if principal.actor_type != "USER" or session_id is None:
        raise ApiError.forbidden()
    if not principal.mfa:
        raise ApiError.mfa_required()
    async with control.db.tenant(principal.tenant_id) as conn:
        session = await load_session(conn, session_id)
    if session is None or session["user_id"] != principal.subject:
        raise ApiError.unauthenticated("Sign in again.")
    step_up_until: datetime | None = session["step_up_until"]
    return Caller(
        principal=principal,
        session_id=session_id,
        stepped_up=step_up_until is not None and step_up_until > now_utc(),
    )


CurrentCaller = Annotated[Caller, Depends(get_caller)]


async def get_stepped_up_caller(caller: CurrentCaller) -> Caller:
    """For sensitive changes: the person confirmed a fresh authenticator code just now."""
    if not caller.stepped_up:
        raise ApiError(
            models.ErrorCode.MFA_REQUIRED,
            401,
            "Confirm it is you",
            "Enter a code from your authenticator app to continue.",
            reason_codes=["STEP_UP_REQUIRED"],
        )
    return caller


SteppedUpCaller = Annotated[Caller, Depends(get_stepped_up_caller)]


def require_any_role(caller: Caller, roles: frozenset[models.Role]) -> None:
    if not caller.principal.has_any_role(roles):
        raise ApiError.forbidden()


# Throttling of failed attempts ----------------------------------------------------------


def throttle_key(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


async def throttle_check(conn: Connection, key: str) -> None:
    """Refuse while the subject is locked. Takes a row lock, so attempts on one subject
    are counted one at a time."""
    await conn.execute(
        "INSERT INTO attempt_throttle (subject_hash) VALUES (%s) ON CONFLICT DO NOTHING", [key]
    )
    row = await (
        await conn.execute(
            "SELECT locked_until FROM attempt_throttle WHERE subject_hash = %s FOR UPDATE", [key]
        )
    ).fetchone()
    locked_until: datetime | None = row["locked_until"] if row else None
    if locked_until is not None and locked_until > now_utc():
        raise ApiError.rate_limited(max(1, int((locked_until - now_utc()).total_seconds()) + 1))


async def throttle_failure(conn: Connection, key: str, *, max_failures: int) -> None:
    """Count a failure. From ``max_failures`` on, lock for 1 minute, doubling to 15."""
    row = await (
        await conn.execute(
            """
            UPDATE attempt_throttle SET failures = failures + 1, updated_at = now()
            WHERE subject_hash = %s RETURNING failures
            """,
            [key],
        )
    ).fetchone()
    failures = int(row["failures"]) if row else 1
    if failures >= max_failures:
        minutes = min(15, 2 ** min(failures - max_failures, 4))
        await conn.execute(
            "UPDATE attempt_throttle SET locked_until = %s WHERE subject_hash = %s",
            [now_utc() + timedelta(minutes=minutes), key],
        )


async def throttle_reset(conn: Connection, key: str) -> None:
    await conn.execute(
        "UPDATE attempt_throttle SET failures = 0, locked_until = NULL, updated_at = now() "
        "WHERE subject_hash = %s",
        [key],
    )
