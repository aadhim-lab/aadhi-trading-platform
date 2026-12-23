"""Sign-in end to end: invitation, password, authenticator, sessions and their abuse."""

from __future__ import annotations

import time

import jwt
import pytest
from aadhi_contracts import models
from aadhi_sdk import tokens

from .conftest import PASSWORD, World, key

pytestmark = [pytest.mark.req("V3-06.01", "V3-15.01"), pytest.mark.at("AT-01", "AT-09")]


def claims_of(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def test_a_new_person_joins_enrols_an_authenticator_and_is_signed_in(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    claims = models.AccessTokenClaims.model_validate(claims_of(person.tokens.access_token))
    assert claims.mfa is True and claims.tenant_id == person.tenant_id
    assert claims.sub == person.user_id and claims.aud == tokens.API_AUDIENCE
    assert claims.mode_ceiling is models.ExecutionMode.PAPER
    assert 0 < claims.exp - claims.iat <= 900, "access tokens are short-lived"
    assert len(person.recovery_codes) == 10

    me = models.Me.model_validate(world.client.get("/v1/me", headers=person.auth).json())
    assert me.user.mfa_enrolled and me.live_trading_enabled is False
    assert me.tenant.kind.value == "INDIVIDUAL"
    assert models.Role.RETAIL_TRADER in me.membership.roles
    assert {s.surface: s.enabled for s in me.surfaces}["live_trading"] is False


def test_a_password_alone_never_yields_an_api_token(world: World) -> None:
    person = world.new_workspace()
    first = world.password_step(person.email)
    body = first.json()
    assert set(body) == {"status", "mfa_token", "mfa_token_expires_in", "methods"}
    # The second-step token is not accepted as an API token, here or by any service.
    as_bearer = world.client.get("/v1/me", headers={"Authorization": f"Bearer {body['mfa_token']}"})
    assert as_bearer.status_code == 401
    # And an API token is not accepted as a second-step token.
    swapped = world.client.post(
        "/v1/auth/mfa/verify",
        json={"mfa_token": person.tokens.access_token, "code": "000000"},
    )
    assert swapped.status_code == 401


def test_wrong_password_and_unknown_email_get_the_same_answer(world: World) -> None:
    person = world.new_workspace()
    wrong = world.password_step(person.email, "not the password at all")
    unknown = world.password_step("nobody-here@example.com", "not the password at all")
    assert wrong.status_code == unknown.status_code == 401
    strip = lambda r: {k: v for k, v in r.json().items() if k not in ("trace_id", "request_id")}  # noqa: E731
    assert strip(wrong) == strip(unknown)
    assert wrong.json()["code"] == "UNAUTHENTICATED"


def test_repeated_failures_lock_the_account_for_a_while(world: World) -> None:
    person = world.new_workspace()
    for _ in range(world.settings.max_failed_attempts):
        assert world.password_step(person.email, "wrong wrong wrong wrong").status_code == 401
    locked = world.password_step(person.email)  # even the right password must wait now
    assert locked.status_code == 429 and locked.json()["code"] == "RATE_LIMITED"
    assert int(locked.headers["Retry-After"]) >= 1


def test_a_wrong_or_replayed_authenticator_code_is_refused(world: World) -> None:
    person = world.new_workspace()
    mfa_token = world.password_step(person.email).json()["mfa_token"]
    code = world.authenticator.code(person.totp_secret)
    wrong = "000000" if code != "000000" else "111111"
    refused = world.client.post("/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "code": wrong})
    assert refused.status_code == 401
    accepted = world.client.post("/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "code": code})
    assert accepted.status_code == 200
    replayed = world.client.post("/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "code": code})
    assert replayed.status_code == 401, "a code that was seen once does not work again"
    both = world.client.post(
        "/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "code": code, "recovery_code": "x"}
    )
    assert both.status_code == 422


def test_guessing_authenticator_codes_locks_the_second_factor(world: World) -> None:
    person = world.new_workspace()
    mfa_token = world.password_step(person.email).json()["mfa_token"]
    for _ in range(world.settings.max_failed_attempts):
        guess = world.client.post(
            "/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "code": "123456"}
        )
        assert guess.status_code == 401
    real = world.client.post(
        "/v1/auth/mfa/verify",
        json={"mfa_token": mfa_token, "code": world.authenticator.code(person.totp_secret)},
    )
    assert real.status_code == 429


def test_a_recovery_code_works_exactly_once(world: World) -> None:
    person = world.new_workspace()
    code = person.recovery_codes[0]
    for expected in (200, 401):
        mfa_token = world.password_step(person.email).json()["mfa_token"]
        response = world.client.post(
            "/v1/auth/mfa/verify", json={"mfa_token": mfa_token, "recovery_code": code}
        )
        assert response.status_code == expected


def test_a_stolen_password_cannot_replace_the_authenticator(world: World) -> None:
    person = world.new_workspace()
    mfa_token = world.password_step(person.email).json()["mfa_token"]
    again = world.client.post("/v1/auth/mfa/totp", json={"mfa_token": mfa_token})
    assert again.status_code == 409


def test_an_invitation_works_once_and_weak_passwords_are_refused(world: World) -> None:
    from aadhi_control import cli

    issued = world.run(
        lambda db: cli.create_workspace(
            db, name="Once", kind="INDIVIDUAL", admin_email="once-only@example.com",
            invitation_ttl_seconds=3600,
        )
    )  # fmt: skip
    assert world.accept(issued.invitation_token, "password1234").status_code == 422
    tampered = issued.invitation_token[:-4] + "AAAA"
    assert world.accept(tampered).status_code == 422
    assert world.accept(issued.invitation_token).status_code == 201
    assert world.accept(issued.invitation_token).status_code == 422
    stored = world.admin_sql(
        "SELECT password_hash FROM users WHERE email = 'once-only@example.com'"
    )
    assert stored[0][0].startswith("$argon2id$"), "passwords are stored only as Argon2id hashes"


def test_refresh_rotates_the_token_and_reuse_ends_the_session(world: World) -> None:
    person = world.new_workspace()
    old = person.tokens.refresh_token
    rotated = world.client.post("/v1/auth/refresh", json={"refresh_token": old})
    assert rotated.status_code == 200
    new = models.TokenPair.model_validate(rotated.json())
    assert new.refresh_token != old and new.session_id == person.tokens.session_id
    assert world.client.get("/v1/me", headers={"Authorization": f"Bearer {new.access_token}"}).status_code == 200  # fmt: skip

    # Someone presents the old token again: the whole session is revoked.
    reuse = world.client.post("/v1/auth/refresh", json={"refresh_token": old})
    assert reuse.status_code == 401
    after = world.client.post("/v1/auth/refresh", json={"refresh_token": new.refresh_token})
    assert after.status_code == 401
    assert world.client.get("/v1/me", headers={"Authorization": f"Bearer {new.access_token}"}).status_code == 401  # fmt: skip
    stored = world.admin_sql(
        f"SELECT refresh_hash, revoked_reason FROM sessions WHERE session_id = '{new.session_id}'"
    )
    assert stored[0][1] == "REFRESH_REUSE"
    assert new.refresh_token.rsplit(".", 1)[1] not in stored[0][0], "only a hash is stored"


def test_sign_out_revokes_the_session_at_once_and_always_answers_204(world: World) -> None:
    person = world.new_workspace()
    out = world.client.post(
        "/v1/auth/sign-out", json={"refresh_token": person.tokens.refresh_token}
    )
    assert out.status_code == 204
    assert world.client.get("/v1/me", headers=person.auth).status_code == 401
    assert world.client.post("/v1/auth/refresh", json={"refresh_token": person.tokens.refresh_token}).status_code == 401  # fmt: skip
    assert world.client.post("/v1/auth/sign-out", json={"refresh_token": "rt1.nonsense"}).status_code == 204  # fmt: skip


def test_a_person_sees_and_revokes_their_own_sessions_only(world: World) -> None:
    person = world.new_workspace()
    first = person.auth
    first_session = person.tokens.session_id
    world.sign_in(person)  # a second device
    sessions = world.client.get("/v1/sessions", headers=person.auth).json()["items"]
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1

    stranger = world.new_workspace()
    not_theirs = world.client.delete(f"/v1/sessions/{first_session}", headers=stranger.auth | key())
    assert not_theirs.status_code == 404

    idem = key()
    revoked = world.client.delete(f"/v1/sessions/{first_session}", headers=person.auth | idem)
    assert revoked.status_code == 204
    assert world.client.get("/v1/me", headers=first).status_code == 401
    again = world.client.delete(f"/v1/sessions/{first_session}", headers=person.auth | idem)
    assert again.status_code == 204 and again.headers["Idempotent-Replay"] == "true"


def test_changing_the_password_needs_step_up_and_signs_other_devices_out(world: World) -> None:
    person = world.new_workspace()
    other_device = person.auth
    world.sign_in(person)
    change = {"current_password": PASSWORD, "new_password": "a brand new long passphrase 7"}
    blocked = world.client.post("/v1/auth/password", headers=person.auth, json=change)
    assert blocked.status_code == 401 and blocked.json()["reason_codes"] == ["STEP_UP_REQUIRED"]
    world.step_up(person)
    wrong = world.client.post("/v1/auth/password", headers=person.auth, json=change | {"current_password": "nope nope nope"})  # fmt: skip
    assert wrong.status_code == 401
    assert (
        world.client.post("/v1/auth/password", headers=person.auth, json=change).status_code == 204
    )
    assert world.client.get("/v1/me", headers=other_device).status_code == 401
    assert world.client.get("/v1/me", headers=person.auth).status_code == 200
    assert world.password_step(person.email, PASSWORD).status_code == 401
    assert world.password_step(person.email, change["new_password"]).status_code == 200


def test_forged_expired_and_unsigned_tokens_are_refused(world: World) -> None:
    person = world.new_workspace()
    real = claims_of(person.tokens.access_token)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    forged = tokens.sign_token(Ed25519PrivateKey.generate(), real)
    expired = tokens.sign_token(world.settings.signing_key, real | {"exp": int(time.time()) - 60})
    unsigned = jwt.encode(real, key="", algorithm="none")
    symmetric = jwt.encode(real, key="x" * 32, algorithm="HS256")
    header, payload, signature = person.tokens.access_token.split(".")
    tampered = ".".join(
        [header, payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB"), signature]
    )
    for token in (forged, expired, unsigned, symmetric, tampered, "", "not.a.token"):
        response = world.client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401, token[:20]
        assert response.headers["content-type"].startswith("application/problem+json")
    assert world.client.get("/v1/me").status_code == 401
