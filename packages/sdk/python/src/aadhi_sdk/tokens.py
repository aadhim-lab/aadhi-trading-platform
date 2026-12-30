"""Access tokens: the one verifier every service installs, and the helpers around it.

The control service signs access tokens with Ed25519 (``EdDSA``) and publishes its public
keys at ``/v1/auth/jwks``. Every other service verifies tokens with ``JwtTokenVerifier``
and builds its ``Principal`` from the verified claims (ADR 0005, ADR 0012).

    from aadhi_sdk.tokens import verifier_from_env
    app = create_service("risk", routers=[...], token_verifier=verifier_from_env())

Fail closed: a token that cannot be verified is refused, an unknown key is refused, and a
service that cannot reach the key set answers 503, never "allowed".
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, Protocol

import httpx
import jwt
from aadhi_contracts import models
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import ValidationError

from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.config import secret
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import PREFIXES

__all__ = [
    "ALGORITHM",
    "API_AUDIENCE",
    "DEFAULT_ISSUER",
    "JwksUrlKeySource",
    "JwtTokenVerifier",
    "KeySource",
    "ServiceTokenClient",
    "StaticKeySource",
    "decode_token",
    "key_id",
    "keys_from_jwks",
    "public_jwk",
    "require_service",
    "service_scope",
    "service_subject",
    "sign_token",
    "verifier_from_env",
]

ALGORITHM: Final = "EdDSA"
API_AUDIENCE: Final = "aadhi-api"
"""Audience of tokens that may call the API. Tokens for other purposes (the second step of
sign-in) carry another audience, so this verifier refuses them."""
DEFAULT_ISSUER: Final = "aadhi-control"

_ID_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
_REQUIRED_CLAIMS = ["iss", "sub", "aud", "exp", "iat", "jti"]


# Keys --------------------------------------------------------------------------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _raw_public(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def key_id(key: Ed25519PublicKey) -> str:
    """Stable key ID: derived from the public key, so it cannot be mislabelled."""
    return _b64url(hashlib.sha256(_raw_public(key)).digest())[:22]


def public_jwk(key: Ed25519PublicKey) -> dict[str, str]:
    """The public key as a JSON Web Key (RFC 8037)."""
    return {
        "kty": "OKP",
        "crv": "Ed25519",
        "x": _b64url(_raw_public(key)),
        "kid": key_id(key),
        "alg": ALGORITHM,
        "use": "sig",
    }


def keys_from_jwks(document: Mapping[str, Any]) -> dict[str, Ed25519PublicKey]:
    keys: dict[str, Ed25519PublicKey] = {}
    for entry in document.get("keys", []):
        if entry.get("kty") != "OKP" or entry.get("crv") != "Ed25519":
            continue
        if entry.get("alg", ALGORITHM) != ALGORITHM or entry.get("use", "sig") != "sig":
            continue
        key = Ed25519PublicKey.from_public_bytes(_b64url_decode(str(entry["x"])))
        # The key ID is recomputed, never trusted from the document.
        keys[key_id(key)] = key
    return keys


class KeySource(Protocol):
    """Finds the public key for a key ID. Returns None when the key is not known."""

    async def get(self, kid: str) -> Ed25519PublicKey | None: ...


class StaticKeySource:
    """A fixed set of public keys (the control service itself, and tests)."""

    def __init__(self, keys: Iterable[Ed25519PublicKey]) -> None:
        self._keys = {key_id(key): key for key in keys}

    @classmethod
    def from_jwks(cls, document: Mapping[str, Any]) -> StaticKeySource:
        return cls(keys_from_jwks(document).values())

    async def get(self, kid: str) -> Ed25519PublicKey | None:
        return self._keys.get(kid)


class JwksUrlKeySource:
    """Reads the control service's key set over HTTP and caches it.

    The set is refreshed when it is older than ``ttl_seconds`` and when a token names a key
    that is not cached (a rotation), but never more often than ``min_refresh_seconds``, so a
    flood of forged key IDs cannot turn into a flood of requests. If the key set cannot be
    read, cached keys keep working until ``max_stale_seconds``; after that verification
    fails closed.
    """

    def __init__(
        self,
        url: str,
        *,
        ttl_seconds: float = 300.0,
        min_refresh_seconds: float = 10.0,
        max_stale_seconds: float = 3600.0,
        timeout_seconds: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._ttl = ttl_seconds
        self._min_refresh = min_refresh_seconds
        self._max_stale = max_stale_seconds
        self._timeout = timeout_seconds
        self._transport = transport
        self._clock = clock
        self._keys: dict[str, Ed25519PublicKey] = {}
        self._loaded_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = asyncio.Lock()

    async def _refresh(self) -> None:
        self._attempted_at = self._clock()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            response = await client.get(self._url)
            response.raise_for_status()
            keys = keys_from_jwks(response.json())
        if not keys:
            raise ValueError("key set is empty")
        self._keys = keys
        self._loaded_at = self._clock()

    async def get(self, kid: str) -> Ed25519PublicKey | None:
        async with self._lock:
            now = self._clock()
            age = None if self._loaded_at is None else now - self._loaded_at
            wanted = age is None or age > self._ttl or kid not in self._keys
            allowed = self._attempted_at is None or now - self._attempted_at >= self._min_refresh
            if wanted and allowed:
                try:
                    await self._refresh()
                except Exception as exc:
                    if age is None or age > self._max_stale:
                        self._keys = {}
                        raise ApiError.dependency_unavailable("Sign-in") from exc
            elif age is None or age > self._max_stale:
                raise ApiError.dependency_unavailable("Sign-in")
            return self._keys.get(kid)


# Signing and verifying ---------------------------------------------------------------------


def sign_token(private_key: Ed25519PrivateKey, claims: Mapping[str, Any]) -> str:
    """Sign ``claims`` as a compact JWT. Only the control service (and tests) hold a key."""
    kid = key_id(private_key.public_key())
    return jwt.encode(dict(claims), private_key, algorithm=ALGORITHM, headers={"kid": kid})


async def decode_token(
    token: str, keys: KeySource, *, issuer: str, audience: str, leeway_seconds: int = 5
) -> dict[str, Any]:
    """Verify signature, algorithm, issuer, audience and times. Raises ``ApiError`` (401)."""
    invalid = ApiError.unauthenticated("Sign in again.")
    if len(token) > 16384:
        raise invalid
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise invalid from exc
    kid = header.get("kid")
    if header.get("alg") != ALGORITHM or not isinstance(kid, str) or len(kid) > 64:
        raise invalid
    key = await keys.get(kid)
    if key is None:
        raise invalid
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=issuer,
            leeway=leeway_seconds,
            options={"require": _REQUIRED_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise invalid from exc
    return payload


class JwtTokenVerifier:
    """The ``TokenVerifier`` for ``create_service``: verified claims or 401.

    A caller sends the same token with every request for minutes, and checking a signature is
    a good part of the work of a small request. So a token whose signature was right is
    remembered by its hash. What can change is asked every time: whether the key that signed
    it is still published, and whether the token has ended. A refused token is not remembered.
    """

    _REMEMBERED = 5_000

    def __init__(
        self,
        keys: KeySource,
        *,
        issuer: str = DEFAULT_ISSUER,
        audience: str = API_AUDIENCE,
        leeway_seconds: int = 5,
    ) -> None:
        self._keys = keys
        self._issuer = issuer
        self._audience = audience
        self._leeway = leeway_seconds
        self._known: dict[bytes, tuple[str, Ed25519PublicKey, models.AccessTokenClaims]] = {}

    async def verify(self, token: str) -> models.AccessTokenClaims:
        digest = hashlib.sha256(token.encode()).digest()
        known = self._known.get(digest)
        if known is not None:
            kid, signer, claims = known
            if await self._keys.get(kid) == signer and claims.exp + self._leeway > time.time():
                return claims
            self._known.pop(digest, None)
        payload = await decode_token(
            token,
            self._keys,
            issuer=self._issuer,
            audience=self._audience,
            leeway_seconds=self._leeway,
        )
        try:
            claims = models.AccessTokenClaims.model_validate(payload)
        except ValidationError as exc:
            raise ApiError.unauthenticated("Sign in again.") from exc
        kid = jwt.get_unverified_header(token)["kid"]
        key = await self._keys.get(kid)
        if key is not None:
            while len(self._known) >= self._REMEMBERED:
                self._known.pop(next(iter(self._known)))
            self._known[digest] = (kid, key, claims)
        return claims


def verifier_from_env() -> JwtTokenVerifier | None:
    """Verifier configured from ``AADHI_AUTH_JWKS_URL`` and ``AADHI_AUTH_ISSUER``.

    Returns None when no key-set URL is configured; ``create_service`` then answers 401 on
    every protected endpoint, so a service never runs open by accident.
    """
    url = os.environ.get("AADHI_AUTH_JWKS_URL", "").strip()
    if not url:
        return None
    issuer = os.environ.get("AADHI_AUTH_ISSUER", DEFAULT_ISSUER)
    return JwtTokenVerifier(JwksUrlKeySource(url), issuer=issuer)


# Service identity --------------------------------------------------------------------------


def service_subject(service: str) -> str:
    """The fixed subject ID of a platform service, for example of ``risk``."""
    number = int.from_bytes(hashlib.sha256(f"service:{service}".encode()).digest()[:17], "big")
    number >>= 6  # 130 bits = 26 characters of 5 bits
    chars = []
    for _ in range(26):
        chars.append(_ID_ALPHABET[number & 0x1F])
        number >>= 5
    return f"{PREFIXES['service']}_{''.join(reversed(chars))}"


def service_scope(service: str) -> str:
    return f"service:{service}"


def require_service(*services: str) -> Callable[..., Principal]:
    """Dependency factory: the caller must be one of the named platform services."""
    allowed = frozenset(service_scope(name) for name in services)

    async def dependency(principal: CurrentPrincipal) -> Principal:
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(allowed):
            raise ApiError.forbidden()
        return principal

    return dependency  # type: ignore[return-value]


class ServiceTokenClient:
    """Gets and caches this service's own tokens from the control service.

    A service token is issued for one tenant at a time, so the tenant still comes from a
    verified token on the receiving side. Tokens are cached until shortly before they expire.
    """

    def __init__(
        self,
        control_url: str,
        *,
        service: str,
        secret: str,
        timeout_seconds: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = control_url.rstrip("/") + "/internal/v1/service-tokens"
        self._service = service
        self._secret = secret
        self._timeout = timeout_seconds
        self._transport = transport
        self._clock = clock
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls, service: str) -> ServiceTokenClient | None:
        url = os.environ.get("AADHI_CONTROL_URL", "").strip()
        service_secret = secret("AADHI_SERVICE_SECRET")
        if not url or not service_secret:
            return None
        return cls(url, service=service, secret=service_secret)

    async def token_for(self, tenant_id: str) -> str:
        """A bearer token for acting on ``tenant_id``. Raises 503 if control cannot answer."""
        async with self._lock:
            cached = self._cache.get(tenant_id)
            if cached and cached[1] > self._clock():
                return cached[0]
            grant = models.ServiceTokenGrant(
                service=self._service, service_secret=self._secret, tenant_id=tenant_id
            )
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.post(self._url, json=grant.to_wire())
                    response.raise_for_status()
                    issued = models.ServiceToken.model_validate(response.json())
            except (httpx.HTTPError, ValueError) as exc:  # also an answer that is no token
                raise ApiError.dependency_unavailable("Sign-in") from exc
            if len(self._cache) > 10_000:
                self._cache.clear()
            self._cache[tenant_id] = (issued.access_token, self._clock() + issued.expires_in * 0.8)
            return issued.access_token
