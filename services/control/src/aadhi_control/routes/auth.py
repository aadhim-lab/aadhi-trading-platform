"""Sign-in: invitation, password, second factor, sessions (see the contract file's header).

Rules that shape this module:
- An API token is only ever issued after both factors were verified.
- Failures give one generic answer and cost the same time, so they reveal nothing.
- Anything that must be remembered about a failure (a count, an audit record, a revoked
  session) is committed first and the error is raised after, outside the transaction.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from aadhi_contracts import models
from aadhi_sdk import idempotency, tokens
from aadhi_sdk.db import set_tenant
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN, new_id
from fastapi import APIRouter, Request, Response

from aadhi_control import audit, beta_notice, identity, security
from aadhi_control.context import (
    Control,
    ControlDep,
    CurrentCaller,
    SteppedUpCaller,
    load_session,
    now_utc,
    throttle_check,
    throttle_failure,
    throttle_key,
    throttle_reset,
)
from aadhi_control.settings import MFA_AUDIENCE

router = APIRouter()
log = logging.getLogger("aadhi.control.auth")

# Public sign-in endpoints carry no Idempotency-Key: replaying a stored token would be wrong.
IDEMPOTENCY_EXEMPT = frozenset({
    "/v1/auth/invitations/accept", "/v1/auth/sign-in", "/v1/auth/mfa/totp",
    "/v1/auth/mfa/totp/confirm", "/v1/auth/mfa/verify", "/v1/auth/refresh",
    "/v1/auth/sign-out", "/v1/auth/step-up", "/v1/auth/password",
})  # fmt: skip


def _mfa_token(control: Control, member: identity.Member, device_name: str | None) -> str:
    now = int(time.time())
    return control.sign(
        {
            "iss": control.settings.issuer,
            "sub": member.user_id,
            "aud": MFA_AUDIENCE,
            "iat": now,
            "exp": now + control.settings.mfa_token_ttl_seconds,
            "jti": new_id("event"),
            "tenant_id": member.tenant_id,
            "device_name": device_name,
            # Only for a member who had no authenticator at the first step. A token that was
            # made earlier must not enrol one when the operator resets the second factor.
            "may_enrol": not member.mfa_enrolled,
        }
    )


async def _read_mfa_token(control: Control, token: str) -> dict[str, Any]:
    """Claims of a second-step token. It is signed like an access token but for another
    audience, so neither can be used in place of the other."""
    claims = await tokens.decode_token(
        token, control.keys, issuer=control.settings.issuer, audience=MFA_AUDIENCE
    )
    tenant_id, user_id = claims.get("tenant_id"), claims.get("sub")
    if not isinstance(tenant_id, str) or not ID_PATTERN.match(tenant_id):
        raise ApiError.unauthenticated("Sign in again.")
    if not isinstance(user_id, str) or not ID_PATTERN.match(user_id):
        raise ApiError.unauthenticated("Sign in again.")
    return claims


async def _read_enrolment_token(control: Control, token: str) -> dict[str, Any]:
    claims = await _read_mfa_token(control, token)
    if claims.get("may_enrol") is not True:
        raise ApiError.conflict("This sign-in cannot set up an authenticator app. Sign in again.")
    return claims


@router.get("/v1/auth/jwks", response_model=models.Jwks)
async def get_jwks(control: ControlDep) -> dict[str, Any]:
    return control.jwks()


@router.get("/v1/auth/invitations/notice", response_model=models.BetaNotice)
async def get_beta_notice() -> models.BetaNotice:
    return beta_notice.notice()


@router.post("/v1/auth/invitations/accept", status_code=201, response_model=models.User)
async def accept_invitation(body: models.InvitationAccept, control: ControlDep) -> models.User:
    refused = ApiError.validation("This invitation is not valid any more. Ask for a new one.")
    parsed = security.parse_opaque_token(body.invitation_token, identity.INVITATION_KIND)
    if parsed is None:
        raise refused
    async with control.db.tenant(parsed.tenant_id) as conn:
        invitation = await (
            await conn.execute(
                """
                SELECT i.*, t.kind AS tenant_kind FROM invitations i
                JOIN tenants t ON t.tenant_id = i.tenant_id AND t.status = 'ACTIVE'
                WHERE i.invitation_id = %s AND i.status = 'PENDING' AND i.expires_at > now()
                FOR UPDATE OF i
                """,
                [parsed.record_id],
            )
        ).fetchone()
        if invitation is None or invitation["token_hash"] != parsed.secret_hash:
            raise refused
        if body.notice_version is None and invitation["notice_required"]:
            raise ApiError.validation("Read the notice about the test and agree to it first.")
        if body.notice_version not in (None, beta_notice.VERSION):
            raise ApiError(
                models.ErrorCode.CONFLICT,
                409,
                "Conflict",
                "The notice about the test has changed. Read it again.",
                reason_codes=["NOTICE_CHANGED"],
            )
        email = str(invitation["email"])
        display_name = body.display_name.strip()
        if not display_name:
            raise ApiError.validation("Enter your name.")
        security.check_password_policy(body.password, email=email, display_name=display_name)
        existing = await (
            await conn.execute("SELECT 1 FROM users WHERE email = %s", [email])
        ).fetchone()
        if existing is not None:
            raise ApiError.conflict("An account already exists for this email. Sign in instead.")
        user_id = new_id("user")
        password_hash = await control.hash_password(body.password)
        await conn.execute(
            "INSERT INTO users (user_id, email, display_name, password_hash) VALUES (%s, %s, %s, %s)",
            [user_id, email, display_name, password_hash],
        )
        await conn.execute(
            "INSERT INTO memberships (tenant_id, user_id, roles) VALUES (%s, %s, %s)",
            [parsed.tenant_id, user_id, list(invitation["roles"])],
        )
        await conn.execute(
            """
            UPDATE invitations SET status = 'ACCEPTED', accepted_at = now(), accepted_user_id = %s
            WHERE invitation_id = %s
            """,
            [user_id, parsed.record_id],
        )
        await audit.append(
            conn,
            tenant_id=parsed.tenant_id,
            actor_id=user_id,
            action="member.joined",
            resource_type="membership",
            resource_id=user_id,
            after={"roles": list(invitation["roles"]), "invitation_id": parsed.record_id}
            | ({"notice_version": body.notice_version} if body.notice_version else {}),
        )
    return models.User(user_id=user_id, display_name=display_name, email=email, mfa_enrolled=False)


@router.post("/v1/auth/sign-in", response_model=models.SignInResult)
async def sign_in(body: models.SignInRequest, control: ControlDep) -> models.SignInResult:
    try:
        email = security.normalise_email(body.email)
    except ApiError:
        email = ""
    key = throttle_key("email", email)
    member: identity.Member | None = None
    async with control.db.no_tenant() as conn:
        await throttle_check(conn, key)
        user = await (
            await conn.execute("SELECT * FROM users WHERE email = %s", [email])
        ).fetchone()
        password_ok = await control.verify_password(
            user["password_hash"] if user else None, body.password
        )
        if user is not None:
            # A person may read their own membership before the tenant is known.
            await conn.execute("SELECT set_config('app.user_id', %s, true)", [user["user_id"]])
            membership = await (
                await conn.execute(
                    "SELECT tenant_id FROM memberships WHERE user_id = %s AND status = 'ACTIVE'",
                    [user["user_id"]],
                )
            ).fetchone()
            if membership is not None:
                await set_tenant(conn, membership["tenant_id"])
                candidate = await identity.load_member(conn, user["user_id"])
                if candidate is not None and password_ok:
                    member = candidate
                    await throttle_reset(conn, key)
                    if control.passwords.needs_rehash(user["password_hash"]):
                        await conn.execute(
                            "UPDATE users SET password_hash = %s WHERE user_id = %s",
                            [await control.hash_password(body.password), user["user_id"]],
                        )
                elif candidate is not None:
                    await audit.append(
                        conn,
                        tenant_id=candidate.tenant_id,
                        actor_id=candidate.user_id,
                        action="auth.sign_in.failed",
                        resource_type="user",
                        resource_id=candidate.user_id,
                        after={"reason": "WRONG_PASSWORD"},
                    )
        if member is None:
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
    if member is None:
        raise ApiError.unauthenticated(identity.INVALID_CREDENTIALS)
    return sign_in_result(control, member, (body.device_name or "").strip() or None)


def sign_in_result(
    control: Control, member: identity.Member, device_name: str | None
) -> models.SignInResult:
    """The first step is done. The second factor comes next, whatever the first step was."""
    return models.SignInResult(
        status="MFA_REQUIRED" if member.mfa_enrolled else "MFA_ENROLMENT_REQUIRED",
        mfa_token=_mfa_token(control, member, device_name),
        mfa_token_expires_in=control.settings.mfa_token_ttl_seconds,
        methods=[models.MfaMethod.TOTP, models.MfaMethod.RECOVERY_CODE]
        if member.mfa_enrolled
        else [models.MfaMethod.TOTP],
    )


@router.post("/v1/auth/mfa/totp", response_model=models.TotpEnrolment)
async def start_totp_enrolment(
    body: models.TotpEnrolmentStart, control: ControlDep
) -> models.TotpEnrolment:
    claims = await _read_enrolment_token(control, body.mfa_token)
    async with control.db.tenant(claims["tenant_id"]) as conn:
        member = await identity.load_member(conn, claims["sub"])
        if member is None:
            raise ApiError.unauthenticated("Sign in again.")
        if member.mfa_enrolled:
            # Otherwise a stolen password alone could replace the second factor.
            raise ApiError.conflict("An authenticator app is already enrolled.")
        secret = security.new_totp_secret()
        await conn.execute(
            """
            INSERT INTO mfa_totp (user_id, secret_enc, status) VALUES (%s, %s, 'PENDING')
            ON CONFLICT (user_id) DO UPDATE
              SET secret_enc = EXCLUDED.secret_enc, last_step = 0, created_at = now()
              WHERE mfa_totp.status = 'PENDING'
            """,
            [member.user_id, control.box.seal(secret, owner=member.user_id)],
        )
    return models.TotpEnrolment(
        secret=security.totp_secret_text(secret),
        otpauth_uri=security.otpauth_uri(
            secret, account=member.user["email"], issuer=control.brand().product_name
        ),
        digits=security.TOTP_DIGITS,
        period_seconds=security.TOTP_PERIOD_SECONDS,
    )


async def _check_totp(conn: Any, control: Control, user_id: str, code: str, *, status: str) -> bool:
    """Verify a code against the person's secret and remember the time step it used."""
    row = await (
        await conn.execute(
            "SELECT secret_enc, last_step FROM mfa_totp WHERE user_id = %s AND status = %s FOR UPDATE",
            [user_id, status],
        )
    ).fetchone()
    if row is None:
        return False
    secret = control.box.open(bytes(row["secret_enc"]), owner=user_id)
    step = security.verify_totp(secret, code, last_step=int(row["last_step"]))
    if step is None:
        return False
    await conn.execute("UPDATE mfa_totp SET last_step = %s WHERE user_id = %s", [step, user_id])
    return True


@router.post("/v1/auth/mfa/totp/confirm", response_model=models.TotpEnrolmentResult)
async def confirm_totp_enrolment(
    body: models.TotpEnrolmentConfirm, control: ControlDep
) -> models.TotpEnrolmentResult:
    claims = await _read_enrolment_token(control, body.mfa_token)
    key = throttle_key("mfa", claims["sub"])
    result: models.TotpEnrolmentResult | None = None
    async with control.db.tenant(claims["tenant_id"]) as conn:
        await throttle_check(conn, key)
        member = await identity.load_member(conn, claims["sub"])
        if member is None:
            raise ApiError.unauthenticated("Sign in again.")
        if member.mfa_enrolled:
            raise ApiError.conflict("An authenticator app is already enrolled.")
        if await _check_totp(conn, control, member.user_id, body.code, status="PENDING"):
            await conn.execute(
                "UPDATE mfa_totp SET status = 'ACTIVE', confirmed_at = now() WHERE user_id = %s",
                [member.user_id],
            )
            codes = security.new_recovery_codes()
            await conn.execute("DELETE FROM recovery_codes WHERE user_id = %s", [member.user_id])
            for code in codes:
                await conn.execute(
                    "INSERT INTO recovery_codes (user_id, code_hash) VALUES (%s, %s)",
                    [member.user_id, security.recovery_code_hash(code)],
                )
            member.mfa_enrolled = True
            pair = await identity.issue_session(conn, control, member, claims.get("device_name"))
            await throttle_reset(conn, key)
            for action in ("auth.mfa.enrolled", "auth.sign_in.succeeded"):
                await audit.append(
                    conn,
                    tenant_id=member.tenant_id,
                    actor_id=member.user_id,
                    action=action,
                    resource_type="session",
                    resource_id=pair.session_id,
                    after={"method": "TOTP"},
                )
            result = models.TotpEnrolmentResult(tokens=pair, recovery_codes=codes)
        else:
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
    if result is None:
        raise ApiError.unauthenticated("That code is not correct.")
    return result


@router.post("/v1/auth/mfa/verify", response_model=models.TokenPair)
async def verify_mfa(body: models.MfaVerify, control: ControlDep) -> models.TokenPair:
    if (body.code is None) == (body.recovery_code is None):
        raise ApiError.validation("Send a code or a recovery code, not both.")
    claims = await _read_mfa_token(control, body.mfa_token)
    key = throttle_key("mfa", claims["sub"])
    pair: models.TokenPair | None = None
    async with control.db.tenant(claims["tenant_id"]) as conn:
        await throttle_check(conn, key)
        member = await identity.load_member(conn, claims["sub"])
        if member is None or not member.mfa_enrolled:
            raise ApiError.unauthenticated("Sign in again.")
        if body.code is not None:
            method = "TOTP"
            passed = await _check_totp(conn, control, member.user_id, body.code, status="ACTIVE")
        else:
            method = "RECOVERY_CODE"
            used = await (
                await conn.execute(
                    """
                    UPDATE recovery_codes SET used_at = now()
                    WHERE user_id = %s AND code_hash = %s AND used_at IS NULL RETURNING 1
                    """,
                    [member.user_id, security.recovery_code_hash(body.recovery_code or "")],
                )
            ).fetchone()
            passed = used is not None
        if passed:
            pair = await identity.issue_session(conn, control, member, claims.get("device_name"))
            await throttle_reset(conn, key)
            await audit.append(
                conn,
                tenant_id=member.tenant_id,
                actor_id=member.user_id,
                action="auth.sign_in.succeeded",
                resource_type="session",
                resource_id=pair.session_id,
                after={"method": method},
            )
        else:
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
            await audit.append(
                conn,
                tenant_id=member.tenant_id,
                actor_id=member.user_id,
                action="auth.mfa.failed",
                resource_type="user",
                resource_id=member.user_id,
                after={"method": method},
            )
    if pair is None:
        raise ApiError.unauthenticated("That code is not correct.")
    return pair


@router.post("/v1/auth/refresh", response_model=models.TokenPair)
async def refresh_session(body: models.RefreshRequest, control: ControlDep) -> models.TokenPair:
    refused = ApiError.unauthenticated("Sign in again.")
    parsed = security.parse_opaque_token(body.refresh_token, identity.REFRESH_KIND)
    if parsed is None:
        raise refused
    pair: models.TokenPair | None = None
    async with control.db.tenant(parsed.tenant_id) as conn:
        session = await (
            await conn.execute(
                "SELECT * FROM sessions WHERE session_id = %s FOR UPDATE", [parsed.record_id]
            )
        ).fetchone()
        now = now_utc()
        live = (
            session is not None
            and session["revoked_at"] is None
            and session["idle_expires_at"] > now
            and session["absolute_expires_at"] > now
        )
        if session is not None and live and session["refresh_hash"] == parsed.secret_hash:
            member = await identity.load_member(conn, session["user_id"])
            if member is None:
                await identity.revoke_sessions(conn, session["user_id"], "MEMBER_INACTIVE")
            else:
                refresh_token, refresh_hash = security.new_opaque_token(
                    identity.REFRESH_KIND, parsed.tenant_id, parsed.record_id
                )
                idle = min(
                    session["absolute_expires_at"],
                    now + timedelta(seconds=control.settings.refresh_idle_ttl_seconds),
                )
                await conn.execute(
                    """
                    UPDATE sessions SET refresh_hash = %s, previous_refresh_hash = %s,
                                        last_used_at = now(), idle_expires_at = %s
                    WHERE session_id = %s
                    """,
                    [refresh_hash, session["refresh_hash"], idle, parsed.record_id],
                )
                pair = identity.tokens_for(control, member, parsed.record_id, refresh_token)
        elif (
            session is not None and live and session["previous_refresh_hash"] == parsed.secret_hash
        ):
            # A refresh token that was already exchanged is being used again: either it
            # was stolen or the client lost track. Either way the session ends.
            await conn.execute(
                "UPDATE sessions SET revoked_at = now(), revoked_reason = 'REFRESH_REUSE' WHERE session_id = %s",
                [parsed.record_id],
            )
            await audit.append(
                conn,
                tenant_id=parsed.tenant_id,
                actor_id=session["user_id"],
                action="auth.refresh.reuse_detected",
                resource_type="session",
                resource_id=parsed.record_id,
            )
    if pair is None:
        raise refused
    return pair


@router.post("/v1/auth/sign-out", status_code=204)
async def sign_out(body: models.RefreshRequest, control: ControlDep) -> Response:
    parsed = security.parse_opaque_token(body.refresh_token, identity.REFRESH_KIND)
    if parsed is not None:
        async with control.db.tenant(parsed.tenant_id) as conn:
            row = await (
                await conn.execute(
                    """
                    UPDATE sessions SET revoked_at = now(), revoked_reason = 'SIGNED_OUT'
                    WHERE session_id = %s AND revoked_at IS NULL
                      AND %s IN (refresh_hash, previous_refresh_hash)
                    RETURNING user_id
                    """,
                    [parsed.record_id, parsed.secret_hash],
                )
            ).fetchone()
            if row is not None:
                await audit.append(
                    conn,
                    tenant_id=parsed.tenant_id,
                    actor_id=row["user_id"],
                    action="auth.sign_out",
                    resource_type="session",
                    resource_id=parsed.record_id,
                )
    return Response(status_code=204)


@router.post("/v1/auth/step-up", response_model=models.StepUpResult)
async def step_up(
    body: models.StepUp, caller: CurrentCaller, control: ControlDep
) -> models.StepUpResult:
    key = throttle_key("mfa", caller.user_id)
    passed = False
    async with control.db.tenant(caller.tenant_id) as conn:
        await throttle_check(conn, key)
        if await _check_totp(conn, control, caller.user_id, body.code, status="ACTIVE"):
            passed = True
            await throttle_reset(conn, key)
            await conn.execute(
                "UPDATE sessions SET step_up_until = %s WHERE session_id = %s",
                [
                    now_utc() + timedelta(seconds=control.settings.step_up_ttl_seconds),
                    caller.session_id,
                ],
            )
        else:
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
            await audit.append(
                conn,
                tenant_id=caller.tenant_id,
                actor_id=caller.user_id,
                action="auth.mfa.failed",
                resource_type="user",
                resource_id=caller.user_id,
                after={"method": "TOTP", "purpose": "STEP_UP"},
            )
    if not passed:
        raise ApiError.unauthenticated("That code is not correct.")
    return models.StepUpResult(step_up_expires_in=control.settings.step_up_ttl_seconds)


@router.post("/v1/auth/password", status_code=204)
async def change_password(
    body: models.PasswordChange, caller: SteppedUpCaller, control: ControlDep
) -> Response:
    changed = False
    key = throttle_key("password", caller.user_id)
    async with control.db.tenant(caller.tenant_id) as conn:
        await throttle_check(conn, key)
        user = await (
            await conn.execute(
                "SELECT * FROM users WHERE user_id = %s FOR UPDATE", [caller.user_id]
            )
        ).fetchone()
        if user is not None and await control.verify_password(
            user["password_hash"], body.current_password
        ):
            security.check_password_policy(
                body.new_password, email=user["email"], display_name=user["display_name"]
            )
            if body.new_password == body.current_password:
                raise ApiError.validation("Choose a password you have not just used.")
            await conn.execute(
                "UPDATE users SET password_hash = %s, password_changed_at = now() WHERE user_id = %s",
                [await control.hash_password(body.new_password), caller.user_id],
            )
            await identity.revoke_sessions(
                conn, caller.user_id, "PASSWORD_CHANGED", keep_session_id=caller.session_id
            )
            await throttle_reset(conn, key)
            await audit.append(
                conn,
                tenant_id=caller.tenant_id,
                actor_id=caller.user_id,
                action="auth.password.changed",
                resource_type="user",
                resource_id=caller.user_id,
            )
            changed = True
        else:
            await throttle_failure(conn, key, max_failures=control.settings.max_failed_attempts)
    if not changed:
        raise ApiError.unauthenticated("Your current password is not correct.")
    return Response(status_code=204)


@router.get("/v1/sessions", response_model=models.SessionList)
async def list_sessions(caller: CurrentCaller, control: ControlDep) -> models.SessionList:
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT * FROM sessions
                WHERE user_id = %s AND revoked_at IS NULL
                  AND idle_expires_at > now() AND absolute_expires_at > now()
                ORDER BY last_used_at DESC
                """,
                [caller.user_id],
            )
        ).fetchall()
    return models.SessionList(
        items=[
            models.Session(
                session_id=row["session_id"],
                device_name=row["device_name"],
                created_at=row["created_at"],
                last_used_at=row["last_used_at"],
                expires_at=row["idle_expires_at"],
                current=row["session_id"] == caller.session_id,
            )
            for row in rows
        ]
    )


@router.delete("/v1/sessions/{session_id}", status_code=204)
async def revoke_session(
    session_id: str, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(conn, caller.tenant_id, key, "revokeSession", session_id)
        if replay is not None:
            return replay.response()
        target = await load_session(conn, session_id) if ID_PATTERN.match(session_id) else None
        if target is None or target["user_id"] != caller.user_id:
            raise ApiError.not_found("Session")
        await conn.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = 'REVOKED_BY_USER' WHERE session_id = %s",
            [session_id],
        )
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="auth.session.revoked",
            resource_type="session",
            resource_id=session_id,
        )
        return await idempotency.complete(conn, caller.tenant_id, key, 204)
