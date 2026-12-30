"""The token verifier every service installs. It fails closed."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import jwt
import pytest
from aadhi_contracts import models
from aadhi_sdk import tokens
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import is_valid_id, new_id
from aadhi_sdk.service import create_service
from aadhi_sdk.testing import TokenFactory
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-13.01", "V3-06.01"), pytest.mark.at("AT-01", "AT-09")]

TENANT = new_id("tenant")


def verify(verifier: tokens.JwtTokenVerifier, token: str) -> models.AccessTokenClaims:
    return asyncio.run(verifier.verify(token))


def test_a_signed_token_becomes_a_principal_with_the_tenant_from_its_claims() -> None:
    factory = TokenFactory()
    token = factory.token(tenant_id=TENANT, roles=[models.Role.RISK_OFFICER], account_ids=[])
    principal = Principal.from_claims(verify(factory.verifier(), token))
    assert principal.tenant_id == TENANT and principal.mfa
    assert principal.roles == frozenset({models.Role.RISK_OFFICER})


@pytest.mark.parametrize(
    "change",
    [
        {"aud": "aadhi-control-mfa"},
        {"aud": "someone-else"},
        {"iss": "not-control"},
        {"exp": int(time.time()) - 30},
        {"tenant_id": "tenant-from-nowhere"},
        {"roles": ["SUPERUSER"]},
        {"mode_ceiling": "LIVE"},
        {"sub": "root"},
    ],
)
def test_a_token_with_any_wrong_claim_is_refused(change: dict) -> None:
    factory = TokenFactory()
    claims = factory.claims(tenant_id=TENANT)
    assert verify(factory.verifier(), tokens.sign_token(factory.private_key, claims))
    with pytest.raises(ApiError) as refused:
        verify(factory.verifier(), tokens.sign_token(factory.private_key, claims | change))
    assert refused.value.status == 401


def test_missing_claims_other_keys_and_other_algorithms_are_refused() -> None:
    factory = TokenFactory()
    verifier = factory.verifier()
    claims = factory.claims(tenant_id=TENANT)
    kid = tokens.key_id(factory.private_key.public_key())
    candidates = [
        tokens.sign_token(Ed25519PrivateKey.generate(), claims),
        tokens.sign_token(factory.private_key, {k: v for k, v in claims.items() if k != "exp"}),
        tokens.sign_token(factory.private_key, {k: v for k, v in claims.items() if k != "mfa"}),
        jwt.encode(claims, key="", algorithm="none", headers={"kid": kid}),
        jwt.encode(claims, key="k" * 32, algorithm="HS256", headers={"kid": kid}),
        jwt.encode(claims, factory.private_key, algorithm="EdDSA"),  # no key ID
        "",
        "a.b.c",
        "x" * 20000,
    ]
    for token in candidates:
        with pytest.raises(ApiError) as refused:
            verify(verifier, token)
        assert refused.value.status == 401


def test_a_service_with_the_verifier_serves_only_valid_tokens() -> None:
    factory = TokenFactory()
    router = APIRouter()

    @router.get("/v1/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str]:
        return {"tenant_id": principal.tenant_id}

    oms_only = Depends(tokens.require_service("oms"))

    @router.get("/v1/for-oms")
    async def for_oms(principal: Principal = oms_only) -> dict[str, str]:
        return {"tenant_id": principal.tenant_id}

    app = create_service("risk", routers=[router], token_verifier=factory.verifier(), configure_logging=False)  # fmt: skip
    client = TestClient(app)
    call = lambda path, token: client.get(path, headers={"Authorization": f"Bearer {token}"})  # noqa: E731
    user = factory.token(tenant_id=TENANT, roles=[models.Role.RETAIL_TRADER])
    assert call("/v1/whoami", user).json() == {"tenant_id": TENANT}
    assert call("/v1/whoami", user + "x").status_code == 401
    assert call("/v1/for-oms", user).status_code == 403

    def service(name: str) -> str:
        return factory.token(
            tenant_id=TENANT, subject=tokens.service_subject(name), actor_type="SERVICE",
            scopes=[tokens.service_scope(name)], mfa=False,
        )  # fmt: skip

    assert call("/v1/for-oms", service("oms")).json() == {"tenant_id": TENANT}
    assert call("/v1/for-oms", service("replay")).status_code == 403
    # A user cannot pass as a service by carrying its scope.
    pretender = factory.token(tenant_id=TENANT, scopes=["service:oms"])
    assert call("/v1/for-oms", pretender).status_code == 403


@pytest.mark.req("V3-06.25")
def test_service_subjects_are_stable_valid_and_distinct() -> None:
    names = ["control", "data", "ingress", "ledger", "tca", "passport", "research", "replay", "risk", "oms"]  # fmt: skip
    subjects = {tokens.service_subject(name) for name in names}
    assert len(subjects) == len(names)
    assert all(is_valid_id(subject, "service") for subject in subjects)
    assert tokens.service_subject("risk") == tokens.service_subject("risk")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.req("V3-05.09")
def test_the_key_set_is_cached_follows_rotation_and_fails_closed() -> None:
    old, new = TokenFactory(), TokenFactory()
    state = {"keys": [tokens.public_jwk(old.private_key.public_key())], "calls": 0, "up": True}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if not state["up"]:
            raise httpx.ConnectError("control is down")
        return httpx.Response(200, json={"keys": state["keys"]})

    clock = Clock()
    source = tokens.JwksUrlKeySource(
        "http://control.test/v1/auth/jwks", transport=httpx.MockTransport(handler), clock=clock
    )
    verifier = tokens.JwtTokenVerifier(source)
    old_token = old.token(tenant_id=TENANT, lifetime_seconds=10**6)
    new_token = new.token(tenant_id=TENANT, lifetime_seconds=10**6)

    for _ in range(5):
        assert verify(verifier, old_token).tenant_id == TENANT
    assert state["calls"] == 1, "the key set is cached"

    # An unknown key triggers a refresh, but not more often than the minimum interval.
    for _ in range(5):
        with pytest.raises(ApiError):
            verify(verifier, new_token)
    assert state["calls"] == 1
    clock.now += 11
    with pytest.raises(ApiError):
        verify(verifier, new_token)
    assert state["calls"] == 2

    # Rotation: the new key appears, the retired one disappears.
    state["keys"] = [tokens.public_jwk(new.private_key.public_key())]
    clock.now += 11
    assert verify(verifier, new_token).tenant_id == TENANT
    with pytest.raises(ApiError) as retired:
        clock.now += 11
        verify(verifier, old_token)
    assert retired.value.status == 401

    # Control goes down: cached keys work for a while, then everything is refused with 503.
    state["up"] = False
    clock.now += 400
    assert verify(verifier, new_token).tenant_id == TENANT
    clock.now += 4000
    with pytest.raises(ApiError) as down:
        verify(verifier, new_token)
    assert down.value.status == 503

    cold = tokens.JwtTokenVerifier(
        tokens.JwksUrlKeySource("http://control.test/jwks", transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ApiError) as never_loaded:
        verify(cold, new_token)
    assert never_loaded.value.status == 503


def test_no_configuration_means_no_verifier_and_a_closed_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AADHI_AUTH_JWKS_URL", raising=False)
    assert tokens.verifier_from_env() is None
    app = create_service("risk", token_verifier=tokens.verifier_from_env(), configure_logging=False)
    assert app.state.token_verifier is None
    monkeypatch.setenv("AADHI_AUTH_JWKS_URL", "http://control:8000/v1/auth/jwks")
    assert isinstance(tokens.verifier_from_env(), tokens.JwtTokenVerifier)


@pytest.mark.req("V3-06.25")
def test_a_service_caches_its_own_token_per_tenant() -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"access_token": f"t{len(calls)}", "token_type": "Bearer", "expires_in": 300})  # fmt: skip

    clock = Clock()
    client = tokens.ServiceTokenClient(
        "http://control.test", service="oms", secret="s" * 40, transport=httpx.MockTransport(handler), clock=clock
    )  # fmt: skip
    other = new_id("tenant")
    assert asyncio.run(client.token_for(TENANT)) == "t1"
    assert asyncio.run(client.token_for(TENANT)) == "t1"
    assert asyncio.run(client.token_for(other)) == "t2"
    assert calls[0] == {"service": "oms", "service_secret": "s" * 40, "tenant_id": TENANT}
    clock.now += 250
    assert asyncio.run(client.token_for(TENANT)) == "t3", "renewed before it expires"

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    broken = tokens.ServiceTokenClient("http://control.test", service="oms", secret="s" * 40, transport=httpx.MockTransport(down))  # fmt: skip
    with pytest.raises(ApiError) as refused:
        asyncio.run(broken.token_for(TENANT))
    assert refused.value.status == 503

    for body in (b"<html>", b"{}"):
        garbled = tokens.ServiceTokenClient(
            "http://control.test", service="oms", secret="s" * 40,
            transport=httpx.MockTransport(lambda _, body=body: httpx.Response(200, content=body)),
        )  # fmt: skip
        with pytest.raises(ApiError) as unreadable:
            asyncio.run(garbled.token_for(TENANT))
        assert unreadable.value.status == 503


def test_a_signature_is_checked_once_and_everything_that_can_change_every_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = TokenFactory()
    kid = tokens.key_id(factory.private_key.public_key())
    published = {kid: factory.private_key.public_key()}

    class Keys:
        async def get(self, wanted: str) -> Ed25519PublicKey | None:
            return published.get(wanted)

    checked = []
    real = tokens.decode_token

    async def counted(token: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        checked.append(token)
        return await real(token, *args, **kwargs)

    monkeypatch.setattr(tokens, "decode_token", counted)
    now = int(time.time())
    issuer = factory.claims(tenant_id=TENANT)["iss"]
    verifier = tokens.JwtTokenVerifier(Keys(), issuer=issuer)
    token = tokens.sign_token(factory.private_key, factory.claims(tenant_id=TENANT) | {"exp": now + 60})  # fmt: skip
    first = verify(verifier, token)
    assert verify(verifier, token) == first and len(checked) == 1

    # Another token is another question, also one that differs in its last characters only.
    with pytest.raises(ApiError):
        verify(verifier, token[:-6] + "AAAAAA")
    with pytest.raises(ApiError):
        verify(verifier, token[:-6] + "AAAAAA")
    assert len(checked) == 3, "a refusal is not remembered"

    # Its key is taken away: refused at once, and right again when the key is back.
    del published[kid]
    with pytest.raises(ApiError):
        verify(verifier, token)
    published[kid] = factory.private_key.public_key()
    assert verify(verifier, token) == first

    # The remembered answer ends with the token, with the few seconds that clocks may differ.
    before = len(checked)
    monkeypatch.setattr(tokens.time, "time", lambda: now + 64)
    assert verify(verifier, token) == first and len(checked) == before
    monkeypatch.setattr(tokens.time, "time", lambda: now + 65)
    verify(verifier, token)  # the real clock of the full check has not moved
    assert len(checked) == before + 1


def test_remembered_tokens_do_not_pile_up(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = TokenFactory()
    verifier = factory.verifier()
    monkeypatch.setattr(tokens.JwtTokenVerifier, "_REMEMBERED", 3)
    for _ in range(8):
        verify(verifier, factory.token(tenant_id=TENANT))
    assert len(verifier._known) == 3
