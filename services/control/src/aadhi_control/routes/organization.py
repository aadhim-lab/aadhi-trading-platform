"""Sign-in through an organization's own identity provider (ADR 0065).

It takes the place of the password and of nothing else: the person must be a member of the
workspace that the provider belongs to, and the second factor is still ours. What the provider
says is used only inside that workspace.
"""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN, new_id
from fastapi import APIRouter

from aadhi_control import audit, identity, security
from aadhi_control.context import Control, ControlDep, now_utc
from aadhi_control.openid import OpenIdProvider, Person, ProviderRefused
from aadhi_control.routes.auth import sign_in_result

router = APIRouter()
log = logging.getLogger("aadhi.control.organization")

START_PATH = "/v1/auth/organization/start"
FINISH_PATH = "/v1/auth/organization/finish"
# Like every step of sign-in: a stored answer must not be replayed.
IDEMPOTENCY_EXEMPT = frozenset({START_PATH, FINISH_PATH})
RETURN_PAGE = "/sign-in/organization"
TOKEN_KIND = "osi1"  # noqa: S105 - the kind of token, not a secret
CODE_KIND = "org1"
LIFETIME = timedelta(minutes=10)
UNKNOWN_CODE = "This organization code is not known. Ask your administrator for it."
NO_AUTHENTICATOR = (
    "You have no authenticator app here yet. Sign in once with your email and password to set it "
    "up. After that you can use your organization's account."
)
NOT_FINISHED = "Your organization's sign-in was not finished. Start again."


def organization_code(tenant_id: str, provider_id: str) -> str:
    """What a member types or gets in a link. It names the workspace and is not a secret."""
    return f"{CODE_KIND}.{tenant_id}.{provider_id}"


def return_address(control: Control, provider_id: str) -> str:
    """Each provider has its own, so that an answer shows which one it came from. With one address
    for all, a hostile provider could be handed the code of another (RFC 9700, section 4.4)."""
    if not control.settings.web_url:
        raise ApiError.dependency_unavailable("Your organization's sign-in")
    return f"{control.settings.web_url.rstrip('/')}{RETURN_PAGE}/{provider_id}"


def _provider(control: Control, row: dict[str, Any]) -> OpenIdProvider:
    secret = control.box.open(bytes(row["client_secret_enc"]), owner=row["provider_id"])
    return OpenIdProvider(
        control.provider_client,
        issuer=row["issuer"],
        client_id=row["client_id"],
        client_secret=secret.decode(),
        local=control.settings.development,
    )


@router.post(START_PATH, response_model=models.OrganizationSignIn)
async def start_organization_sign_in(
    body: models.OrganizationSignInStart, control: ControlDep
) -> models.OrganizationSignIn:
    parts = body.organization_code.strip().split(".")
    kind, tenant_id, provider_id = parts if len(parts) == 3 else ("", "", "")
    if kind != CODE_KIND or not ID_PATTERN.match(tenant_id) or not ID_PATTERN.match(provider_id):
        raise ApiError.validation(UNKNOWN_CODE)
    redirect_uri = return_address(control, provider_id)
    async with control.db.tenant(tenant_id) as conn:
        row = await (
            await conn.execute(
                """
                SELECT p.* FROM identity_providers p
                JOIN tenants t ON t.tenant_id = p.tenant_id AND t.status = 'ACTIVE'
                WHERE p.provider_id = %s
                """,
                [provider_id],
            )
        ).fetchone()
    if row is None:
        raise ApiError.validation(UNKNOWN_CODE)
    sign_in_id = new_id("organization_sign_in")
    token, token_hash = security.new_opaque_token(TOKEN_KIND, tenant_id, sign_in_id)
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    # Asked outside the transaction: a slow provider must not hold the database.
    try:
        url = await _provider(control, row).authorization_url(
            state=state, nonce=nonce, verifier=verifier, redirect_uri=redirect_uri
        )
    except ProviderRefused as refused:
        log.warning("identity provider %s: %s", provider_id, refused)
        raise ApiError.dependency_unavailable("Your organization's sign-in") from refused
    async with control.db.tenant(tenant_id) as conn:
        await conn.execute("DELETE FROM organization_sign_ins WHERE expires_at <= now()")
        await conn.execute(
            """
            INSERT INTO organization_sign_ins (sign_in_id, tenant_id, provider_id, token_hash,
              state_hash, nonce, verifier_enc, device_name, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                sign_in_id, tenant_id, provider_id, token_hash, security.sha256_text(state), nonce,
                control.box.seal(verifier.encode(), owner=sign_in_id),
                (body.device_name or "").strip() or None, now_utc() + LIFETIME,
            ],
        )  # fmt: skip
    return models.OrganizationSignIn(
        authorization_url=url,
        sign_in_token=token,
        sign_in_token_expires_in=int(LIFETIME.total_seconds()),
    )


@router.post(FINISH_PATH, response_model=models.SignInResult)
async def finish_organization_sign_in(
    body: models.OrganizationSignInFinish, control: ControlDep
) -> models.SignInResult:
    refused = ApiError.unauthenticated(NOT_FINISHED)
    parsed = security.parse_opaque_token(body.sign_in_token, TOKEN_KIND)
    if parsed is None:
        raise refused
    async with control.db.tenant(parsed.tenant_id) as conn:
        # Removed before anything is asked: one sign-in has one try, whatever comes of it.
        row = await (
            await conn.execute(
                """
                DELETE FROM organization_sign_ins s USING identity_providers p
                WHERE s.sign_in_id = %s AND s.token_hash = %s AND p.provider_id = s.provider_id
                RETURNING s.state_hash, s.nonce, s.verifier_enc, s.device_name,
                          s.expires_at > now() AS in_time, p.*
                """,
                [parsed.record_id, parsed.secret_hash],
            )
        ).fetchone()
    if (
        row is None
        or not row["in_time"]
        or row["provider_id"] != body.provider_id
        or row["state_hash"] != security.sha256_text(body.state)
    ):
        raise refused
    member: identity.Member | None = None
    try:
        person = await _provider(control, row).person(
            code=body.code,
            nonce=row["nonce"],
            verifier=control.box.open(bytes(row["verifier_enc"]), owner=parsed.record_id).decode(),
            redirect_uri=return_address(control, row["provider_id"]),
        )
        async with control.db.tenant(parsed.tenant_id) as conn:
            member = await _member(conn, row, person)
            if not member.mfa_enrolled:
                # Otherwise whoever holds the provider could enrol an authenticator of their own.
                raise ApiError.conflict(NO_AUTHENTICATOR)
    except ProviderRefused as reason:
        log.warning("identity provider %s: %s", row["provider_id"], reason)
        async with control.db.tenant(parsed.tenant_id) as conn:
            await audit.append(
                conn,
                tenant_id=parsed.tenant_id,
                actor_id="identity-provider",
                actor_type="SYSTEM",
                action="auth.sign_in.failed",
                resource_type="identity_provider",
                resource_id=row["provider_id"],
                after={"reason": str(reason)},
            )
        raise refused from reason
    return sign_in_result(control, member, row["device_name"])


async def _member(conn: Connection, row: dict[str, Any], person: Person) -> identity.Member:
    """The member this person is. Known by the provider's own number for them; by a verified
    email address only the first time."""
    provider_id, tenant_id = row["provider_id"], row["tenant_id"]
    linked = await (
        await conn.execute(
            "SELECT user_id FROM provider_identities WHERE provider_id = %s AND subject = %s",
            [provider_id, person.subject],
        )
    ).fetchone()
    if linked is not None:
        member = await identity.load_member(conn, linked["user_id"])
        if member is None:
            raise ProviderRefused("the person is no longer a member of the workspace")
        return member
    if person.email is None:
        raise ProviderRefused("the ID token has no email address")
    if not (person.email_verified or (person.email_verified is None and row["emails_verified"])):
        raise ProviderRefused("the provider does not say that the email address is verified")
    user = await (
        await conn.execute(
            "SELECT user_id FROM users WHERE email = %s", [person.email.strip().lower()]
        )
    ).fetchone()
    member = await identity.load_member(conn, user["user_id"]) if user else None
    if member is None:
        raise ProviderRefused("the person is not a member of the workspace")
    added = await conn.execute(
        """
        INSERT INTO provider_identities (tenant_id, provider_id, subject, user_id)
        VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
        """,
        [tenant_id, provider_id, person.subject, member.user_id],
    )
    if added.rowcount != 1:
        raise ProviderRefused("the member is known to the provider as somebody else")
    await audit.append(
        conn,
        tenant_id=tenant_id,
        actor_id=member.user_id,
        action="auth.organization.linked",
        resource_type="user",
        resource_id=member.user_id,
        after={"provider_id": provider_id},
    )
    return member
